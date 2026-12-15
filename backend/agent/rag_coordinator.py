"""
Loom Agent · 项目知识检索与引用溯源协调器（从 AgentCore 拆出，P2 §4.2）

★ 单向依赖铁律：只依赖同包及 models/tools/events，严禁 import server/。
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from ..events import EventBus
from ..models.adapter import ToolCall
from ..tools.base import ToolResult
from .rag.query import build_query
from .state import TaskState

log = logging.getLogger("loom.rag_coord")


def mark_rag_usage(state: TaskState) -> list[str]:
    """根据后续工具调用或最终答复中的路径/定位符引用情况，计算被实际使用的 RAG 命中。"""
    if not state.rag_hits:
        state.rag_used = []
        return []
    answer_text = state.final_answer or ""
    touched = {str((e.args or {}).get("path") or "") for e in state.tool_events}
    used: list[str] = []
    for hit in state.rag_hits:
        path = str(hit.get("path") or "")
        locator = str(hit.get("locator") or "")
        if not path:
            continue
        if path in touched or path in answer_text or (locator and locator in answer_text):
            used.append(locator or path)
    state.rag_used = used
    for q in state.rag_queries:
        if q.get("injected"):
            q["used"] = len(used)
    return used


def note_rag_sources(state: TaskState, answer: str) -> str:
    """在最终答复末尾补充机器判定的检索依据（仅当确有命中被后续步骤引用时）。"""
    used = mark_rag_usage(state)
    if not used or not state.rag_hits:
        return answer
    shown = "、".join(used[:4]) + ("…" if len(used) > 4 else "")
    block = (
        f"- 检索依据：注入的 {len(state.rag_hits)} 条资料中，"
        f"有 {len(used)} 条被后续步骤引用（{shown}）；"
        "其余资料未被引用，不作为结论依据。"
    )
    return answer.rstrip() + "\n\n" + block


async def retrieve_and_inject(
    state: TaskState,
    query: str,
    *,
    knowledge: Any,
    bus: EventBus,
    mode: str,
    k: int,
    query_source: str = "goal",
) -> None:
    """检索一次并把结果写进 state（含事件留痕）。自动路径用。"""
    if knowledge is None:
        return
    bus.rag_retrieve(
        {
            "query": query,
            "mode": mode,
            "k": k,
            "index": state.rag_index,
            "query_source": query_source,
        },
        turn=state.turn,
    )
    try:
        outcome = await asyncio.to_thread(knowledge.retrieve, state.workspace, query, k=k)
    except Exception as exc:  # noqa: BLE001
        bus.rag_result(
            {
                "query": query,
                "mode": mode,
                "count": 0,
                "found": 0,
                "chars": 0,
                "elapsed_ms": 0,
                "reason": "error",
                "injected": False,
                "error": f"{type(exc).__name__}: {exc}",
                "hits": [],
            },
            turn=state.turn,
        )
        return

    injected = bool(outcome.hits)
    payload = outcome.to_event()
    payload.update(
        mode=mode,
        injected=injected,
        query_source=query_source,
        retrieval=outcome.retrieval,
        degraded=outcome.degraded,
    )
    bus.rag_result(payload, turn=state.turn)
    state.rag_queries.append({
        "query": query,
        "mode": mode,
        "count": len(outcome.hits),
        "found": outcome.found,
        "chars": outcome.chars,
        "elapsed_ms": outcome.elapsed_ms,
        "injected": injected,
        "reason": outcome.reason,
        "query_source": query_source,
        "used": 0,
        "retrieval": outcome.retrieval,
        "degraded": outcome.degraded,
    })
    if injected:
        state.rag_hits = [{**h.to_dict(), "text": h.text} for h in outcome.hits]
        state.rag_context_block = knowledge.build_context_block(outcome)
        log.info(
            "任务 %s 预检索命中 %d 条（%d 字符），已注入上下文",
            state.task_id, len(outcome.hits), len(state.rag_context_block),
        )


async def prefetch_knowledge(
    state: TaskState,
    *,
    knowledge: Any,
    rag_auto: bool,
    fast_path: bool,
    bus: EventBus,
) -> None:
    """任务开始时增量建索引并用用户目标检索一次，命中即注入上下文。"""
    if knowledge is None or not getattr(knowledge, "usable", False) or not rag_auto:
        return
    if fast_path:
        return
    goal = (state.goal or "").strip()
    if not goal:
        return

    try:
        stats = await asyncio.to_thread(knowledge.ensure_indexed, state.workspace)
        state.rag_index = stats.to_dict()
    except Exception as exc:  # noqa: BLE001 —— 索引失败不能拖垮任务
        state.rag_index = {"error": f"{type(exc).__name__}: {exc}"}
        bus.rag_result(
            {
                "query": goal,
                "mode": "auto",
                "count": 0,
                "found": 0,
                "chars": 0,
                "elapsed_ms": 0,
                "reason": "index_error",
                "injected": False,
                "error": state.rag_index["error"],
                "hits": [],
            },
            turn=state.turn,
        )
        log.warning("任务 %s 建立索引失败：%s", state.task_id, exc)
        return

    query, source = build_query(goal)
    await retrieve_and_inject(
        state,
        query,
        knowledge=knowledge,
        bus=bus,
        mode="auto",
        k=knowledge.config.top_k,
        query_source=source,
    )


async def plan_knowledge(
    state: TaskState,
    titles: list[str],
    *,
    knowledge: Any,
    rag_auto: bool,
    fast_path: bool,
    bus: EventBus,
) -> None:
    """计划阶段产出步骤标题后按目标+步骤词做第二次有界检索。"""
    if knowledge is None or not getattr(knowledge, "usable", False) or not rag_auto:
        return
    if fast_path:
        return
    auto_done = sum(1 for q in state.rag_queries if str(q.get("mode", "")).startswith("auto"))
    if auto_done >= 2 or not titles:
        return
    query, source = build_query(state.goal, plan_steps=list(titles))
    if any(q.get("query") == query for q in state.rag_queries):
        return
    await retrieve_and_inject(
        state,
        query,
        knowledge=knowledge,
        bus=bus,
        mode="auto-plan",
        k=knowledge.config.top_k,
        query_source=source,
    )


def note_rag_tool_result(
    state: TaskState,
    tc: ToolCall,
    res: ToolResult,
    duration_ms: int,
    *,
    bus: EventBus,
) -> None:
    """模型主动调用 search_docs 之后补一对与自动路径一致的 RAG 事件与留痕。"""
    data = res.data if isinstance(res.data, dict) else {}
    hits = data.get("hits") or []
    payload = {
        "query": data.get("query") or str(tc.arguments.get("query") or ""),
        "mode": "tool",
        "count": len(hits),
        "found": data.get("found", len(hits)),
        "chars": sum(len(str(h.get("text") or "")) for h in hits),
        "elapsed_ms": data.get("elapsed_ms", duration_ms),
        "reason": "" if hits else (data.get("reason") or "no_hit"),
        "injected": bool(res.ok and hits),
        "hits": [{k: v for k, v in h.items() if k != "text"} for h in hits],
    }
    if not res.ok:
        payload["reason"] = "error"
        payload["error"] = (res.error or {}).get("message", res.summary)[:300]
    bus.rag_result(payload, turn=state.turn)
    state.rag_queries.append({
        "query": payload["query"],
        "mode": "tool",
        "count": payload["count"],
        "found": payload["found"],
        "chars": payload["chars"],
        "elapsed_ms": payload["elapsed_ms"],
        "injected": payload["injected"],
        "reason": payload["reason"],
    })
