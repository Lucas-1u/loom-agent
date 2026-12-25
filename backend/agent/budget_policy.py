"""预算续期策略与多轴联动预续期（从 AgentCore 外迁，保持内核精简）。"""

from __future__ import annotations

import json
import logging
from typing import Any

from .state import TaskState

log = logging.getLogger("loom.budget")


def approaching_budget(state: TaskState) -> str | None:
    """任一维度接近阈值（已启动工作且未超限）时返回触发维度，供预续期使用。"""
    b = state.budgets
    if b.max_turns > 3 and state.turn >= 1 and (b.max_turns - state.turn) <= 3:
        return "turns"
    if (
        b.max_tool_calls > 6
        and b.tool_calls_used >= 1
        and (b.max_tool_calls - b.tool_calls_used) <= 6
    ):
        return "tool_calls"
    if b.max_seconds > 45.0 and state.elapsed_s >= 1.0 and (b.max_seconds - state.elapsed_s) <= 45.0:
        return "seconds"
    return None


def budget_verdict(state: TaskState, kind: str, *, extend_enabled: bool = True) -> dict[str, Any]:
    """
    基于可观测事实评估是否允许续期（支持多轴联动与有限多次续期）：
      - 拒绝条件：范围冲突 / 最近 6 次重复同一调用 ≥3 次 / 连续报错 ≥3 次 / 完全停滞
      - 允许条件：最近工具调用有成功或新命令或计划步骤仍在推进（不按 intent 白名单卡死）
    """
    last_n = state.tool_events[-6:]
    sigs = [(e.tool, json.dumps(e.args or {}, sort_keys=True, ensure_ascii=False)) for e in last_n]
    dup = sum(1 for s in set(sigs) if sigs.count(s) >= 3)
    repeated_loop = dup >= 1 and len(last_n) >= 4

    recent_evidence = len(state.evidence_summary[-3:]) if state.evidence_summary else 0
    recent_cmds = [c for c in state.command_history[-3:]]
    new_cmds = len(recent_cmds)
    has_active_plan = any(
        s.status.value in ("in_progress", "done") for s in (state.plan or [])
    )

    recent_ok = sum(1 for e in last_n if e.ok and e.tool != "update_todo")
    # 至少 2 次成功调用 / 1 次命令 / 或第 3 轮以上已有计划在推进且至少 1 次成功观测，
    # 才视为"有效进展"（单步 1~2 轮的短读取任务不会误触发续期）。
    productive = (
        recent_ok >= 2
        or new_cmds >= 1
        or (recent_ok >= 1 and state.turn >= 3 and has_active_plan)
    )
    if repeated_loop:
        productive = False

    if state.scope_conflicts:
        label, allow = "scope_conflict", False
    elif repeated_loop:
        label, allow = "repeated_loop", False
    elif state.consecutive_errors >= 3:
        label, allow = "consecutive_errors", False
    elif not productive and recent_evidence == 0 and new_cmds == 0:
        label, allow = "stalled_plan", False
    elif productive:
        label, allow = "productive_progress", True
    else:
        label, allow = "unknown", False

    can_extend = bool(extend_enabled) and allow and state.can_extend_budget()
    return {
        "label": label,
        "extend": can_extend,
        "extend_seconds": can_extend,
        "extend_tool_calls": can_extend,
        "productive": productive,
    }


def apply_budget_extension(
    state: TaskState,
    trigger_kind: str,
    verdict: dict[str, Any],
    *,
    config: Any,
    bus: Any,
    proactive: bool,
) -> bool:
    """执行一次有界多轴联动续期（turns / tool_calls / seconds）。"""
    if not getattr(config, "budget_extend_enabled", True) or not state.can_extend_budget():
        return False
    if trigger_kind not in ("turns", "seconds", "tool_calls"):
        return False
    key = (
        "extend_seconds"
        if trigger_kind == "seconds"
        else ("extend_tool_calls" if trigger_kind == "tool_calls" else "extend")
    )
    if not verdict.get(key):
        return False

    b = state.budgets
    added: list[str] = []

    if trigger_kind == "turns" or (b.max_turns > 3 and (b.max_turns - state.turn) <= 5):
        ex_t = max(0, int(getattr(config, "budget_extend_turns", 10)))
        if ex_t > 0 and b.max_turns > 0:
            b.max_turns += ex_t
            added.append(f"+{ex_t} 轮")

    if trigger_kind == "tool_calls" or (
        b.max_tool_calls > 6 and (b.max_tool_calls - b.tool_calls_used) <= 10
    ):
        ex_tc = max(0, int(getattr(config, "budget_extend_tool_calls", 20)))
        if ex_tc > 0 and b.max_tool_calls > 0:
            b.max_tool_calls += ex_tc
            added.append(f"+{ex_tc} 工具")

    if trigger_kind == "seconds" or (
        b.max_seconds > 45.0 and (b.max_seconds - state.elapsed_s) <= 90.0
    ):
        ex_s = max(0.0, float(getattr(config, "budget_extend_seconds", 180.0)))
        if ex_s > 0 and b.max_seconds > 0:
            b.max_seconds = max(b.max_seconds + ex_s, state.elapsed_s + ex_s)
            added.append(f"+{ex_s:.0f}s")

    if not added:
        return False

    state.budget_extensions_used += 1
    state.budget_extended = True
    seq = (
        f"第 {state.budget_extensions_used}/{state.budget_max_extensions} 次"
        if state.budget_max_extensions > 0
        else f"第 {state.budget_extensions_used} 次"
    )
    mode_tag = "预续期" if proactive else "续期"
    span = " / ".join(added)
    state.budget_reason = f"{verdict['label']}（{seq}{mode_tag}：{span}）"
    log.info("任务 %s 预算%s（%s）：%s [%s]", state.task_id, mode_tag, seq, span, verdict["label"])
    bus.error(
        "budget_extended",
        f"预算{mode_tag}（{seq}）{span}：{verdict['label']}（仍在推进且无循环/冲突）",
        fatal=False,
        turn=state.turn,
    )
    return True
