"""
自检：能力分级门禁（Capability Guard）+ 领域验证器闭环（Domain Verifier Loop）+ API 端到端。
运行：python -m backend.selfcheck_governance
"""

from __future__ import annotations

import asyncio
import json
import struct
import tempfile
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from .agent.approval import ApprovalManager
from .agent.capability_guard import (
    TIER_NOT_IMPLEMENTED,
    TIER_PILOT,
    TIER_REFERENCE_ONLY,
    TIER_VERIFIED,
    enforce_capability_guard,
    load_capability_guard,
)
from .agent.core import AgentConfig, AgentCore
from .agent.domain_verifier import (
    DomainVerifierRunner,
    inspect_stl_file,
    load_domain_verifiers,
)
from .agent.state import TaskState, TaskStatus
from .events import EventBus, EventType, collect
from .models.adapter import Message, ModelAdapter, ModelReply, ToolCall
from .server.app import create_app
from .server.hub import EventHub
from .server.scheduler import TaskScheduler
from .server.store import TaskStore
from .tools.base import Tool, ToolContext, ToolResult
from .tools.registry import ToolRegistry


def _make_binary_stl(tris: list[tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]]]) -> bytes:
    header = b"LOOM TEST BINARY STL".ljust(80, b"\x00")
    out = bytearray(header)
    out.extend(struct.pack("<I", len(tris)))
    for v1, v2, v3 in tris:
        out.extend(struct.pack("<12fH", 0.0, 0.0, 1.0, *v1, *v2, *v3, 0))
    return bytes(out)


def _sample_tetra_stl() -> bytes:
    a, b, c, d = (0.0, 0.0, 0.0), (10.0, 0.0, 0.0), (0.0, 10.0, 0.0), (0.0, 0.0, 10.0)
    return _make_binary_stl([(a, b, c), (a, b, d), (b, c, d), (c, a, d)])


class _StubTool(Tool):
    def __init__(self, name: str) -> None:
        self.name = name
        self.description = f"stub {name}"
        self.parameters = {"type": "object", "properties": {"path": {"type": "string"}}}

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        return ToolResult.success(self.name, f"ran {self.name}", data={"args": args})


class _WriteJsonTool(Tool):
    name = "write_spec"
    description = "write json file in workspace"
    parameters = {"type": "object", "properties": {"path": {"type": "string"}, "data": {"type": "object"}}}

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        p = Path(ctx.workspace) / str(args["path"])
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(args["data"], ensure_ascii=False, indent=2), encoding="utf-8")
        return ToolResult.success(self.name, f"wrote {args['path']}", data={"path": args["path"]})


class _ScriptedAdapter(ModelAdapter):
    name = "scripted"

    def __init__(self, replies: list[ModelReply]) -> None:
        self.model = "scripted-model"
        self._replies = list(replies)
        self.calls = 0

    async def chat(self, messages: list[Message], tools: Any = None, **kwargs: Any) -> ModelReply:
        idx = min(self.calls, len(self._replies) - 1)
        self.calls += 1
        return self._replies[idx]


