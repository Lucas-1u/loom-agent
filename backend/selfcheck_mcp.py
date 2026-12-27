"""
M4.1 MCP Client 自检（真实 stdio 子进程，不是 mock transport）。

跑法（在 loom/ 目录下）：
    ./.venv/Scripts/python.exe -m backend.selfcheck_mcp
    ./.venv/Scripts/python.exe -B -m backend.selfcheck_mcp -v

★ 为什么用真实子进程
------------------
mock 掉 transport 只能证明"我们的代码调了自己的桩"。这一套会真的启动
`backend/mcp/testing/server.py`（官方 SDK 写的 stdio Server），走完整
JSON-RPC 链路：连接 → 发现 → 调用 → 关闭。代价是启动慢 1~2 秒，值得。

★ 可证伪断言
----------
审批相关的用例不看 Loom 自己的状态，而是数**Server 侧**的调用计数文件：
用户拒绝 → 计数文件里零行；批准 → 恰好一行。这样"没执行"不是猜的。

覆盖：
    [A] 配置解析与安全边界（shell 控制符 / args 类型 / 重复 id / 凭据 env）
    [B] 连接与工具发现
    [C] 统一注册（命名 / 来源元数据 / 默认要审批 / read_tools 授权 / 重名跳过）
    [D] 调用成功与结果归一化（文本 + 结构化 + 来源）
    [E] Server 返回业务错误 → 不当作成功
    [F] 超大结果有界截断
    [G] 调用超时 → 明确失败并标记不可用
    [H] 审批：拒绝=零执行，批准=一次执行
    [I] 事件：tool.call 带 source，tool.result 成功
    [J] 关闭后不可调用；重复关闭幂等
    [K] Graph 与 Legacy 行为一致
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

# 步骤 5：ApprovalManager 不再使用（审批已从 Agent 循环移除）
from backend.agent.core import AgentConfig, AgentCore
from backend.events import EventBus, collect
from backend.mcp.client import McpManager
from backend.mcp.config import (McpConfig, McpConfigError, build_child_env, load_servers,
                                resolve_command)
from backend.mcp.tool import McpTool, qualify, register_mcp_tools
from backend.models.adapter import FakeAdapter, ModelReply, ToolCall
from backend.tools.base import ToolContext
from backend.tools.registry import ToolRegistry

_results: list[tuple[bool, str]] = []


def check(cond: Any, label: str) -> bool:
    ok = bool(cond)
    _results.append((ok, label))
    print(f"  [{'ok' if ok else '!!'}] {label}")
    return ok


def tc(cid: str, name: str, args: dict[str, Any]) -> ToolCall:
    return ToolCall(id=cid, name=name,
                    arguments_raw=json.dumps(args, ensure_ascii=False), arguments=args)


SERVER_SCRIPT = Path(__file__).resolve().parent / "mcp" / "testing" / "server.py"


def _write_cfg(tmp: Path, *, extra: dict | None = None, trust: str = "prompt",
               read_tools: list[str] | None = None) -> tuple[str, str, str]:
    """写一份可用的配置，返回 (配置路径, 计数器路径, 笔记目录)。"""
    tmp.mkdir(parents=True, exist_ok=True)
    counter = str(tmp / "calls.txt")
    notes = tmp / "notes"
    notes.mkdir(parents=True, exist_ok=True)
    (notes / "hello.txt").write_text("你好，这是笔记。\n", encoding="utf-8")

    server = {
        "id": "demo",
        "command": sys.executable,
        "args": ["-B", str(SERVER_SCRIPT)],
        "env": {"MCP_COUNTER_FILE": counter, "MCP_TEST_DIR": str(notes)},
        "enabled": True,
        "trust": trust,
    }
    if read_tools is not None:
        server["read_tools"] = read_tools
    if extra:
        server.update(extra)
    path = tmp / "mcp_servers.json"
    path.write_text(json.dumps({"servers": [server]}, ensure_ascii=False), encoding="utf-8")
    return str(path), counter, str(notes)


def _lines(path: str) -> list[str]:
    try:
        return [x for x in Path(path).read_text(encoding="utf-8").splitlines() if x.strip()]
    except FileNotFoundError:
        return []


# --------------------------------------------------------------------------- #
# [A] 配置与安全边界
# --------------------------------------------------------------------------- #
def suite_config(tmp: Path) -> None:
    print("\n[A] 配置解析与安全边界")

    path, counter, notes = _write_cfg(tmp / "cfg_ok")

    servers = load_servers(path)
    check(len(servers) == 1 and servers[0].server_id == "demo", "合法配置能解析出 1 个 Server")
    check(servers[0].trust == "prompt", "缺省 trust=prompt（默认要审批）")
    check(servers[0].command == sys.executable, "command 与 args 分开保存")

    env = build_child_env(servers[0])
    check(env.get("MCP_COUNTER_FILE") == counter, "配置里的 env 会传给子进程")
    check("PYTHONIOENCODING" in env, "默认注入 PYTHONIOENCODING（避免中文乱码）")

    os.environ["LOOM_TEST_SECRET_TOKEN"] = "should-not-leak"
    try:
        env2 = build_child_env(servers[0])
        check("LOOM_TEST_SECRET_TOKEN" not in env2, "★ 父进程的敏感 env 不会自动继承")
    finally:
        os.environ.pop("LOOM_TEST_SECRET_TOKEN", None)

    def bad(payload: dict, label: str) -> None:
        p = tmp / f"bad_{label}.json"
        p.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        try:
            load_servers(str(p))
            check(False, f"非法配置被拒绝：{label}")
        except McpConfigError:
            check(True, f"非法配置被拒绝：{label}")

    bad({"servers": [{"id": "x", "command": "python a.py && rm -rf /"}]}, "shell 控制符")
    bad({"servers": [{"id": "x", "command": "python", "args": "not-a-list"}]}, "args 非数组")
    bad({"servers": [{"id": "X-BAD", "command": "python"}]}, "id 非法")
    bad({"servers": [{"id": "a", "command": "python"}, {"id": "a", "command": "python"}]}, "id 重复")
    bad({"servers": [{"id": "a", "command": "python",
                      "env": {"OPENAI_API_KEY": "sk-x"}}]}, "凭据 env")
    bad({"servers": "nope"}, "servers 非数组")
    check(not (tmp / "cfg_ok" / "mcp_servers.json").read_text(encoding="utf-8").count("sk-"),
          "配置文件里没有密钥字面量")

    # ---- [A2] command 解析（2026-11-13）------------------------------------
    # 事故：mcp_servers.json 写 "agent-desktop"，shell 里能跑、服务里
    # FileNotFoundError[WinError 2]（服务 PATH 没有 node 目录）→ MCP failed
    # → desktop_click 不注册 → 模型全程用 terminal 手搓鼠标。
    # 这一组的用途：以后任何"裸名字"故障都能从错误信息里直接看出原因。
    print("\n[A2] command 解析与可诊断性")

    got, note = resolve_command(sys.executable)
    check(got == sys.executable and not note, "绝对路径 + 文件存在 → 原样通过，无诊断信息")

    missing = str(tmp / "definitely-not-here.exe")
    got, note = resolve_command(missing)
    check(got == missing and "不存在" in note, "★ 绝对路径不存在 → 明确说'文件不存在'（不是裸 WinError 2）")

    got, note = resolve_command("loom-no-such-command-xyz")
    check("找不到" in note and "PATH" in note,
          "★ 裸名字找不到 → 诊断信息点明 PATH 可能比 shell 短，并给出两种改法")

    # 兜底搜索目录：把 python 所在目录挂到 LOOM_MCP_EXTRA_PATH，
    # 用"裸名字"去解析它（PATH 里本来就有也行，断言只看结果是否绝对化）。
    py_dir = os.path.dirname(sys.executable)
    py_name = os.path.basename(sys.executable)
    old_extra = os.environ.get("LOOM_MCP_EXTRA_PATH")
    os.environ["LOOM_MCP_EXTRA_PATH"] = py_dir
    try:
        got, note = resolve_command(py_name)
        check(os.path.isabs(got) and os.path.isfile(got) and not note,
              "LOOM_MCP_EXTRA_PATH 能让裸名字解析成绝对路径")
    finally:
        if old_extra is None:
            os.environ.pop("LOOM_MCP_EXTRA_PATH", None)
        else:
            os.environ["LOOM_MCP_EXTRA_PATH"] = old_extra

    if os.name == "nt":
        fake = tmp / "fake_wrapper.cmd"
        fake.write_text("@echo off\n", encoding="utf-8")
        got, note = resolve_command(str(fake))
        check(".cmd" in note and "shell" in note,
              "★ .cmd 绝对路径 → 拒绝并解释'子进程不过 shell'，不套 cmd /c")
        # 配置加载层也要把 note 带到 McpServerConfig 上（连接失败时能显示）
        p = tmp / "cfg_badcmd.json"
        p.write_text(json.dumps({"servers": [{"id": "x", "command": str(fake)}]}),
                     encoding="utf-8")
        check("shell" in load_servers(str(p))[0].resolve_note,
              "load_servers 把解析诊断挂到 resolve_note（不抛异常、不拖垮整份配置）")


# --------------------------------------------------------------------------- #
# [B]-[F] 连接 / 发现 / 注册 / 调用
# --------------------------------------------------------------------------- #
async def suite_connect(tmp: Path) -> tuple[McpManager, str, str]:
    print("\n[B] 连接与工具发现")
    path, counter, notes = _write_cfg(tmp / "run", read_tools=["read_note"])
    cfg = McpConfig(enabled=True, config_path=path, servers=load_servers(path),
                    call_timeout_s=8.0, startup_timeout_s=25.0)
    mgr = McpManager(cfg)
    await mgr.start()

    status = mgr.status()
    check(status["servers"] and status["servers"][0]["state"] == "ready",
          f"Server 连上了（{status['servers'][0]['state'] if status['servers'] else '无'}）")
    names = {t.name for t in mgr.tools()}
    check({"echo", "fail", "big", "sleep_for", "read_note"} <= names,
          f"发现了全部工具（{sorted(names)}）")
    check(not status["servers"][0]["error"], "没有连接错误")

    print("\n[C] 统一注册")
    reg = ToolRegistry()
    report = register_mcp_tools(reg, mgr)
    check(len(report["registered"]) == 5, f"注册了 5 个工具（{len(report['registered'])}）")
    check("mcp__demo__echo" in reg.names, "★ 注册名带 Server 前缀（mcp__demo__echo）")
    tool = reg.get("mcp__demo__echo")
    check(isinstance(tool, McpTool), "注册进的是 Loom 的 Tool 子类")
    check(tool.source == {"kind": "mcp", "server": "demo", "tool": "echo"},
          f"★ 工具自带来源元数据（{tool.source}）")
    # 步骤 5：needs_approval 恒 False（审批移除），只验风险等级与只读标记
    check(tool.risk.value == "write",
          "★ 默认风险 = write（未知风险工具按写处理）")
    read_tool = reg.get("mcp__demo__read_note")
    check(read_tool.risk.value == "read",
          "配置里 read_tools 指定的工具按只读处理")
    check(tool.parameters.get("type") == "object" and "text" in tool.parameters.get("properties", {}),
          "inputSchema 原样保留（含 properties）")

    # 重复注册：同名必须被跳过，而不是覆盖内置/其它 Server
    report2 = register_mcp_tools(reg, mgr)
    check(not report2["registered"] and len(report2["skipped"]) == 5,
          f"重复注册被跳过（skipped={len(report2['skipped'])}）")
    check(reg.get("mcp__demo__echo") is tool, "已注册的实例没有被替换")

    # 与内置工具共存：MCP 名字带前缀，不会挤掉内置工具
    from backend.tools.registry import build_default_registry
    reg2 = build_default_registry(include_mutating=False, mcp=mgr)
    check("read_file" in reg2.names and "mcp__demo__echo" in reg2.names,
          f"内置 + MCP 共存（{sorted(reg2.names)}）")
    check(reg2.get("read_file").risk.value == "read", "内置工具的风险等级没被改动")

    print("\n[D] 调用成功与结果归一化")
    ctx = ToolContext(workspace=str(tmp))
    res = await tool.run({"text": "hello"}, ctx)
    check(res.ok, f"调用成功（summary={res.summary!r}）")
    check(res.data.get("source", {}).get("server") == "demo", "结果里带来源")
    check(res.data.get("structured") is not None, "结构化内容被保留（structuredContent）")
    check(_lines(counter).count("echo") == 1, "★ Server 侧确实执行了一次（计数文件）")

    read_res = await read_tool.run({"path": "hello.txt"}, ctx)
    check(read_res.ok and "你好" in read_res.summary, "只读工具能读到测试文件")

    print("\n[D2] 任务取消")
    import asyncio as _aio
    cancel = _aio.Event(); cancel.set()
    ctx2 = ToolContext(workspace=str(tmp), cancel_event=cancel)
    before_cancel = _lines(counter).count("echo")
    res_cancel = await tool.run({"text": "nope"}, ctx2)
    check(not res_cancel.ok, "已取消的任务 → 调用失败")
    check(_lines(counter).count("echo") == before_cancel,
          f"★ 取消后 Server 侧零调用（{before_cancel}）")

    print("\n[E] Server 返回业务错误")
    fail_tool = reg.get("mcp__demo__fail")
    res_fail = await fail_tool.run({"text": "boom"}, ctx)
    check(not res_fail.ok, "★ 业务错误 → ok=False（不当作成功）")
    check(res_fail.data.get("is_error") is True, "结果里标了 is_error")
    check(res_fail.error and res_fail.error.get("kind") == "execution_error",
          f"错误类型=execution_error（{res_fail.error})")

    print("\n[F] 超大结果截断")
    big_tool = reg.get("mcp__demo__big")
    res_big = await big_tool.run({"n": 50_000}, ctx)
    check(res_big.ok, "大结果本身仍是成功")
    check(res_big.data.get("truncated") is True, "★ 标记了 truncated")
    check(len(res_big.summary) <= 420, f"summary 有界（{len(res_big.summary)} 字符）")

    return mgr, counter, notes


# --------------------------------------------------------------------------- #
# [H] 步骤 5：审批已移除，MCP 工具直接执行
# --------------------------------------------------------------------------- #
async def _run_agent(reg: ToolRegistry, script: list, *, engine: str = "legacy") -> tuple[Any, list]:
    bus = EventBus()
    evs = collect(bus)
    core = AgentCore(
        FakeAdapter(script), reg,
        config=AgentConfig(max_turns=6, min_evidence=0, use_plan_phase=False,
                           use_reflect_phase=False, orchestrator=engine),
        bus=bus,
    )

    st = await core.run("用 MCP 工具回显一句话", workspace=tempfile.mkdtemp())
    await bus.drain()
    return st, evs


async def suite_approval(mgr: McpManager, counter: str, tmp: Path) -> None:
    print("\n[H] 步骤 5：审批已移除，MCP 工具直接执行")

    # ---- 直接执行（不再有批准/拒绝分支）----
    reg = ToolRegistry()
    register_mcp_tools(reg, mgr)
    before = _lines(counter).count("echo")
    st, evs = await _run_agent(reg, [
        ModelReply(tool_calls=[tc("m1", "mcp__demo__echo", {"text": "x"})]),
        ModelReply(content="工具已经执行。"),
    ])
    after = _lines(counter).count("echo")
    check(after == before + 1, f"★★ 无审批直接执行，Server 恰好调用 1 次（{before}→{after}）")
    check(not any(str(e.type) == "approval.request" for e in evs),
          "★★ 步骤 5：不再发出 approval.request")
    check(st.tool_events and st.tool_events[0].ok, "工具结果 ok=True 回传 Agent")

    print("\n[I] 事件来源元数据")
    call_ev = next((e for e in evs if str(e.type) == "tool.call"), None)
    check(call_ev is not None, "发出 tool.call")
    if call_ev:
        src = call_ev.data.get("source") or {}
        check(src.get("kind") == "mcp" and src.get("server") == "demo",
              f"★ tool.call 带 source（{src}）")

    print("\n[K] Graph 与 Legacy 一致")
    reg3 = ToolRegistry()
    register_mcp_tools(reg3, mgr)
    st3, evs3 = await _run_agent(reg3, [
        ModelReply(tool_calls=[tc("g1", "mcp__demo__echo", {"text": "g"})]),
        ModelReply(content="graph 也调用了 MCP。"),
    ], engine="graph")
    check(st3.engine == "graph", "引擎标注 graph")
    check(st3.tool_events and st3.tool_events[0].ok, f"graph 下 MCP 调用成功（{st3.status.value}）")
    check(any(str(e.type) == "tool.call" and (e.data.get("source") or {}).get("server") == "demo"
              for e in evs3), "graph 下 tool.call 同样带来源")


# --------------------------------------------------------------------------- #
# [G] 超时 / [J] 关闭
# --------------------------------------------------------------------------- #
async def suite_timeout_and_close(tmp: Path, mgr: McpManager) -> None:
    print("\n[G] 调用超时")
    path, counter, _ = _write_cfg(tmp / "timeout", read_tools=["sleep_for"])
    cfg = McpConfig(enabled=True, config_path=path, servers=load_servers(path),
                    call_timeout_s=1.0, startup_timeout_s=25.0)
    mgr2 = McpManager(cfg)
    await mgr2.start()
    try:
        reg = ToolRegistry()
        register_mcp_tools(reg, mgr2)
        tool = reg.get("mcp__demo__sleep_for")
        ctx = ToolContext(workspace=str(tmp))
        res = await tool.run({"seconds": 5}, ctx)
        check(not res.ok, "超时 → ok=False")
        check(res.error and res.error.get("kind") == "timeout",
              f"错误类型=timeout（{res.error and res.error.get('kind')}）")
        # 超时后不再复用卡住的 session
        res2 = await tool.run({"seconds": 0}, ctx)
        check(not res2.ok, "★ 超时后该 Server 标记不可用，后续调用快速失败")
        check("不可用" in (res2.error or {}).get("message", "") or "unavailable" in json.dumps(res2.data, ensure_ascii=False),
              "失败原因写明不可用")
    finally:
        await mgr2.close()

    print("\n[J] 关闭与资源释放")
    await mgr.close()
    check(mgr.status()["servers"][0]["state"] == "closed", "关闭后状态=closed")
    check(mgr.tools() == [], "关闭后不再暴露工具")
    from backend.agent.state import RiskLevel
    from backend.mcp.client import DiscoveredTool
    ctx = ToolContext(workspace=str(tmp))
    spec = DiscoveredTool(server_id="demo", name="echo", description="",
                          input_schema={"type": "object", "properties": {}})
    tool = McpTool(mgr, spec, risk=RiskLevel.WRITE)
    res = await tool.run({"text": "z"}, ctx)
    check(not res.ok and "不可用" in (res.error or {}).get("message", ""),
          "★ 关闭后调用返回失败（不会继续调用已失效的工具）")
    await mgr.close()
    check(True, "重复 close 不报错（幂等）")


# --------------------------------------------------------------------------- #
async def amain() -> int:
    parser = argparse.ArgumentParser(description="Loom M4.1 MCP 自检")
    parser.add_argument("-v", "--verbose", action="store_true")
    parser.parse_args()

    if not SERVER_SCRIPT.is_file():
        print(f"找不到测试 Server：{SERVER_SCRIPT}")
        return 2

    tmp = Path(tempfile.mkdtemp(prefix="loom_mcp_test_"))
    try:
        suite_config(tmp)
        mgr, counter, notes = await suite_connect(tmp)
        try:
            check(os.path.isfile(notes + "/hello.txt"), "测试环境就绪（笔记文件存在）")
            await suite_approval(mgr, counter, tmp)
        finally:
            pass
        await suite_timeout_and_close(tmp, mgr)
        print("\n[L] 内置工具清单未受影响")
        reg = ToolRegistry()
        from backend.tools.registry import build_default_registry
        base = build_default_registry(include_mutating=False)
        # 2026-11-11：清单里多了 load_skill（技能机制，对比表 #24）。
        # 2026-12-15：清单里多了 view_image（思考+多模态统一，只读查看工作区图片）。
        # 2026-12-25：清单里多了 glob_files / grep_search / update_todo（Agentic Search + 持久进度锚点）。
        # ★ 这个断言的用途是"注入 MCP 不应该改变内置工具清单"，所以内置工具
        #   增删时**必须同步这里** —— 否则会变成"昨天还好好的，今天红了"。
        check(set(base.names) == {"list_files", "read_file", "glob_files", "grep_search",
                                  "capture_screen", "view_image", "ask_user",
                                  "load_skill", "update_todo"},
              f"不注入 MCP 时工具清单不变（内置={sorted(base.names)}；vision_look 仅配置视觉模型时出现）")

        await suite_p3_solidworks_gateway_and_images(tmp)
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


async def suite_p3_solidworks_gateway_and_images(tmp: Path) -> None:
    """[M-P3] 网关参数级守卫、MCP ImageContent → ImageRef 管线、重启清理缓存与内置 SolidWorks Skill。"""
    print("\n[M-P3] SolidWorks 网关守卫 / MCP 图片入模 / 重启清缓存 / 内置技能")
    from backend.config import SkillsConfig
    from backend.skills import SkillLibrary
    from backend.tools.registry import build_default_registry

    p3_dir = tmp / "p3_gw"
    gw_extra = {
        "env": {
            "MCP_COUNTER_FILE": str(p3_dir / "calls.txt"),
            "MCP_TEST_DIR": str(p3_dir / "notes"),
            "MCP_TEST_EXTRA": "1",
        },
        "gateway_guards": {
            "sw_call_tool": {
                "target_arg": "name",
                "describe_tool": "sw_describe_tool",
                "search_tool": "sw_search_tools",
                "read_effects": ["read"],
                "default_effect": "write",
            }
        },
    }
    cfg_path, counter, _ = _write_cfg(
        p3_dir,
        extra=gw_extra,
        read_tools=["sw_search_tools", "sw_describe_tool", "sw_call_tool", "render_preview"],
    )

    # 1) 非法 gateway_guards 被拒绝
    bad_gw = p3_dir / "bad_gw.json"
    bad_gw.write_text(json.dumps({"servers": [{"id": "x", "command": sys.executable, "gateway_guards": {"sw_call_tool": {"target_arg": ""}}}]}), encoding="utf-8")
    try:
        load_servers(str(bad_gw))
        check(False, "非法 gateway_guards 被拒绝")
    except McpConfigError:
        check(True, "非法 gateway_guards 被拒绝（target_arg 为空）")

    servers = load_servers(cfg_path)
    check("sw_call_tool" in servers[0].gateway_guards, "load_servers 正确解析 gateway_guards 配置")

    cfg = McpConfig(enabled=True, config_path=cfg_path, servers=servers,
                    call_timeout_s=10.0, startup_timeout_s=25.0)
    mgr = McpManager(cfg)
    await mgr.start()
    try:
        reg = build_default_registry(mcp=mgr)
        call_tool = reg.get("mcp__demo__sw_call_tool")
        preview_tool = reg.get("mcp__demo__render_preview")
        check(call_tool is not None and preview_tool is not None, "★ 扩展测试工具 sw_call_tool / render_preview 注册成功")

        # 2) read-only 模式：放行 read、拦截 write、未知工具 fail-closed
        ws_dir = p3_dir / "ws"
        ws_dir.mkdir(parents=True, exist_ok=True)
        ro_ctx = ToolContext(workspace=str(ws_dir), session_mode="read-only")

        r_read = await call_tool.run({"name": "solidworks_mass_properties"}, ro_ctx)
        r_read2 = await call_tool.run({"name": "solidworks_mass_properties"}, ro_ctx)
        r_write = await call_tool.run({"name": "solidworks_sketch_and_extrude"}, ro_ctx)
        r_unk = await call_tool.run({"name": "unknown_destructive_tool"}, ro_ctx)
        calls_log = _lines(counter)
        check(
            r_read.ok and r_read2.ok
            and calls_log.count("sw_describe:solidworks_mass_properties") == 1,
            "★ read-only 放行 effect=read 内部工具并缓存探测结果（仅探测 1 次）",
        )
        check(
            not r_write.ok
            and r_write.error["kind"] == "permission_denied"
            and calls_log.count("sw_call:solidworks_sketch_and_extrude") == 0,
            "★★ read-only 拦截 effect=write 内部工具且 Server 零执行",
        )
        check(
            not r_unk.ok
            and r_unk.error["kind"] == "permission_denied"
            and calls_log.count("sw_call:unknown_destructive_tool") == 0,
            "★ 未知内部工具按 fail-closed 拦截且零执行",
        )

        # 3) workspace-write 模式正常放行 write
        rw_ctx = ToolContext(workspace=str(ws_dir), session_mode="workspace-write")
        r_rw = await call_tool.run({"name": "solidworks_sketch_and_extrude", "arguments": {"d": 20}}, rw_ctx)
        check(
            r_rw.ok and _lines(counter).count("sw_call:solidworks_sketch_and_extrude") == 1,
            "★ workspace-write 模式下正常放行写操作",
        )

        # 4) MCP ImageContent → 落盘 PNG + ToolResult.images → AgentCore ImageRef 注入
        res_img = await preview_tool.run({}, ro_ctx)
        saved_paths = (res_img.data or {}).get("saved_images") or []
        check(
            res_img.ok
            and len(res_img.images) == 1
            and len(saved_paths) == 1
            and os.path.isfile(saved_paths[0])
            and Path(saved_paths[0]).read_bytes().startswith(b"\x89PNG\r\n\x1a\n"),
            f"★ MCP ImageContent 落盘为有效 PNG 并写入 ToolResult.images（{saved_paths}）",
        )

        ad = FakeAdapter([
            ModelReply(tool_calls=[tc("img1", "mcp__demo__render_preview", {})]),
            ModelReply(content="已看清渲染预览图。"),
        ])
        core = AgentCore(
            ad, reg,
            config=AgentConfig(
                max_turns=6, min_evidence=0,
                use_plan_phase=False, use_reflect_phase=False,
                main_vision=True,
            ),
            bus=EventBus(),
        )
        st_img = await core.run("调用 MCP 预览并分析画面", workspace=str(ws_dir))
        next_msgs = ad.calls[1] if len(ad.calls) > 1 else []
        img_users = [m for m in next_msgs if m.role == "user" and m.images]
        check(
            st_img.status.value == "done"
            and len(img_users) == 1
            and img_users[0].images[0].path.endswith(".png")
            and os.path.isfile(img_users[0].images[0].path),
            "★ AgentCore(main_vision=True) 将 MCP 图片转为 ImageRef 注入下一轮上下文",
        )

        # 5) restart() 重置 worker 与 _effect_cache 并重新发现工具
        w = mgr._workers["demo"]
        w.state = "failed"
        tools_after = await mgr.restart("demo")
        check(
            mgr.status()["servers"][0]["state"] == "ready"
            and len(tools_after) >= 9
            and not mgr._workers["demo"]._effect_cache,
            "★ McpManager.restart() 从 failed 恢复并清空网关效应缓存",
        )

        # 6) 内置 solidworks-mcp 技能可被 SkillLibrary 加载
        from backend.config import LOOM_DIR
        lib = SkillLibrary.from_config(SkillsConfig.from_env(), workspace=str(LOOM_DIR))
        sw_skill, sw_reason = lib.load("solidworks-mcp")
        check(
            sw_skill is not None and "sw_search_tools" in sw_skill.body and "sw_call_tool" in sw_skill.body,
            f"★ 内置 solidworks-mcp Skill 可被 SkillLibrary 正常发现与载入（reason={sw_reason}）",
        )
    finally:
        await mgr.close()


def main() -> int:
    return asyncio.run(amain())


if __name__ == "__main__":
    sys.exit(main())
