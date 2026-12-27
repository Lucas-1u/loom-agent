"""
只读工具并发批处理调度器（对齐 Claude Code / Codex 只读并发执行范式）。

★ 设计原则
----------
1. 只对连续的 `tool.is_concurrency_safe == True` 调用打包并发（`asyncio.gather`）；
   写文件、执行命令、交互提问、update_todo、外部 MCP 工具一律严格串行。
2. 前置 Policy 校验、预算预留与结果提交/事件广播均按原 `tool_calls` 顺序在主协程确定性完成，
   绝不在并发协程内直接改写共享 `TaskState`，既消除竞态又保证事件流与 TurnBuilder 顺序一致。
3. 单向依赖铁律：只依赖同包与 `tools/`、`models/`，严禁 import `server/`。
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from ..models.adapter import ToolCall
from ..tools.base import ErrorKind, ToolResult
from ..tools.registry import ToolRegistry, execute
from . import capability_guard, hooks
from .state import TaskState


def _is_parallel_eligible(registry: ToolRegistry, tc: ToolCall) -> bool:
    if tc.parse_error:
        return False
    tool = registry.get(tc.name)
    if tool is None:
        return False
    return bool(getattr(tool, "is_concurrency_safe", False))


def partition_tool_calls(
    registry: ToolRegistry,
    calls: list[ToolCall],
) -> list[tuple[bool, list[ToolCall]]]:
    """把单轮 tool_calls 按连续性划分为 `(is_parallel, batch)` 序列。"""
    groups: list[tuple[bool, list[ToolCall]]] = []
    buf: list[ToolCall] = []

    def _flush() -> None:
        if not buf:
            return
        if len(buf) >= 2:
            groups.append((True, list(buf)))
        else:
            groups.append((False, list(buf)))
        buf.clear()

    for tc in calls:
        if _is_parallel_eligible(registry, tc):
            buf.append(tc)
        else:
            _flush()
            groups.append((False, [tc]))
    _flush()
    return groups


async def execute_parallel_batch(
    core: Any,
    state: TaskState,
    calls: list[ToolCall],
) -> list[tuple[ToolCall, ToolResult | None]]:
    """
    并发执行一批连续的只读安全工具调用，并按原始顺序完成留痕与事件广播。
    """
    # ---- Phase 1：按顺序发 ACT/TOOL_CALL 事件 + 执行 Policy 校验与预算预留 ----
    slots: list[dict[str, Any]] = []
    reserved = 0
    for tc in calls:
        core.bus.act(f"调用 {tc.name}", tool=tc.name, turn=state.turn)
        tool_obj = core.registry.get(tc.name)
        core.bus.tool_call(
            tc.id, tc.name, tc.arguments, turn=state.turn,
            source=getattr(tool_obj, "source", None),
        )
        ctx = core._build_tool_ctx(state)
        b = state.budgets
        # 预算防超发：把本批已放行但尚未 record 的调用数也折算进余量检查
        if b.max_tool_calls > 0 and (b.tool_calls_used + reserved) >= b.max_tool_calls:
            core._apply_budget_extension(
                state, "tool_calls", core._budget_verdict(state, "tool_calls"), proactive=False
            )
        if b.max_tool_calls > 0 and (b.tool_calls_used + reserved) >= b.max_tool_calls:
            denied = ToolResult.failure(
                tc.name,
                ErrorKind.EXECUTION_ERROR,
                f"任务预算已耗尽（tool_calls: {b.tool_calls_used + reserved}/{b.max_tool_calls}），不再执行任何工具",
                hint="请基于已有信息直接给出最终结论。",
            )
            state.record_tool_call(
                tc.id, tc.name, tc.arguments,
                ok=False, summary=denied.summary,
                error_kind=(denied.error or {}).get("kind", "policy_denied"),
            )
            core.bus.tool_result(
                tc.id, tc.name, False, denied.summary, error=denied.error, turn=state.turn,
            )
            slots.append({"tc": tc, "denied": denied, "ctx": None, "tool": tool_obj})
            continue

        mid_violation = state.budget_violation()
        if mid_violation is not None:
            mid_kind = mid_violation[0]
            core._apply_budget_extension(
                state, mid_kind, core._budget_verdict(state, mid_kind), proactive=False
            )
        decision = core.policy.check(
            tc.name, tc.arguments, state, ctx, parse_error=tc.parse_error,
        )
        if not decision.allow:
            denied = decision.result or ToolResult.failure(
                tc.name, ErrorKind.INTERNAL_ERROR, "策略拒绝但未给出原因"
            )
            state.record_tool_call(
                tc.id, tc.name, tc.arguments,
                ok=False, summary=denied.summary,
                error_kind=(denied.error or {}).get("kind", "policy_denied"),
            )
            core.bus.tool_result(
                tc.id, tc.name, False, denied.summary, error=denied.error, turn=state.turn,
            )
            slots.append({"tc": tc, "denied": denied, "ctx": None, "tool": tool_obj})
            continue

        hook_denied = await hooks.check_pre_tool_hooks(core._hooks, state, tc, core.bus)
        if hook_denied is not None:
            slots.append({"tc": tc, "denied": hook_denied, "ctx": None, "tool": tool_obj})
            continue

        cap_denied = await capability_guard.enforce_capability_guard(
            getattr(core, "_capability_guard", None),
            getattr(core, "_approvals", None),
            state,
            tc,
            core.bus,
            tool_obj=tool_obj,
        )
        if cap_denied is not None:
            slots.append({"tc": tc, "denied": cap_denied, "ctx": None, "tool": tool_obj})
            continue

        reserved += 1
        if tc.name == "search_docs":
            core.bus.rag_retrieve(
                {"query": str(tc.arguments.get("query") or ""), "mode": "tool",
                 "k": tc.arguments.get("k") or 0, "index": state.rag_index},
                turn=state.turn,
            )
        slots.append({"tc": tc, "denied": None, "ctx": ctx, "tool": tool_obj})

    # ---- Phase 2：对通过校验的只读调用并发执行 ----
    run_indices = [i for i, slot in enumerate(slots) if slot["denied"] is None]

    async def _run_one(idx: int) -> tuple[int, ToolResult, int]:
        slot = slots[idx]
        tc = slot["tc"]
        t0 = time.time()
        res = await execute(core.registry, tc.name, tc.arguments, slot["ctx"])
        return idx, res, int((time.time() - t0) * 1000)

    completed: dict[int, tuple[ToolResult, int]] = {}
    if run_indices:
        gathered = await asyncio.gather(*(_run_one(i) for i in run_indices))
        for idx, res, dur in gathered:
            completed[idx] = (res, dur)

    # ---- Phase 3：按原调用顺序确定性落账、更新缓存并广播 OBSERVE ----
    out: list[tuple[ToolCall, ToolResult | None]] = []
    for i, slot in enumerate(slots):
        tc = slot["tc"]
        if slot["denied"] is not None:
            out.append((tc, slot["denied"]))
            continue
        res, dur = completed[i]
        await hooks.apply_post_tool_hooks(core._hooks, state, tc, res)
        core._commit_tool_result(state, tc, res, dur, tool_obj=slot["tool"])
        out.append((tc, res))
    return out