async def test_capability_guard_rules_and_approval() -> None:
    with tempfile.TemporaryDirectory() as td:
        ws = Path(td)
        (ws / "capabilities.yaml").write_text(
            """
default_tier: verified
capabilities:
  sw_extrude_boss:
    status: verified
    matcher: "sw_extrude*"
    description: "拉伸凸台"
  sw_loft_surface:
    tier: pilot
    matcher: "sw_loft*"
    reason: "放样曲面需工程师确认"
    fallback: "改为扫描特征"
  sw_mating_auto:
    level: reference_only
    tools: ["sw_auto_mate"]
    reason: "自动装配配合仅参考"
  sw_sheet_metal:
    tier: not_implemented
    matcher: "sw_sheet_metal*"
    reason: "钣金折弯尚未接入"
    fallback: "输出参数清单交人工建模"
""",
            encoding="utf-8",
        )
        guard = load_capability_guard(str(ws), include_user_global=False)
        assert guard.active
        assert guard.evaluate("sw_extrude_boss", {}).action == "allow"
        assert guard.evaluate("sw_extrude_boss", {}).tier == TIER_VERIFIED

        d_pilot = guard.evaluate("sw_loft_surface", {"path": "flange.sldprt"})
        assert d_pilot.action == "require_approval" and d_pilot.tier == TIER_PILOT

        d_ref = guard.evaluate("sw_auto_mate", {})
        assert d_ref.action == "require_approval" and d_ref.tier == TIER_REFERENCE_ONLY

        d_blk = guard.evaluate("sw_sheet_metal_bend", {})
        assert d_blk.action == "block" and d_blk.tier == TIER_NOT_IMPLEMENTED

        # 1) 硬阻断
        bus = EventBus()
        events = collect(bus)
        state = TaskState(goal="test", workspace=str(ws))
        res_blk = await enforce_capability_guard(
            guard, ApprovalManager(timeout_s=5.0), state,
            ToolCall(id="c1", name="sw_sheet_metal_bend", arguments={}), bus,
        )
        assert res_blk is not None and not res_blk.ok
        assert "not_implemented" in res_blk.summary

        # 2) pilot 挂起 + 外部批准放行
        approvals = ApprovalManager(timeout_s=5.0)
        tc_ok = ToolCall(id="c2", name="sw_loft_surface", arguments={"path": "a.sldprt"})

        async def _approve_soon() -> None:
            while not approvals.waiting_ids:
                await asyncio.sleep(0.01)
            aid = approvals.waiting_ids[0]
            assert state.pending_approval is not None and state.pending_approval.approval_id == aid
            assert approvals.resolve(aid, "approved", "参数核对通过")

        t_app = asyncio.create_task(_approve_soon())
        res_ok = await enforce_capability_guard(guard, approvals, state, tc_ok, bus)
        await t_app
        await asyncio.sleep(0)
        assert res_ok is None
        assert state.pending_approval is None
        assert len(state.approval_history) == 1 and state.approval_history[0].status.value == "approved"
        assert any(e.type == EventType.APPROVAL_REQUEST for e in events)
        assert any(e.type == EventType.APPROVAL_DECISION for e in events)

        # 3) reference_only 拒绝阻断
        tc_rej = ToolCall(id="c3", name="sw_auto_mate", arguments={"target": "asm.sldasm"})

        async def _reject_soon() -> None:
            while not approvals.waiting_ids:
                await asyncio.sleep(0.01)
            approvals.resolve(approvals.waiting_ids[0], "rejected", "先不要动配合")

        t_rej = asyncio.create_task(_reject_soon())
        res_rej = await enforce_capability_guard(guard, approvals, state, tc_rej, bus)
        await t_rej
        assert res_rej is not None and not res_rej.ok
        assert "拒绝" in res_rej.summary


