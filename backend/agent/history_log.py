"""
消息历史持久化（M1-B）

★ 解决什么问题
----------------
第六批之前，模型对话历史 <code>AgentCore._history</code> 只存在于进程内存：
任务状态和事件都落了 SQLite，但"模型看到了什么"没有 —— 进程重启后
任务能查、不能续。这个模块把历史变成**任务关联的持久化记录**。

★ 本模块的定位（M1 边界，必须读）
----------------
1. 它是一条 **append-only 的过程记录**：每次追加按 seq 递增，重复写同一 seq
   会覆盖（幂等），压缩发生时追加一条 marker。
   它**不是**内存历史的实时镜像 —— 压缩后内存历史会变短，而日志不会删旧条目。
2. 持久化历史 ≠ 安全续跑。恢复安全边界见
   <code>AgentCore.restore_history</code> 的 RestoreReport：
   只要存在"工具可能已执行但结果不确定"的消息缺口，<b>safe_to_resume 就是 False</b>。
3. 失败不静默：追加失败会计入 <code>state.history_persist_errors</code> 并发
   <code>history_persist_failed</code> 事件 —— 绝不假装保存成功。
"""

from __future__ import annotations

import logging
from typing import Any, Protocol, runtime_checkable

import json

from ..models.adapter import Message, ToolCall

log = logging.getLogger("loom.history")


# --------------------------------------------------------------------------- #
# Message ↔ 持久化条目
# --------------------------------------------------------------------------- #
def messages_to_entries(messages: list[Message], *, start_seq: int) -> list[dict[str, Any]]:
    """把消息列表转成持久化条目（seq 从 start_seq 起连续递增）。"""
    out: list[dict[str, Any]] = []
    seq = start_seq
    for m in messages:
        tc_json = ""
        if m.tool_calls:
            tc_json = json.dumps(
                [{"id": tc.id, "name": tc.name, "arguments_raw": tc.arguments_raw}
                 for tc in m.tool_calls],
                ensure_ascii=False,
            )
        out.append({
            "seq": seq,
            "role": m.role,
            "content": m.content or "",
            "reasoning": m.reasoning or "",
            "tool_call_id": m.tool_call_id or "",
            "tool_name": m.tool_name or "",
            "tool_calls_json": tc_json,
        })
        seq += 1
    return out


def entries_to_messages(entries: list[dict[str, Any]]) -> list[Message]:
    """
    把持久化条目还原成消息（字段缺失时保守置空，不猜）。

    ★ tool_calls 必须还原：恢复安全检查（find_tool_call_gaps）依赖它 ——
      丢掉 tool_calls 就等于把"工具可能已执行"的证据抹掉了。
    """
    out: list[Message] = []
    for e in entries:
        tcs: list[ToolCall] = []
        raw = e.get("tool_calls_json") or ""
        if raw:
            try:
                for tc in json.loads(raw):
                    tcs.append(ToolCall(
                        tc.get("id") or "",
                        tc.get("name") or "",
                        tc.get("arguments_raw") or "{}",
                        None,
                    ))
            except (ValueError, TypeError):
                log.warning("tool_calls_json 解析失败，按无调用处理")
        out.append(Message(
            role=str(e.get("role") or "assistant"),
            content=str(e.get("content") or ""),
            reasoning=str(e.get("reasoning") or ""),
            # ★ 必须给 list，不能给 None：Message.tool_calls 的默认值是 []
            #   （各消费方直接 `for tc in m.tool_calls`），给 None 会在压缩器
            #   measure() 里炸掉 —— 恢复路径以前没跑过，这个坑一直没暴露。
            tool_calls=tcs,
            tool_call_id=str(e.get("tool_call_id") or "") or None,
            tool_name=str(e.get("tool_name") or "") or None,
        ))
    return out


