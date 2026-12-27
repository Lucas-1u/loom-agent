"""
M5 父子任务自检（真实执行，不是断言类存在）。

跑法（在 loom/ 目录下）：
    ./.venv/Scripts/python.exe -m backend.selfcheck_subtask
    ./.venv/Scripts/python.exe -B -m backend.selfcheck_subtask -v

覆盖：
    [A] 存储：parent_task_id 关联、旧库迁移、旧数据兼容
    [B] 派生链路：子任务真的跑起来 / 父任务拿到结果 / 证据可追溯 / 引擎继承
    [C] 安全：审批拒绝→子任务根本没建、子任务写文件仍需审批、数量与层级上限、子任务预算
    [D] 异常：超时、父任务取消、子任务模型错误 —— 都不会被当成成功
    [E] 事件：子任务有自己的 task_id；没有新增事件类型

★ 关键设计：子任务用的是**真的 AgentCore**（只是预算更小），
  所以 Policy / 审批 / 闸门 / 审计都会走到 —— 不是"假装派了个生"。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

# 步骤 5：ApprovalManager 不再使用（审批已从 Agent 循环移除）
from backend.agent.core import AgentConfig, AgentCore
from backend.agent.subtask import SubtaskSpawner
from backend.events import EventBus, EventType, collect
from backend.models.adapter import FakeAdapter, Message, ModelError, ModelReply, ToolCall
from backend.server.store import TaskStore
from backend.tools.registry import build_default_registry

_results: list[tuple[bool, str]] = []


def check(cond: Any, label: str) -> bool:
    ok = bool(cond)
    _results.append((ok, label))
    print(f"  [{'ok' if ok else '!!'}] {label}")
    return ok


def tc(cid: str, name: str, args: dict[str, Any]) -> ToolCall:
    return ToolCall(id=cid, name=name, arguments_raw=json.dumps(args, ensure_ascii=False),
                    arguments=args)


class RouterAdapter(FakeAdapter):
    """
    按子目标分发的替身模型：看不到对应脚本就说"我不会"，避免测试假通过。

    ★ 为什么要它：子任务是**新的 AgentCore 实例**，共用同一个 adapter。
      用固定队列的话，第二个子任务会拿到第一个的剧本 —— 断言就不可信了。
    """

    def __init__(self, scripts: dict[str, list[ModelReply]]) -> None:
        super().__init__([])
        self.scripts = scripts
        self.seen: list[str] = []

    async def chat(self, messages, tools=None, *, temperature=None, max_tokens=None):  # type: ignore[override]
        self.calls.append(list(messages))
        self.tools_seen.append(list(tools) if tools else None)
        self.last_tools = self.tools_seen[-1]
        joined = "\n".join(m.content or "" for m in messages)
        for key, replies in self.scripts.items():
            if key in joined:
                self.seen.append(key)
                if len(replies) == 1:
                    return replies[0]
                return replies.pop(0)
        return ModelReply(content="（替身）没有对应的剧本，无法继续。")


async def _make_parent(store, root_id, *, spawner, engine="graph",
                       replies=None, cancel_event=None):
    reg = build_default_registry(include_mutating=True, spawner=spawner)
    adapter = RouterAdapter({"读一下 config": [ModelReply(content="父任务直接回答。")]})
    bus = EventBus()
    evs = collect(bus)
    core = AgentCore(
        adapter, reg,
        config=AgentConfig(max_turns=6, min_evidence=0, use_plan_phase=False,
                           use_reflect_phase=False, orchestrator=engine),
        bus=bus, spawner=spawner,
    )
    if cancel_event is not None:
        core.cancel_event = cancel_event
        core._cancel_event = cancel_event
    st = await core.run("读一下 config", workspace=store_ws, task_id=root_id)
    await bus.drain()
    return st, evs, core


# 全局工作区（每个用例自己改）
store_ws = ""


async def _spawn_direct(spawner, *, goal, parent_id, workspace, cancel_event=None):
    """直接调 spawner（不走父 Agent），便于测试边界。"""
    return await spawner.spawn(goal=goal, parent_task_id=parent_id, workspace=workspace,
                               cancel_event=cancel_event)


# --------------------------------------------------------------------------- #
# [A] 存储与迁移
# --------------------------------------------------------------------------- #
async def suite_store(tmp: Path) -> None:
    print("\n[A] 存储：parent_task_id 与旧库兼容")

    db = tmp / "a.db"
    store = TaskStore(str(db))
    await store.init()
    await store.upsert_session({
        "session_id": "s1", "title": "t", "workspace": str(tmp / "ws"),
        "created_at": time.time(), "updated_at": time.time(),
    })

    root_id = "task_root_0001"
    await store.create_task({
        "task_id": root_id, "session_id": "s1", "goal": "根任务",
        "status": "running", "workspace": str(tmp / "ws"),
    })
    t = await store.get_task(root_id)
    check(t and t.get("parent_task_id") is None, f"★ 根任务 parent_task_id 为 NULL（{t and t.get('parent_task_id')}）")

    child_id = "task_child_0001"
    await store.create_task({
        "task_id": child_id, "session_id": "s1", "parent_task_id": root_id,
        "goal": "子任务", "status": "running", "workspace": str(tmp / "ws"),
    })
    c = await store.get_task(child_id)
    check(c and c.get("parent_task_id") == root_id, f"★ 子任务指向父任务（{c and c.get('parent_task_id')}）")
    check(await store.count_children(root_id) == 1, "count_children=1")
    check(await store.parent_of(child_id) == root_id, "parent_of 正确")
    listed = await store.list_tasks("s1")
    check(any(x["task_id"] == child_id and x.get("parent_task_id") == root_id for x in listed),
          "列表查询保留父子关系")

    # ---- 旧库迁移：手工造一个 v1 库（没有 parent_task_id）----
    import sqlite3
    old_db = tmp / "old.db"
    con = sqlite3.connect(old_db)
    con.executescript("""
        CREATE TABLE sessions (session_id TEXT PRIMARY KEY, title TEXT NOT NULL DEFAULT '',
            workspace TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL, updated_at REAL NOT NULL);
        CREATE TABLE tasks (task_id TEXT PRIMARY KEY, session_id TEXT NOT NULL,
            goal TEXT NOT NULL, status TEXT NOT NULL, model TEXT NOT NULL DEFAULT '',
            workspace TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL, started_at REAL,
            ended_at REAL, end_reason TEXT NOT NULL DEFAULT '', result TEXT NOT NULL DEFAULT '',
            turn INTEGER NOT NULL DEFAULT 0, state_json TEXT NOT NULL DEFAULT '');
        INSERT INTO sessions VALUES ('s1','old','', 1.0, 1.0);
        INSERT INTO tasks (task_id, session_id, goal, status, created_at)
            VALUES ('task_old_1','s1','老任务','done', 1.0);
    """)
    con.execute("PRAGMA user_version = 1")
    con.commit()
    con.close()

    old_store = TaskStore(str(old_db))
    await old_store.init()
    row = await old_store.get_task("task_old_1")
    check(row is not None and row.get("goal") == "老任务", "★ 旧库数据仍在（没有重建库）")
    check(row is not None and row.get("parent_task_id") is None, "★ 旧任务 parent_task_id 补成 NULL")
    cols = {r[1] for r in sqlite3.connect(old_db).execute("PRAGMA table_info(tasks)")}
    check("parent_task_id" in cols, "★ 迁移后表结构含 parent_task_id")
    tabs = {r[0] for r in sqlite3.connect(old_db).execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    check("task_events" in tabs,
          f"★★ 老库迁移顺手补上 task_events（否则第一次启动就 no such table）：{sorted(tabs)}")
    ver = sqlite3.connect(old_db).execute("PRAGMA user_version").fetchone()[0]
    check(ver >= 2, f"★ v1 老库迁移到当前版本（实际 {ver}，>=2 即含 parent_task_id）")


# --------------------------------------------------------------------------- #
# [B] 派生链路
# --------------------------------------------------------------------------- #
async def suite_spawn(tmp: Path) -> None:
    print("\n[B] 派生链路：子任务真的执行，父任务拿到结果")

    ws = tmp / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "README.md").write_text("# 项目\n这里是说明。\n", encoding="utf-8")

    db = tmp / "b.db"
    store = TaskStore(str(db))
    await store.init()
    await store.upsert_session({"session_id": "s1", "title": "t", "workspace": str(ws),
                                "created_at": time.time(), "updated_at": time.time()})
    root_id = "task_root_b"
    await store.create_task({"task_id": root_id, "session_id": "s1", "goal": "父",
                             "status": "running", "workspace": str(ws)})

    child_replies = [
        ModelReply(tool_calls=[tc("c1", "read_file", {"path": "README.md"})]),
        ModelReply(content="读到了：# 项目 这里是说明。"),
    ]
    adapter = RouterAdapter({"读 README": child_replies})
    spawner = SubtaskSpawner(store=store, adapter=adapter,
                             registry=build_default_registry(include_mutating=False),
                             config=AgentConfig(), child_max_turns=6)

    res = await _spawn_direct(spawner, goal="读 README 并汇报", parent_id=root_id,
                              workspace=str(ws))
    check(res.ok and res.status == "done", f"★ 子任务真的跑完（{res.status}/{res.end_reason}）")
    check(bool(res.tools) and res.tools[0]["tool"] == "read_file",
          f"★ 子任务真的调用了工具（{res.tools}）")
    check("这里是说明" in res.summary, "父任务能拿到子任务的结论文本")
    check(bool(res.evidence), f"结果里带证据分级（{res.evidence}）")
    child_row = await store.get_task(res.task_id)
    check(child_row and child_row["parent_task_id"] == root_id,
          f"★ 库里能查到子任务且指向父（{child_row and child_row['parent_task_id']}）")
    check(child_row and child_row["status"] == "done", "子任务终态已落库")
    check(res.engine == "loop", f"★ 子任务继承默认瘦内核引擎 loop（{res.engine}）")

    # legacy 引擎继承
    res_l = await _spawn_direct(spawner, goal="读 README 并汇报", parent_id=root_id,
                                workspace=str(ws))
    spawner_legacy = SubtaskSpawner(store=store, adapter=adapter,
                                    registry=build_default_registry(include_mutating=False),
                                    config=AgentConfig(orchestrator="legacy"),
                                    child_max_turns=6)
    res_l = await _spawn_direct(spawner_legacy, goal="读 README 并汇报", parent_id=root_id,
                                workspace=str(ws))
    check(res_l.engine == "legacy", f"★ 显式 legacy 时子任务也是 legacy（{res_l.engine}）")


# --------------------------------------------------------------------------- #
# [C] 安全边界
# --------------------------------------------------------------------------- #
async def suite_security(tmp: Path) -> None:
    print("\n[C] 安全：审批 / 数量 / 层级 / 预算")

    ws = tmp / "ws2"
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "keep.txt").write_text("KEEP\n", encoding="utf-8")
    db = tmp / "c.db"
    store = TaskStore(str(db))
    await store.init()
    await store.upsert_session({"session_id": "s1", "title": "t", "workspace": str(ws),
                                "created_at": time.time(), "updated_at": time.time()})

    # ---- 步骤 5：审批已移除，spawn_subtask 直接派生 ----
    root_id = "task_root_c1"
    await store.create_task({"task_id": root_id, "session_id": "s1", "goal": "父",
                             "status": "running", "workspace": str(ws)})
    spawner = SubtaskSpawner(store=store, adapter=RouterAdapter({}),
                             registry=build_default_registry(include_mutating=True, spawner=None),
                             config=AgentConfig())
    reg = build_default_registry(include_mutating=True, spawner=spawner)
    bus = EventBus(); evs = collect(bus)
    parent_adapter = RouterAdapter({
        "派个生": [ModelReply(tool_calls=[tc("s1", "spawn_subtask", {"goal": "读 README 并汇报"})]),
                   ModelReply(content="派生过了。")],
    })
    core = AgentCore(parent_adapter, reg,
                     config=AgentConfig(max_turns=3, min_evidence=0, use_plan_phase=False,
                                        use_reflect_phase=False),
                     bus=bus, spawner=spawner)

    st = await core.run("派个生", workspace=str(ws), task_id=root_id)
    await bus.drain()
    spawned = await store.count_children(root_id)
    check(not any(str(e.type) == "approval.request" for e in evs),
          "★ 步骤 5：spawn_subtask 不再走审批")
    check(spawned >= 1, f"★★ 无审批直接派生（子任务数={spawned}）")

    # ---- 步骤 5：子任务里的写文件也直接执行（无审批）----
    root_id2 = "task_root_c2"
    await store.create_task({"task_id": root_id2, "session_id": "s1", "goal": "父2",
                             "status": "running", "workspace": str(ws)})
    child_adapter = RouterAdapter({
        "写文件": [ModelReply(tool_calls=[tc("w1", "write_file",
                                            {"path": "child_ok.txt", "content": "X"})]),
                   ModelReply(content="写好了。")],
    })
    sp2 = SubtaskSpawner(store=store, adapter=child_adapter,
                         registry=build_default_registry(include_mutating=True),
                         config=AgentConfig(), child_max_turns=4)
    res2 = await _spawn_direct(sp2, goal="写文件", parent_id=root_id2, workspace=str(ws))
    check(os.path.exists(ws / "child_ok.txt"),
          "★★ 步骤 5：子任务写文件直接执行（审批已移除）")
    check(res2.status == "done", f"子任务成功完成（{res2.status}/{res2.end_reason}）")

    # ---- 数量上限 ----
    root_id3 = "task_root_c3"
    await store.create_task({"task_id": root_id3, "session_id": "s1", "goal": "父3",
                             "status": "running", "workspace": str(ws)})
    sp3 = SubtaskSpawner(store=store, adapter=RouterAdapter({"读 README": [
        ModelReply(content="完成。")]}),
        registry=build_default_registry(include_mutating=False), config=AgentConfig(),
        max_children=2, child_max_turns=3)
    for i in range(2):
        r = await _spawn_direct(sp3, goal="读 README", parent_id=root_id3, workspace=str(ws))
    check(await store.count_children(root_id3) == 2, "派了 2 个子任务")
    r3 = await _spawn_direct(sp3, goal="读 README", parent_id=root_id3, workspace=str(ws))
    check(r3.status == "rejected" and "上限" in r3.error, f"★ 第 3 个被数量上限拒绝（{r3.error}）")

    # ---- 层级上限 ----
    deep = SubtaskSpawner(store=store, adapter=RouterAdapter({}),
                          registry=build_default_registry(include_mutating=False),
                          config=AgentConfig(), depth=2, max_depth=2)
    r4 = await _spawn_direct(deep, goal="再派生", parent_id=root_id3, workspace=str(ws))
    check(r4.status == "rejected" and "层级" in r4.error, f"★ 超层级被拒绝（{r4.error}）")

    # ---- 子任务预算耗尽（轮次）----
    class Looper(FakeAdapter):
        def __init__(self):
            super().__init__([ModelReply(content="还在想。")] * 50)

    root_id4 = "task_root_c4"
    await store.create_task({"task_id": root_id4, "session_id": "s1", "goal": "父4",
                             "status": "running", "workspace": str(ws)})
    sp5 = SubtaskSpawner(store=store, adapter=Looper(),
                         registry=build_default_registry(include_mutating=False),
                         config=AgentConfig(), child_max_turns=2)
    r5 = await _spawn_direct(sp5, goal="一直想", parent_id=root_id4, workspace=str(ws))
    check(r5.status != "done", f"★ 子任务预算耗尽不算成功（{r5.status}/{r5.end_reason}）")


# --------------------------------------------------------------------------- #
# [D] 异常：超时 / 取消 / 模型错误
# --------------------------------------------------------------------------- #
async def suite_failures(tmp: Path) -> None:
    print("\n[D] 异常：超时 / 取消 / 模型错误都不能算成功")

    ws = tmp / "ws3"
    ws.mkdir(parents=True, exist_ok=True)
    db = tmp / "d.db"
    store = TaskStore(str(db))
    await store.init()
    await store.upsert_session({"session_id": "s1", "title": "t", "workspace": str(ws),
                                "created_at": time.time(), "updated_at": time.time()})

    # ---- 超时 ----
    class Sleeper(FakeAdapter):
        async def chat(self, messages, tools=None, **kw):
            self.calls.append(list(messages))
            await asyncio.sleep(30)
            return ModelReply(content="太慢了。")

    root = "task_root_d1"
    await store.create_task({"task_id": root, "session_id": "s1", "goal": "父",
                             "status": "running", "workspace": str(ws)})
    sp = SubtaskSpawner(store=store, adapter=Sleeper(),
                        registry=build_default_registry(include_mutating=False),
                        config=AgentConfig(), timeout_s=1.5, child_max_turns=5)
    t0 = time.time()
    r = await _spawn_direct(sp, goal="慢慢来", parent_id=root, workspace=str(ws))
    dt = time.time() - t0
    check(r.timed_out and not r.ok, f"★ 超时被识别（timed_out={r.timed_out}, {r.status}）")
    check(dt < 12, f"★ 父任务没有被无限拖住（{dt:.1f}s）")

    # ---- 取消 ----
    class Slow(FakeAdapter):
        async def chat(self, messages, tools=None, **kw):
            self.calls.append(list(messages))
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                raise
            return ModelReply(content="done")

    root2 = "task_root_d2"
    await store.create_task({"task_id": root2, "session_id": "s1", "goal": "父2",
                             "status": "running", "workspace": str(ws)})
    sp2 = SubtaskSpawner(store=store, adapter=Slow(),
                         registry=build_default_registry(include_mutating=False),
                         config=AgentConfig(), timeout_s=20)
    cancel = asyncio.Event()

    async def cancel_soon():
        await asyncio.sleep(0.6)
        cancel.set()

    asyncio.create_task(cancel_soon())
    t1 = time.time()
    r2 = await _spawn_direct(sp2, goal="慢慢来", parent_id=root2, workspace=str(ws),
                             cancel_event=cancel)
    dt2 = time.time() - t1
    check(r2.cancelled and not r2.ok, f"★ 父任务取消后子任务被停止（cancelled={r2.cancelled}, {r2.status}）")
    check(dt2 < 12, f"★ 取消不需要等子任务自然结束（{dt2:.1f}s）")

    # ---- 模型错误 ----
    class Failing(FakeAdapter):
        async def chat(self, messages, tools=None, **kw):
            self.calls.append(list(messages))
            raise ModelError("测试：认证失败", kind="auth_error", retryable=False)

    root3 = "task_root_d3"
    await store.create_task({"task_id": root3, "session_id": "s1", "goal": "父3",
                             "status": "running", "workspace": str(ws)})
    sp3 = SubtaskSpawner(store=store, adapter=Failing(),
                         registry=build_default_registry(include_mutating=False),
                         config=AgentConfig())
    r3 = await _spawn_direct(sp3, goal="会失败", parent_id=root3, workspace=str(ws))
    check(not r3.ok and r3.status == "failed", f"★ 子任务模型错误 → failed（{r3.status}/{r3.end_reason}）")


# --------------------------------------------------------------------------- #
# [F] P0 §2.2：权限模式隔离 / 运行时模型同步 / spawn_parallel 注册
# --------------------------------------------------------------------------- #
async def suite_p0_2_2(tmp: Path) -> None:
    print("\n[F] P0 §2.2：子任务权限隔离 / 运行时模型同步 / spawn_parallel 注册")

    from backend.agent.state import RiskLevel
    from backend.tools.base import Tool, ToolResult

    class _DummyTool(Tool):
        def __init__(self, name: str, risk: RiskLevel) -> None:
            self.name = name
            self.description = f"dummy {name}"
            self.parameters = {"type": "object", "properties": {}}
            self.risk = risk

        async def run(self, args, ctx):  # type: ignore[override]
            return ToolResult.success(self.name, "ok")

    ws = tmp / "ws_p0_2_2"
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "src").mkdir(exist_ok=True)
    (ws / "other").mkdir(exist_ok=True)
    (ws / "src" / "a.py").write_text("x = 1\n", encoding="utf-8")
    (ws / "other" / "b.py").write_text("y = 2\n", encoding="utf-8")

    db = tmp / "p0_2_2.db"
    store = TaskStore(str(db))
    await store.init()
    await store.upsert_session({
        "session_id": "s1", "title": "t", "workspace": str(ws),
        "created_at": time.time(), "updated_at": time.time(),
    })

    # 1. 权限隔离防逃逸：父任务仅拿到剔除 desktop 与 web_search 的注册表
    full_reg = build_default_registry(include_mutating=True)
    full_reg.register(_DummyTool("desktop_fake", RiskLevel.WRITE), group="computer")
    full_reg.register(_DummyTool("web_search", RiskLevel.READ), group="readonly")

    child_seen_tools: list[str] = []
    child_seen_mode: list[str] = []

    class _InspectAdapter(RouterAdapter):
        async def chat(self, messages, tools=None, *, temperature=None, max_tokens=None):  # type: ignore[override]
            if any("检查子任务权限" in (m.content or "") for m in messages):
                child_seen_tools[:] = [t.name for t in (tools or [])]
                return ModelReply(content="子任务已检查。")
            return await super().chat(messages, tools=tools, temperature=temperature, max_tokens=max_tokens)

    sp_perm = SubtaskSpawner(
        store=store,
        adapter=_InspectAdapter({}),
        registry=full_reg,
        config=AgentConfig(use_plan_phase=False, use_reflect_phase=False, min_evidence=0),
    )
    from backend.tools.mutating.spawn_subtask import make as make_spawn
    from backend.tools.mutating.spawn_parallel import make as make_spawn_parallel
    full_reg.register(make_spawn(sp_perm), group="subagent")
    full_reg.register(make_spawn_parallel(sp_perm), group="subagent")

    parent_reg = full_reg.without("desktop_fake").without("web_search")
    root_perm = "task_root_p0_perm"
    await store.create_task({
        "task_id": root_perm, "session_id": "s1", "goal": "权限隔离",
        "status": "running", "workspace": str(ws),
    })

    # 父任务试图用 allowed_paths=["other"] 放宽父约束 ["src"]，且携带 forbidden_paths=["src/secret.py"]
    parent_adapter = _InspectAdapter({
        "权限隔离": [
            ModelReply(tool_calls=[tc("p1", "spawn_subtask", {
                "goal": "检查子任务权限",
                "allowed_paths": ["other"],
            })]),
            ModelReply(content="父任务完成。"),
        ],
    })
    sp_perm.adapter = parent_adapter

    bus_p = EventBus()
    evs_p = collect(bus_p)
    core_p = AgentCore(
        parent_adapter, parent_reg,
        config=AgentConfig(max_turns=4, min_evidence=0, use_plan_phase=False, use_reflect_phase=False),
        bus=bus_p, spawner=sp_perm,
    )
    await core_p.run(
        "权限隔离", workspace=str(ws), task_id=root_perm,
        allowed_paths=["src"], forbidden_paths=["src/secret.py"],
        session_mode="workspace-write",
    )
    await bus_p.drain()

    check("desktop_fake" not in child_seen_tools and "web_search" not in child_seen_tools,
          f"★ 子任务未越权拿到 desktop_fake/web_search（工具数={len(child_seen_tools)}）")
    # 查子任务快照：验证 session_mode / allowed_paths / forbidden_paths 继承且未放宽
    all_tasks = await store.list_tasks("s1")
    child_rows = [t for t in all_tasks if t.get("parent_task_id") == root_perm]
    check(len(child_rows) == 1, f"★ 派生出 1 个子任务（实际 {len(child_rows)}）")
    if child_rows:
        child_full = await store.get_task(child_rows[0]["task_id"], with_state=True) or {}
        st_json = child_full.get("state") or {}
        child_seen_mode.append(str(st_json.get("session_mode") or ""))
        check(st_json.get("session_mode") == "workspace-write",
              f"★ 子任务继承父任务 session_mode（实际 {st_json.get('session_mode')}）")
        check(st_json.get("allowed_paths") == ["src"],
              f"★ 子任务无法通过 allowed_paths 放宽父约束（实际 {st_json.get('allowed_paths')}）")
        check("src/secret.py" in (st_json.get("forbidden_paths") or []),
              f"★ 子任务继承父任务 forbidden_paths（实际 {st_json.get('forbidden_paths')}）")

    # 2. 动态模型配置同步：切换 adapter_factory 返回的新 adapter 后，子任务实际调用新 adapter
    old_adapter = RouterAdapter({"测模型切换": [ModelReply(content="旧模型回答。")]})
    new_adapter = RouterAdapter({"测模型切换": [ModelReply(content="新模型回答。")]})
    active = {"cur": old_adapter}

    sp_dyn = SubtaskSpawner(
        store=store,
        adapter=old_adapter,
        registry=build_default_registry(include_mutating=False),
        config=AgentConfig(use_plan_phase=False, use_reflect_phase=False, min_evidence=0),
        adapter_factory=lambda model="": active["cur"],
    )
    root_dyn = "task_root_p0_dyn"
    await store.create_task({
        "task_id": root_dyn, "session_id": "s1", "goal": "动态模型",
        "status": "running", "workspace": str(ws),
    })
    active["cur"] = new_adapter
    res_dyn = await sp_dyn.spawn(goal="测模型切换", parent_task_id=root_dyn, workspace=str(ws))
    check(res_dyn.ok and "新模型回答" in res_dyn.summary and len(old_adapter.calls) == 0,
          f"★ 子任务通过 adapter_factory 使用切换后的新模型（summary={res_dyn.summary!r}）")

    # 3. spawn_parallel 注册与视图过滤
    reg_full = build_default_registry(include_mutating=True, spawner=sp_dyn)
    reg_full.register(_DummyTool("desktop_click", RiskLevel.WRITE), group="computer")
    check("spawn_subtask" in reg_full.names and "spawn_parallel" in reg_full.names,
          "★ build_default_registry(spawner=...) 同时注册 spawn_subtask 与 spawn_parallel")
    ro_view = reg_full.readonly_view()
    check("spawn_subtask" not in ro_view.names and "spawn_parallel" not in ro_view.names,
          "★ readonly_view() 剔除 spawn_subtask 与 spawn_parallel")
    no_desk_view = reg_full.filter(names=[n for n in reg_full.names if "desktop" not in n])
    check("spawn_subtask" in no_desk_view.names and "spawn_parallel" in no_desk_view.names
          and "desktop_click" not in no_desk_view.names,
          "★ 非 desktop 视图剔除 desktop_click 同时保留 spawn_subtask 与 spawn_parallel")


# --------------------------------------------------------------------------- #
# [W3] Wave 3 · 子代理只读隔离 / 配额收窄 / 用量汇总
# --------------------------------------------------------------------------- #
async def suite_wave3_isolation_and_quota(tmp: Path) -> None:
    print("\n[W3] 子代理只读探索隔离 / 严格配额上限 / 用量汇总")
    from backend.agent.state import RiskLevel
    from backend.models.adapter import ModelAdapter
    from backend.tools.base import Tool, ToolContext, ToolResult

    class _DeskDummy(Tool):
        name = "desktop_snapshot"
        description = "dummy desktop read"
        risk = RiskLevel.READ
        parameters = {"type": "object", "properties": {}}

        async def run(self, args: dict, ctx: ToolContext) -> ToolResult:
            return ToolResult.success(self.name, "ok")

    ws = tmp / "ws_w3"
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "note.txt").write_text("hello wave3\n", encoding="utf-8")

    db = tmp / "w3.db"
    store = TaskStore(str(db))
    await store.init()
    await store.upsert_session({"session_id": "s_w3", "title": "w3", "workspace": str(ws)})
    root_id = "task_root_w3"
    await store.create_task({
        "task_id": root_id, "session_id": "s_w3", "goal": "父任务",
        "status": "running", "workspace": str(ws),
    })

    captured_tools: list[list[str]] = []

    class _UsageAdapter(FakeAdapter):
        name = "usage-fake"
        model = "usage-m1"

        def __init__(self, replies: list[ModelReply]) -> None:
            super().__init__(replies)

        async def chat(self, messages, tools=None, **kw):
            captured_tools.append(sorted(t.name for t in (tools or [])))
            return await super().chat(messages, tools=tools, **kw)

    reg_rw = build_default_registry(include_mutating=True, skills=False)
    reg_rw.register(_DeskDummy(), group="mcp")
    sp_ro = SubtaskSpawner(
        store=store,
        adapter=_UsageAdapter([
            ModelReply(content="只读调研完毕", prompt_tokens=1000, completion_tokens=120, cached_tokens=750),
        ]),
        registry=reg_rw,
        config=AgentConfig(use_plan_phase=False, use_reflect_phase=False, min_evidence=0, fast_path=False),
        child_max_turns=6,
        child_max_tool_calls=8,
        max_children=6,
    )
    res_ro = await sp_ro.spawn(
        goal="只读调研 note.txt",
        parent_task_id=root_id,
        workspace=str(ws),
        session_mode="workspace-write",
        registry=reg_rw,
        read_only=True,
    )
    seen = captured_tools[-1] if captured_tools else []
    check(
        res_ro.ok
        and res_ro.session_mode == "read-only"
        and "write_file" not in seen
        and "edit_file" not in seen
        and "desktop_snapshot" not in seen
        and "read_file" in seen
        and res_ro.usage.get("prompt_tokens") == 1000
        and res_ro.usage.get("cached_tokens") == 750,
        f"★★ read_only=True 强制收窄为只读无桌面视图并汇总 usage（mode={res_ro.session_mode}, usage={res_ro.usage}）",
    )

    # 2. 显式配额收窄（max_turns=1 真正生效，且请求 999 不可越过上限）
    loop_adapter = _UsageAdapter([
        ModelReply(tool_calls=[ToolCall(id="c1", name="read_file", arguments={"path": "note.txt"}, arguments_raw="{}")],
                   prompt_tokens=200, completion_tokens=20, cached_tokens=100),
        ModelReply(tool_calls=[ToolCall(id="c2", name="read_file", arguments={"path": "note.txt"}, arguments_raw="{}")],
                   prompt_tokens=200, completion_tokens=20, cached_tokens=100),
    ])
    sp_cap = SubtaskSpawner(
        store=store,
        adapter=loop_adapter,
        registry=reg_rw,
        config=AgentConfig(use_plan_phase=False, use_reflect_phase=False, min_evidence=0, fast_path=False),
        child_max_turns=6,
        child_max_tool_calls=8,
        max_children=6,
    )
    res_cap = await sp_cap.spawn(
        goal="限额测试", parent_task_id=root_id, workspace=str(ws),
        read_only=True, max_turns=1, max_tool_calls=1,
    )
    check(
        res_cap.status == "aborted" and res_cap.end_reason == "budget_turns" and res_cap.turn == 1,
        f"★★ 显式 max_turns=1 作为硬上限生效（{res_cap.status}/{res_cap.end_reason}, turn={res_cap.turn}）",
    )

    # 3. spawn_parallel 聚合 total_usage（含 cached_tokens）
    par_adapter = _UsageAdapter([
        ModelReply(content="子任务A完成", prompt_tokens=500, completion_tokens=50, cached_tokens=300),
        ModelReply(content="子任务B完成", prompt_tokens=500, completion_tokens=50, cached_tokens=300),
    ])
    sp_par = SubtaskSpawner(
        store=store,
        adapter=par_adapter,
        registry=reg_rw,
        config=AgentConfig(use_plan_phase=False, use_reflect_phase=False, min_evidence=0, fast_path=False),
        max_children=10,
    )
    res_par = await sp_par.spawn_parallel(
        goals=["调研 A", "调研 B"],
        parent_task_id=root_id,
        workspace=str(ws),
        read_only=True,
        max_turns=999,  # 尝试扩权会被夹在 child_max_turns 内
    )
    check(
        res_par.ok
        and res_par.total_usage.get("prompt_tokens") == 1000
        and res_par.total_usage.get("cached_tokens") == 600
        and all(r.session_mode == "read-only" for r in res_par.results),
        f"★★ spawn_parallel 透传 read_only 并准确汇总 total_usage（{res_par.total_usage}）",
    )


# --------------------------------------------------------------------------- #
# [E] 事件与契约
# --------------------------------------------------------------------------- #
def suite_events() -> None:
    print("\n[E] 事件与契约")
    check(len(list(EventType)) == 26, f"事件类型共 26 种（实际 {len(list(EventType))}）")
    src = Path(__file__).resolve().parents[1] / "frontend" / "src" / "types" / "events.ts"
    if src.exists():
        text = src.read_text(encoding="utf-8")
        # ★ 更硬的检查：后端每一个事件名都必须在 TS 清单里出现（少一项 = SSE 帧静默丢弃）
        missing = [e.value for e in EventType if f'"{e.value}"' not in text]
        check(not missing, f"★ 前端清单覆盖后端全部事件（缺：{missing}）")


# --------------------------------------------------------------------------- #
async def amain() -> int:
    parser = argparse.ArgumentParser(description="Loom M5 子任务自检")
    parser.add_argument("-v", "--verbose", action="store_true")
    parser.parse_args()

    tmp = Path(tempfile.mkdtemp(prefix="loom_m5_"))
    try:
        await suite_store(tmp)
        await suite_spawn(tmp)
        await suite_security(tmp)
        await suite_failures(tmp)
        await suite_p0_2_2(tmp)
        await suite_wave3_isolation_and_quota(tmp)
        suite_events()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    passed = sum(1 for ok, _ in _results if ok)
    total = len(_results)
    print("\n" + "=" * 62)
    print(f"结果：{passed}/{total} 通过")
    print("=" * 62)
    if passed != total:
        print("\n失败项：")
        for ok, label in _results:
            if not ok:
                print(f"  - {label}")
        return 1
    return 0


def main() -> int:
    return asyncio.run(amain())


if __name__ == "__main__":
    sys.exit(main())