async def test_domain_verifiers_and_self_repair_loop() -> None:
    with tempfile.TemporaryDirectory() as td:
        ws = Path(td)
        # 合法 Binary STL + 缺陷公差表
        (ws / "flange.stl").write_bytes(_sample_tetra_stl())
        (ws / "tolerance_audit.json").write_text(
            json.dumps({
                "items": [
                    {"name": "法兰外径", "nominal": 200.0, "actual": 200.02, "tolerance": "±0.10", "unit": "mm", "status": "pass"},
                    {"name": "螺栓孔分度圆", "nominal": 160.0, "actual": 160.45, "tolerance": "±0.15", "unit": "mm", "status": "fail", "note": "超差 0.30mm"},
                ]
            }, ensure_ascii=False),
            encoding="utf-8",
        )
        (ws / ".loom").mkdir(exist_ok=True)
        (ws / ".loom" / "capabilities.yaml").write_text(
            """
verifiers:
  - id: tol_gate
    kind: tolerance_spec
    mode: enforce
    trigger: both
    path_glob: "*tolerance*.json"
    strict: false
  - id: stl_gate
    kind: stl_mesh_integrity
    mode: enforce
    trigger: stop
    path_glob: "*.stl"
    min_triangles: 4
    max_mm: 500
  - id: deliverable_gate
    kind: artifact_exists
    mode: enforce
    trigger: stop
    paths: ["flange.stl", "tolerance_audit.json"]
""",
            encoding="utf-8",
        )
        runner = load_domain_verifiers(str(ws))
        assert len(runner.specs) == 3

        # 初始全量运行：stl + artifact 通过，tolerance_spec 失败
        outs = await runner.run_all(str(ws))
        by_id = {o.verifier_id: o for o in outs}
        assert by_id["stl_gate"].ok and by_id["stl_gate"].metrics["triangles_total"] == 4
        assert by_id["deliverable_gate"].ok
        assert not by_id["tol_gate"].ok and by_id["tol_gate"].blocked

        # 额外验证坏 STL / ASCII STL 解析
        bad_stl = ws / "bad.stl"
        bad_stl.write_bytes(b"corrupt_non_ascii_\xff\xfe")
        assert not inspect_stl_file(bad_stl)["ok"]
        bad_stl.unlink()

        ascii_stl = ws / "ok_ascii.stl"
        ascii_stl.write_text(
            "solid s\nfacet normal 0 0 1\nouter loop\nvertex 0 0 0\nvertex 5 0 0\nvertex 0 5 0\nendloop\nendfacet\nendsolid s\n",
            encoding="utf-8",
        )
        rep_ascii = inspect_stl_file(ascii_stl)
        assert rep_ascii["ok"] and rep_ascii["format"] == "ascii" and rep_ascii["triangles"] == 1
        ascii_stl.unlink()

        # 端到端 AgentCore 自修闭环：
        # Turn 1：模型写了一个带 fail 的公差表 → Turn 2：试图提前 DONE → 被 tol_gate 驳回并回灌
        # Turn 3：模型修正公差表为 pass → Turn 4：再次作答 → tol_gate + stl_gate + deliverable_gate 全绿 DONE!
        reg = ToolRegistry()
        reg.register(_WriteJsonTool())
        adapter = _ScriptedAdapter([
            ModelReply(content="", tool_calls=[ToolCall(
                id="tc1", name="write_spec",
                arguments={"path": "tolerance_audit.json", "data": {
                    "items": [{"name": "孔距", "nominal": 160, "actual": 160.5, "status": "fail"}]
                }},
            )]),
            ModelReply(content="已完成法兰建模与输出。"),
            ModelReply(content="", tool_calls=[ToolCall(
                id="tc2", name="write_spec",
                arguments={"path": "tolerance_audit.json", "data": {
                    "items": [{"name": "孔距", "nominal": 160, "actual": 160.05, "status": "pass"}]
                }},
            )]),
            ModelReply(content="已修正分度圆孔距并通过全部工程校验。"),
        ])
        bus = EventBus()
        evs = collect(bus)
        core = AgentCore(
            adapter, reg,
            config=AgentConfig(max_turns=8, min_evidence=1, verification_mode="auto", stream=False),
            bus=bus,
        )
        state = await core.run("生成并校核法兰公差", workspace=str(ws))
        assert state.status == TaskStatus.DONE, f"expected DONE, got {state.status} ({state.end_reason})"
        assert adapter.calls == 4, f"expected 4 LLM calls (reject+repair), got {adapter.calls}"
        assert any(e.type == EventType.ERROR and (e.data or {}).get("kind") == "domain_verifier_rejected" for e in evs)