def safe_branch_cut(messages: list[Message]) -> int:
    """
    返回可以安全截断的消息条数（前缀长度）：**不会切在 assistant 的 tool_calls
    和对应 tool 结果之间**。

    ★ 为什么不能想切哪条切哪条：
      分支派生会把前 N 条消息当作新任务的完整历史。如果正好切在
      「assistant 声明了 2 个 tool_calls、只跟了 1 条 tool 结果」的地方，
      新任务第一次调模型就被 OpenAI 协议拒绝（400，缺少 tool 消息）。
      这和 checkpoint 恢复的缺口检查是同一个风险，判据直接复用
      `find_tool_call_gaps`。

    ★ 返回的是**条数**，不是 seq：调用方自己映射到自己的存储序号。
    ★ 空历史返回 0（合法的空分支）。
    """
    # 逐前缀试探：从头开始找最大的无缺口前缀。
    # 消息量一般几十到几百条，O(n²) 在这里完全可接受；
    # 重要的是逻辑直白 —— 逐条加进去，一旦产生缺口就停。
    cut = 0
    pending = 0  # 还未被 tool 结果覆盖的 tool_call 数
    for i, m in enumerate(messages):
        if m.role == "assistant" and m.tool_calls:
            # 上一组必须已经收齐才能开新的一组
            if pending:
                break
            pending = len(m.tool_calls)
        elif m.role == "tool":
            if pending:
                pending -= 1
        elif pending:
            # 中间插了 user/system —— 协议上 tool 组还没完成
            break
        cut = i + 1
    # 尾部还挂着未完成的 tool_calls → 退回到那组 assistant 之前
    if pending:
        for i in range(cut - 1, -1, -1):
            if messages[i].role == "assistant" and messages[i].tool_calls:
                cut = i
                break
    return cut


def find_tool_call_gaps(messages: list[Message]) -> list[str]:
    """
    找出「assistant 声明了 tool_calls，但后面没有对应数量的 tool 结果」的缺口。

    ★ 为什么这是恢复安全性的核心检查：
      消息缺口意味着"工具可能已经执行、结果却没来得及保存" ——
      这种情况下重新执行可能造成重复副作用，跳过执行又会让模型基于不完整
      观察继续决策。M1 的立场：**存在缺口就禁止自动续跑**。
    """
    gaps: list[str] = []
    i = 0
    while i < len(messages):
        m = messages[i]
        if m.role == "assistant" and m.tool_calls:
            expected = len(m.tool_calls)
            got = 0
            j = i + 1
            while j < len(messages) and messages[j].role == "tool":
                got += 1
                j += 1
            if got < expected:
                names = ",".join(tc.name for tc in m.tool_calls)
                gaps.append(f"第 {i + 1} 条消息（{names}）缺少 {expected - got} 条工具结果")
            i = j
        else:
            i += 1
    return gaps


# --------------------------------------------------------------------------- #
# Sink 协议与实现
# --------------------------------------------------------------------------- #
@runtime_checkable
class HistorySink(Protocol):
    """历史落盘的抽象。core 不感知存储细节（SQLite / 测试假件 / 未来的 checkpointer）。"""

    async def append(self, task_id: str, entries: list[dict[str, Any]]) -> None: ...
    async def load(self, task_id: str) -> list[dict[str, Any]]: ...


class StoreHistorySink:
    """基于 <code>server/store.py</code> 的实现（task_history 表）。"""

    def __init__(self, store: Any) -> None:
        self._store = store

    async def append(self, task_id: str, entries: list[dict[str, Any]]) -> None:
        await self._store.append_history(task_id, entries)

    async def load(self, task_id: str) -> list[dict[str, Any]]:
        return await self._store.load_history(task_id)


class MemoryHistorySink:
    """测试/诊断用：存内存，接口一致。"""

    def __init__(self) -> None:
        self.by_task: dict[str, list[dict[str, Any]]] = {}
        self.fail_next: int = 0

    async def append(self, task_id: str, entries: list[dict[str, Any]]) -> None:
        if self.fail_next > 0:
            self.fail_next -= 1
            raise OSError("模拟历史落盘失败")
        self.by_task.setdefault(task_id, []).extend(entries)

    async def load(self, task_id: str) -> list[dict[str, Any]]:
        return list(self.by_task.get(task_id, []))


