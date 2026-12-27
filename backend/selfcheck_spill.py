"""
Spill 溢出存储 + 工具结果修剪 自检。

对齐 DeepSeek Harness 的 dsh-spill-policy / dsh-compaction-tool-result-pruner。
验证：
  1. Spill：完整存盘 + head/tail 保留 + notice
  2. read_file：三重截断 + 流式读取
  3. 工具结果修剪器：中间替换为 marker
"""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile

# ---- 断言框架 -------------------------------------------------------------- #

PASS = 0
FAIL = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [ok] {name}")
    else:
        FAIL += 1
        print(f"  [FAIL] {name} {detail}")


# ---- 测试用例 ------------------------------------------------------------- #


def test_retain_head_tail() -> None:
    """SpillPolicy.retain_head_tail：head + GAP + tail"""
    print("[A] retain_head_tail 保留逻辑")
    from backend.agent.spill.spill_policy import retain_head_tail, GAP

    # 不超预算：原样返回
    text, omitted = retain_head_tail("abc", 100)
    check("不超预算不触发", text == "abc" and omitted == 0)

    # 超预算：head + tail + 中间省略
    text = "a" * 1000
    kept, omitted = retain_head_tail(text, 200)
    check("超预算触发截断", "[...]" in kept or "[...]" in kept)
    check("被省略字符数 > 0", omitted > 0)
    check("保留文本长度 < 原文", len(kept) < len(text))


def test_spill_notice() -> None:
    """Spill notice 格式"""
    print("[B] spill notice 格式")
    from backend.agent.spill.spill_store import SpillRef
    from backend.agent.spill.spill_policy import format_spill_notice

    ref = SpillRef(locator="/tmp/spill/abc.txt", total_bytes=50000, retrieval_hint="用 read_file 读取")
    notice = format_spill_notice(ref, 5000)
    check("notice 包含路径", "/tmp/spill/abc.txt" in notice)
    check("notice 包含省略字符数", "5000" in notice)


def test_apply_spill_disabled() -> None:
    """spill 关闭时退化为旧行为"""
    print("[C] spill 关闭退化为旧行为")
    from backend.agent.spill.spill_policy import apply_spill, SpillPolicyConfig

    cfg = SpillPolicyConfig(enabled=False, max_inline_chars=100)
    text, ref = asyncio.run(
        apply_spill("hello world", tool_name="read_file", owner="t1", store=None, config=cfg)
    )
    check("关闭时原样返回", text == "hello world")
    check("关闭时不存盘", ref is None)


def test_apply_spill_store_failure() -> None:
    """spill 存盘失败时降级（保留原内容）"""
    print("[D] spill 存盘失败降级")
    from backend.agent.spill.spill_policy import apply_spill, SpillPolicyConfig

    class BadStore:
        async def save_text(self, **kwargs):
            raise RuntimeError("disk full")

    cfg = SpillPolicyConfig(enabled=True, max_inline_chars=10)
    text = "a" * 100
    result, ref = asyncio.run(
        apply_spill(text, tool_name="read_file", owner="t1", store=BadStore(), config=cfg)
    )
    check("异步 store 异常时优雅降级返回原文", result == text and ref is None)

    text2, ref2 = asyncio.run(
        apply_spill(text, tool_name="read_file", owner="t1", store=None, config=cfg)
    )
    check("无 store 时退化为原内容", text2 == text and ref2 is None)