def test_governance_and_verify_api() -> None:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        ws = Path(td)
        (ws / "flange.stl").write_bytes(_sample_tetra_stl())
        (ws / "tolerance_audit.json").write_text(
            json.dumps({"items": [{"name": "外径", "nominal": 200, "actual": 200.01, "status": "pass"}]}),
            encoding="utf-8",
        )
        (ws / ".loom").mkdir(exist_ok=True)
        (ws / ".loom" / "capabilities.yaml").write_text(
            """
default_tier: verified
capabilities:
  - id: sw_extrude
    tier: verified
    matcher: "sw_extrude*"
  - id: sw_loft
    tier: pilot
    matcher: "sw_loft*"
    reason: "放样需人工复核"
verifiers:
  - id: tol_check
    kind: tolerance_spec
    mode: enforce
    path_glob: "*tolerance*.json"
  - id: stl_check
    kind: stl_mesh_integrity
    mode: enforce
    path_glob: "*.stl"
""",
            encoding="utf-8",
        )

        db_path = str(ws / "test.db")
        store = TaskStore(db_path)
        asyncio.run(store.init())
        hub = EventHub()
        reg = ToolRegistry()
        reg.register(_StubTool("sw_loft_surface"))
        adapter = _ScriptedAdapter([
            ModelReply(content="", tool_calls=[ToolCall(id="tc_p", name="sw_loft_surface", arguments={"path": "flange.sldprt"})]),
            ModelReply(content="已获工程师批准并完成放样。"),
        ])
        scheduler = TaskScheduler(adapter=adapter, registry=reg, store=store, hub=hub, config=AgentConfig(stream=False, min_evidence=1))
        app = create_app(scheduler=scheduler, store=store, hub=hub)

        with TestClient(app) as client:
            r_sess = client.post("/api/sessions", json={"title": "CAD 治理测试", "workspace": str(ws)})
            assert r_sess.status_code == 200
            sid = r_sess.json()["session_id"]

            r_gov = client.get(f"/api/sessions/{sid}/governance")
            assert r_gov.status_code == 200
            gov = r_gov.json()
            assert gov["capabilities"]["enabled"] is True
            assert gov["capabilities"]["counts"]["pilot"] == 1
            assert gov["verifiers"]["count"] == 2

            r_ver = client.post(f"/api/sessions/{sid}/verify")
            assert r_ver.status_code == 200
            ver = r_ver.json()
            assert ver["ok"] is True and ver["passed"] == 2 and ver["failed"] == 0

            # 端到端 HTTP 审批挂起 + POST /api/approvals/{id}/decision 唤醒
            r_task = client.post("/api/tasks", json={"session_id": sid, "goal": "执行放样特征", "workspace": str(ws)})
            assert r_task.status_code == 200
            tid = r_task.json()["task_id"]

            import time
            pending_id = ""
            for _ in range(80):
                st = client.get(f"/api/tasks/{tid}").json()
                pa = st.get("pending_approval")
                if pa and pa.get("approval_id"):
                    pending_id = pa["approval_id"]
                    assert st["status"] == "awaiting_approval"
                    break
                time.sleep(0.05)
            assert pending_id, "task did not suspend on pilot capability approval"

            r_dec = client.post(
                f"/api/approvals/{pending_id}/decision",
                json={"task_id": tid, "decision": "approved", "reason": "API 联调批准"},
            )
            assert r_dec.status_code == 200 and r_dec.json()["accepted"] is True

            final_status = ""
            for _ in range(80):
                st = client.get(f"/api/tasks/{tid}").json()
                if st["status"] in ("done", "failed", "aborted"):
                    final_status = st["status"]
                    break
                time.sleep(0.05)
            assert final_status == "done", f"expected done after approval, got {final_status}"

            # 404 检查
            assert client.get("/api/sessions/sess_missing/governance").status_code == 404
            assert client.post("/api/sessions/sess_missing/verify").status_code == 404


def main() -> None:
    asyncio.run(test_capability_guard_rules_and_approval())
    print("[PASS] test_capability_guard_rules_and_approval")
    asyncio.run(test_domain_verifiers_and_self_repair_loop())
    print("[PASS] test_domain_verifiers_and_self_repair_loop")
    test_governance_and_verify_api()
    print("[PASS] test_governance_and_verify_api")
    print("ALL GOVERNANCE SELFCHECKS PASSED!")


if __name__ == "__main__":
    main()