def dump_entries(entries: list[dict[str, Any]], *, head: int = 3) -> str:
    """诊断用：只打条目摘要，**绝不输出完整正文**（历史里可能有敏感内容）。"""
    parts = []
    for e in entries[:head]:
        parts.append(f"#{e.get('seq')}:{e.get('role')}({len(str(e.get('content') or ''))}字)")
    more = f" 等 {len(entries)} 条" if len(entries) > head else ""
    return "[" + ", ".join(parts) + more + "]"


# --------------------------------------------------------------------------- #
# 分支回溯判定 & 同会话多轮上下文衔接（P0-2 / P0-3）
# --------------------------------------------------------------------------- #
_AUDIT_FOOTER_MARKERS = (
    "\n---\n## 机器判定（非模型自述）",
    "\n---\n## 文件改动范围审计（机器生成）",
    "\n---\n⚠ 计划中仍有",
)


def strip_answer_footer(text: str) -> str:
    """去掉最终答复末尾的机器审计附录，避免跨轮回灌冗余噪音。"""
    s = (text or "").strip()
    if not s:
        return ""
    cut = len(s)
    for marker in _AUDIT_FOOTER_MARKERS:
        idx = s.find(marker)
        if idx >= 0 and idx < cut:
            cut = idx
    return s[:cut].strip()


def has_rewritten_branch_goal(entries: list[dict[str, Any]]) -> bool:
    """分支前缀是否因目标改写而回溯注入了源任务 goal（决定新 goal 排在前缀之后）。"""
    for e in entries or []:
        if str(e.get("role") or "") == "user" and "分支回溯注入" in str(e.get("content") or ""):
            return True
    return False


def build_session_prior_messages(
    tasks: list[dict[str, Any]],
    *,
    exclude_task_id: str = "",
    branch_task_ids: set[str] | None = None,
    max_turns: int = 6,
    max_chars: int = 12_000,
    max_answer_chars: int = 2_400,
) -> list[Message]:
    """
    从同一 Session 已结束的顶层/分支任务构建按时间升序的对话前缀 `[user, assistant, ...]`。

    规则：
      · 跳过未终态任务、当前任务自身、以及 `spawn_subtask`/`spawn_parallel` 派生的内部子任务；
      · 剥离机器审计尾注并按预算从最近往前截取，保证既不断片也不撑爆首轮上下文。
    """
    if max_turns <= 0 or max_chars <= 0 or not tasks:
        return []
    branches = branch_task_ids or set()
    candidates: list[tuple[str, str]] = []
    for t in tasks:
        tid = str(t.get("task_id") or "")
        if not tid or tid == exclude_task_id:
            continue
        if str(t.get("status") or "") not in ("done", "aborted", "failed"):
            continue
        parent = str(t.get("parent_task_id") or "").strip()
        if parent and tid not in branches:
            continue  # 跳过内部子任务，避免把子任务细节混进顶层会话流
        goal = str(t.get("goal") or "").strip()
        ans = strip_answer_footer(str(t.get("result") or ""))
        if not goal or not ans:
            continue
        if len(ans) > max_answer_chars:
            ans = ans[:max_answer_chars].rstrip() + "…（上轮答复已节选）"
        candidates.append((goal, ans))

    if not candidates:
        return []

    chosen: list[tuple[str, str]] = []
    used_chars = 0
    for goal, ans in reversed(candidates[-max_turns:]):
        cost = len(goal) + len(ans)
        if chosen and used_chars + cost > max_chars:
            break
        if not chosen and cost > max_chars:
            budget = max(200, max_chars - len(goal))
            ans = ans[:budget].rstrip() + "…"
            cost = len(goal) + len(ans)
        chosen.append((goal, ans))
        used_chars += cost

    chosen.reverse()
    out: list[Message] = []
    for goal, ans in chosen:
        out.append(Message.user(goal))
        out.append(Message.assistant(ans))
    return out