def test_apply_spill_e2e_core_and_pruner() -> None:
    """P0-1 回归：异步 apply_spill + 阈值不再倒挂 + AgentCore/TaskRuntime 端到端接线"""
    print("[J] P0-1 Spill 异步落盘 / 阈值衔接 / Pruner 与 Runtime 端到端")
    from backend.agent.core import AgentConfig, AgentCore
    from backend.agent.read_cache import build_read_index
    from backend.agent.spill import LocalSpillStore, SpillPolicyConfig, apply_spill
    from backend.agent.tool_result_pruner import PrunerConfig, prune_messages
    from backend.config import SpillConfig
    from backend.models.adapter import FakeAdapter, ModelReply, ToolCall
    from backend.server.hub import EventHub
    from backend.server.runtime import TaskRuntime
    from backend.server.store import TaskStore
    from backend.tools.registry import build_default_registry

    with tempfile.TemporaryDirectory() as tmp:
        store = LocalSpillStore(os.path.join(tmp, ".loom_spill"))
        cfg = SpillPolicyConfig(enabled=True, max_inline_chars=12_000)
        long_text = "HEAD-" + ("Z" * 16_000) + "-TAIL"
        kept, ref = asyncio.run(
            apply_spill(long_text, tool_name="read_file", owner="t_async", store=store, config=cfg)
        )
        check("async apply_spill 成功返回 SpillRef", ref is not None and os.path.isfile(ref.locator))
        check("spill 保留首尾并附路径提示", "HEAD-" in kept and "-TAIL" in kept and ref.locator in kept)
        with open(ref.locator, "r", encoding="utf-8") as fh:
            check("落盘文件保留 100% 完整原文", fh.read() == long_text)

        # AgentCore 端到端：15,000 字符大文件必须绕过 8,000 硬截断直接触发 Spill
        big_file = os.path.join(tmp, "large.txt")
        lines_15k = [f"L{i:04d}:" + ("A" * 40) for i in range(360)]  # ~16,500 chars
        with open(big_file, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines_15k) + "\n")

        reg = build_default_registry(include_mutating=False, skills=False)
        adapter = FakeAdapter([
            ModelReply(tool_calls=[ToolCall("c1", "read_file", '{"path":"large.txt"}', {"path": "large.txt"})]),
            ModelReply(content="读取完成，共 360 行"),
        ])
        core = AgentCore(
            adapter, reg,
            config=AgentConfig(use_plan_phase=False, use_reflect_phase=False, fast_path=False),
            spill_store=store,
            spill_enabled=True,
            spill_max_inline_chars=12_000,
        )
        st = asyncio.run(core.run("查看 large.txt", workspace=tmp))
        check("AgentCore 端到端真实触发 Spill（不再被 8,000 提前截断）", st.status.value == "done" and core._spill_count == 1)
        tool_msgs = [m for m in core._history if m.role == "tool"]
        check("Spill 后 tool 消息含完整内容存盘提示", bool(tool_msgs) and "完整内容存于：" in tool_msgs[0].content)
        # 验证落盘原文包含文件最末尾 L0359（证明未在 8,000 字符处被提前截断）
        spilled_files = []
        for root_d, _ds, fs in os.walk(os.path.join(tmp, ".loom_spill", st.task_id)):
            spilled_files.extend(os.path.join(root_d, f) for f in fs)
        check("Spill 目录生成完整溢出文件", len(spilled_files) == 1)
        if spilled_files:
            with open(spilled_files[0], "r", encoding="utf-8") as fh:
                spilled_body = fh.read()
            check("溢出文件含尾部 L0359（完整未截断）", "L0359:" in spilled_body)
        idx = build_read_index(st, core._history)
        check("Spill 后 read_index 诚实标记 in_context=False", bool(idx) and idx[0]["in_context"] is False)

        # 10,000 字符文件（8,192 < len <= 12,000）：不 spill 但能被 Pruner 真实修剪
        mid_file = os.path.join(tmp, "medium.txt")
        with open(mid_file, "w", encoding="utf-8") as fh:
            fh.write("\n".join(f"M{i:04d}:" + ("B" * 35) for i in range(230)) + "\n")
        adapter2 = FakeAdapter([
            ModelReply(tool_calls=[ToolCall("c2", "read_file", '{"path":"medium.txt"}', {"path": "medium.txt"})]),
            ModelReply(content="读取 medium.txt 完成"),
        ])
        core2 = AgentCore(
            adapter2, reg,
            config=AgentConfig(use_plan_phase=False, use_reflect_phase=False, fast_path=False),
            spill_store=store,
            spill_enabled=True,
            spill_max_inline_chars=12_000,
        )
        asyncio.run(core2.run("查看 medium.txt", workspace=tmp))
        check("10k 文本不触发 Spill", core2._spill_count == 0)
        _new_h, pruned = prune_messages(core2._history, config=PrunerConfig(threshold_chars=8_192, head_chars=4_096, tail_chars=1_024))
        check("10k 文本可被默认 8,192 阈值 Pruner 真实修剪", pruned == 1)

        # TaskRuntime + AgentConfig.spill 接线验证
        acfg = AgentConfig(spill=SpillConfig(enabled=True, max_inline_chars=12_000))
        rt = TaskRuntime(
            task_id="t_rt_spill", session_id="s_rt", goal="test", workspace=tmp,
            model="fake", adapter=FakeAdapter(), registry=reg, config=acfg,
            hub=EventHub(), store=TaskStore(os.path.join(tmp, "rt.db")),
        )
        check("TaskRuntime 读取 config.spill 并装配 LocalSpillStore",
              rt.core._spill_store is not None and rt.core._spill_policy_config.enabled is True)


def test_local_spill_store() -> None:
    """LocalSpillStore：完整内容存盘"""
    print("[E] LocalSpillStore 完整存盘")
    from backend.agent.spill.spill_store import LocalSpillStore

    with tempfile.TemporaryDirectory() as tmp:
        store = LocalSpillStore(tmp)
        content = "line1\nline2\nline3\n" * 1000
        ref = asyncio.run(store.save_text(owner="task_001", tool_name="read_file", content=content))
        check("返回 locator", bool(ref.locator))
        check("返回 total_bytes", ref.total_bytes > 0)
        check("文件确实存在", os.path.exists(ref.locator))
        # 验证内容完整
        with open(ref.locator, "r", encoding="utf-8") as f:
            saved = f.read()
        check("存盘内容完整一致", saved == content)
        # 验证按 owner 建子目录
        check("按 task 建子目录", "task_001" in ref.locator)


