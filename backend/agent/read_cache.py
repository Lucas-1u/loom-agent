"""
Loom Agent · 文件读取缓存与上下文复用清单（从 AgentCore 拆出，P2 §4.2）

★ 单向依赖铁律：只依赖同包及 models/tools，严禁 import server/。
"""

from __future__ import annotations

from typing import Any

from ..models.adapter import Message, ToolCall
from ..tools.base import ToolResult
from .scope import norm_rel as _scope_norm
from .state import TaskState


def read_cache_header(path: str, h: str, lines: Any) -> str:
    """读取结果的标记行（用于识别上下文里是否已有同一份内容）。"""
    return f"[读取 {path} | sha256:{h} | {lines} 行]"


_NON_FULL_MARKERS = (
    "完整内容存于：",
    "[... 工具结果中间部分已修剪 ...]",
    "此结果因上下文长度限制被压缩",
)


def _has_full_content(content: str, header: str) -> bool:
    if not content or header not in content:
        return False
    return not any(m in content for m in _NON_FULL_MARKERS)


def build_read_index(state: TaskState, history: list[Message]) -> list[dict[str, Any]]:
    """
    生成「已读取文件清单」：让模型决定是否需要重读文件。

    最多保留最近 8 条（按轮次倒序），避免清单自身膨胀。
    """
    out: list[dict[str, Any]] = []
    for path, info in (state.read_cache or {}).items():
        h = str(info.get("hash") or "")
        header = read_cache_header(path, h, info.get("lines"))
        in_ctx = any(
            m.role == "tool" and _has_full_content(m.content or "", header)
            for m in history
        )
        out.append({
            "path": path,
            "hash": h[:12],
            "turn": info.get("turn"),
            "lines": info.get("lines"),
            "range": info.get("range"),
            "in_context": in_ctx,
        })
    out.sort(key=lambda x: -(x.get("turn") or 0))
    return out[:8]


def track_read_cache(state: TaskState, tc: ToolCall, res: ToolResult) -> None:
    """维护任务级读取缓存：记录新读取的 hash；文件被修改时主动使缓存失效。"""
    if not res.ok or not isinstance(res.data, dict):
        return
    data = res.data
    if tc.name == "read_file" and data.get("path"):
        path = _scope_norm(str(data["path"]))
        h = str(data.get("hash") or "")
        prev = state.read_cache.get(path)
        if prev and prev.get("hash") and h and prev["hash"] != h:
            state.cache_notes.append(
                f"{path} 在第 {prev.get('turn')} 轮之后被改动"
                f"（hash {prev.get('hash')} → {h}）"
            )
        state.read_cache[path] = {
            "hash": h,
            "lines": data.get("lines"),
            "size": data.get("size"),
            "turn": state.turn,
            "range": data.get("range"),
        }
    change = data.get("change") if isinstance(data.get("change"), dict) else None
    if change and change.get("path"):
        path = _scope_norm(str(change["path"]))
        if path in state.read_cache:
            state.cache_notes.append(f"{path} 已被 Agent 修改，读取缓存失效")
            state.read_cache.pop(path, None)


def read_cache_marker(
    state: TaskState,
    history: list[Message],
    tc: ToolCall,
    res: ToolResult,
) -> str | None:
    """
    同一文件、同一 hash 之前已经读过，且那份原文仍在上下文中 → 返回轻量复用标记。
    """
    if tc.name != "read_file" or not res.ok or not isinstance(res.data, dict):
        return None
    path = _scope_norm(str(res.data.get("path") or ""))
    h = str(res.data.get("hash") or "")
    if not path or not h:
        return None
    header = read_cache_header(path, h, res.data.get("lines"))
    for m in history:
        if m.role == "tool" and _has_full_content(m.content or "", header):
            prev = state.read_cache.get(path) or {}
            return (
                f"（读取复用：{path} 与第 {prev.get('turn', '?')} 轮读到的内容完全一致，"
                f"hash={h}，{res.data.get('lines')} 行。上下文里已有同一份内容，"
                f"此处不再重复贴出；如需重新查看请指定 offset/limit。）"
            )
    return None
