"""
运行中插话纠偏（Mid-Run Steering · Wave 2）

对齐 Claude Code / OpenAI Codex CLI / OpenHands 的运行中指令注入机制：
  - 用户在任务执行中途（运行中或排队中）可随时发送补充说明或纠偏指令，无需强停重跑；
  - 插话按 FIFO 入队，在安全的循环检查点（ACT 模型调用前 / 文本收尾前）以追加方式
    并入 `_history` 末尾，严格保持 `assistant(tool_calls) → tool(...)` 协议不变量，
    同时不破坏已建立的 KV Prompt Cache 前缀；
  - 生效后的插话同步记入 `TaskState.steering_notes`，确保长任务发生上下文压缩后
    `build_state_block()` 依然保留用户的纠偏意图，且不放宽权限/路径安全边界。
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from ..events import EventBus
from ..models.adapter import Message

MAX_PENDING_STEERS = 20
MAX_STEER_TEXT_CHARS = 4_000
MAX_STATE_STEERING_NOTES = 20


@dataclass
class SteerMessage:
    """单条运行中用户插话。"""

    steer_id: str
    text: str
    created_at: float = field(default_factory=time.time)
    turn_queued: int = 0

    def to_note_dict(self, *, applied_turn: int) -> dict[str, Any]:
        return {
            "id": self.steer_id,
            "text": self.text,
            "turn": int(applied_turn),
            "ts": self.created_at,
        }


def normalize_steer_text(raw: str) -> str:
    """清理用户输入：去首尾空白；兼容显式 `/steer ` 前缀；限制超长输入。"""
    text = (raw or "").strip()
    if text.lower().startswith("/steer "):
        text = text[7:].strip()
    elif text.lower() == "/steer":
        return ""
    if len(text) > MAX_STEER_TEXT_CHARS:
        text = text[:MAX_STEER_TEXT_CHARS].rstrip() + "…（过长已截断）"
    return text


class SteerInbox:
    """单任务的运行中插话队列（同一事件循环内同步操作，无竞态）。"""

    def __init__(self, *, max_pending: int = MAX_PENDING_STEERS) -> None:
        self._max_pending = max(1, int(max_pending))
        self._items: list[SteerMessage] = []

    def has_pending(self) -> bool:
        return bool(self._items)

    def pending_count(self) -> int:
        return len(self._items)

    def enqueue(self, raw_text: str, *, turn: int = 0) -> SteerMessage:
        text = normalize_steer_text(raw_text)
        if not text:
            raise ValueError("empty_steer")
        if len(self._items) >= self._max_pending:
            raise OverflowError("steer_queue_full")
        msg = SteerMessage(
            steer_id=f"st_{uuid.uuid4().hex[:8]}",
            text=text,
            created_at=time.time(),
            turn_queued=int(turn),
        )
        self._items.append(msg)
        return msg

    def drain(self) -> list[SteerMessage]:
        if not self._items:
            return []
        items = list(self._items)
        self._items.clear()
        return items

    def clear(self) -> None:
        self._items.clear()


def render_steer_message(items: list[SteerMessage]) -> Message:
    """将 1 条或连续多条插话拼为单条 append-only 用户消息，保持对话结构与 KV 前缀稳定。"""
    if len(items) == 1:
        body = items[0].text
    else:
        body = "\n".join(f"{i}. {it.text}" for i, it in enumerate(items, 1))
    content = (
        "[用户运行中插话纠偏 / Mid-Run Steer]\n"
        "用户在任务执行中途发来新的补充指令（无需重开任务，请在当前已收集证据和改动的基础上立刻按此调整后续行动；"
        "不得放宽既有权限模式或禁止路径约束）：\n"
        f"{body}"
    )
    return Message.user(content)


def apply_pending_steers(
    inbox: SteerInbox,
    history: list[Message],
    state: Any,
    bus: EventBus,
) -> list[SteerMessage]:
    """
    在安全检查点将待处理插话注入对话历史与状态：
      1. 原子排空 FIFO 队列；
      2. 尾部追加单条 `Message.user(...)`（不破坏 KV Cache 前缀与工具消息配对）；
      3. 记录进 `state.steering_notes`（压缩后仍可在权威状态块中留存）；
      4. 重置 `reflect_streak` 与 `consecutive_errors`，给模型按新指令推进的空间；
      5. 逐条广播 `user.steer` (`status="applied"`) 供前后端与时间线追踪。
    """
    items = inbox.drain()
    if not items:
        return []

    history.append(render_steer_message(items))

    notes = getattr(state, "steering_notes", None)
    if isinstance(notes, list):
        for it in items:
            notes.append(it.to_note_dict(applied_turn=state.turn))
        if len(notes) > MAX_STATE_STEERING_NOTES:
            del notes[:-MAX_STATE_STEERING_NOTES]

    # 用户给出新方向后重置无进展与连续错误计数（不修改权限/路径约束与总预算）
    if hasattr(state, "reflect_streak"):
        state.reflect_streak = 0
    if hasattr(state, "consecutive_errors"):
        state.consecutive_errors = 0

    for it in items:
        bus.user_steer(
            it.steer_id,
            it.text,
            status="applied",
            pending_count=0,
            turn=state.turn,
        )
    return items