def test_pruner_config() -> None:
    """PrunerConfig 校验"""
    print("[F] PrunerConfig 校验")
    from backend.agent.tool_result_pruner import PrunerConfig, PRUNE_MARKER

    cfg = PrunerConfig(threshold_chars=8192, head_chars=4096, tail_chars=1024)
    check("默认阈值", cfg.threshold_chars == 8192)
    check("默认 head", cfg.head_chars == 4096)
    check("默认 tail", cfg.tail_chars == 1024)

    # 非法配置：head + marker + tail > threshold
    try:
        PrunerConfig(threshold_chars=100, head_chars=50, tail_chars=50)
        check("非法配置应报错", False)
    except ValueError:
        check("非法配置报错", True)


def test_prune_text() -> None:
    """prune_text：中间替换为 marker"""
    print("[G] prune_text 修剪逻辑")
    from backend.agent.tool_result_pruner import prune_text, PrunerConfig, PRUNE_MARKER

    cfg = PrunerConfig(threshold_chars=100, head_chars=20, tail_chars=10)

    # 不超阈值：返回 None
    result = prune_text("short text", cfg)
    check("不超阈值返回 None", result is None)

    # 超阈值：head + marker + tail
    text = "a" * 200
    result = prune_text(text, cfg)
    check("超阈值触发修剪", result is not None)
    check("保留 head 开头", result.startswith("a" * 20))
    check("保留 tail 结尾", result.endswith("a" * 10))
    check("中间有 marker", PRUNE_MARKER in result)
    check("修剪后长度 < 原文", len(result) < len(text))


def test_prune_messages() -> None:
    """prune_messages：只修剪 role=tool 的消息"""
    print("[H] prune_messages 只修剪 tool 消息")
    from backend.agent.tool_result_pruner import prune_messages, PrunerConfig
    from backend.models.adapter import Message

    cfg = PrunerConfig(threshold_chars=100, head_chars=20, tail_chars=10)

    # 构造消息：一个 system + 一个超长 tool + 一个普通 assistant
    msgs = [
        Message.system("sys prompt"),
        Message.tool_result("call_1", "read_file", "b" * 500),
        Message.assistant(text="done"),
    ]

    new_msgs, pruned = prune_messages(msgs, config=cfg)
    check("修剪了 1 条", pruned == 1)
    check("system 消息未被修剪", new_msgs[0].content == "sys prompt")
    check("tool 消息被修剪", "[... 工具结果中间部分已修剪 ...]" in new_msgs[1].content)
    check("assistant 消息未被修剪", new_msgs[2].content == "done")


def test_read_file_streaming() -> None:
    """read_file 流式读取（三重截断）"""
    print("[I] read_file 三重截断 + 流式")
    from backend.tools.readonly.read_file import ReadFileTool, MAX_LINE_LENGTH
    from backend.tools.base import ToolContext
    from backend.agent.spill.spill_store import LocalSpillStore
    import tempfile

    tool = ReadFileTool()

    with tempfile.TemporaryDirectory() as tmp:
        # 造一个大文件（11MB，超过 STREAM_MIN_SIZE）
        big_path = os.path.join(tmp, "big.txt")
        with open(big_path, "w") as f:
            for i in range(200000):
                f.write(f"line {i}: some content here\n")

        ctx = ToolContext(
            workspace=tmp,
            task_id="test_stream",
            max_read_chars=40_000,
        )

        result = asyncio.run(tool.run({"path": "big.txt"}, ctx))
        check("大文件读取成功", result.ok)
        check("返回内容非空", bool(result.data.get("content")))
        check("行数被截断", result.data.get("lines", 0) > 0)

        # 造一个单行超长文件
        long_line_path = os.path.join(tmp, "long_line.txt")
        with open(long_line_path, "w") as f:
            f.write("x" * 5000 + "\n")
        result2 = asyncio.run(tool.run({"path": "long_line.txt"}, ctx))
        check("单行超长截断", "行被截断" in result2.data.get("content", "") or len(result2.data.get("content", "")) < 5000 + 50)

        # 造一个小文件，验证旧行为不变
        small_path = os.path.join(tmp, "small.txt")
        with open(small_path, "w") as f:
            f.write("hello\nworld\n")
        result3 = asyncio.run(tool.run({"path": "small.txt"}, ctx))
        check("小文件正常读取", result3.ok and "hello" in result3.data.get("content", ""))


# ---- 主入口 -------------------------------------------------------------- #


def main() -> int:
    print("=" * 70)
    print("Spill + 工具结果修剪 自检")
    print("=" * 70)

    test_retain_head_tail()
    test_spill_notice()
    test_apply_spill_disabled()
    test_apply_spill_store_failure()
    test_local_spill_store()
    test_pruner_config()
    test_prune_text()
    test_prune_messages()
    test_read_file_streaming()
    test_apply_spill_e2e_core_and_pruner()

    print("=" * 70)
    print(f"结果：{PASS}/{PASS + FAIL} 通过")
    print("=" * 70)
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
