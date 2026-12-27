"""
Loom Agent v0.1 · 上下文构建（State → messages）

★ 本模块的定位：**单向派生**。

    TaskState ──派生──▶ messages[] ──▶ 模型

  反向**绝不成立**。程序永远是 TaskState 说了算。
  这样做的直接好处：上下文可以被任意裁剪、压缩、重排，
  而程序的判断（证据够不够、轮次用完没）丝毫不受影响。

────────────────────────────────────────────────────────────────
为什么需要单独一层，而不是边跑边 append 消息？
────────────────────────────────────────────────────────────────
老项目就是边跑边 append（messages 数组从头传到尾），带来三个问题：

  ① **无法裁剪**。上下文一长，要么爆窗口，要么历史全丢。
  ② **无法重放**。要重现一次运行，得把消息数组存下来。
  ③ **协议脆弱**。OpenAI 要求带 tool_calls 的 assistant 消息后面
     必须紧跟对应数量的 tool 消息。手工 append 极易破坏这个不变量
     （比如工具被 Policy 拒绝、没产生 tool 消息，就 400 了）。

  用「每次重新构建」的方式，这些不变量能在**一个地方**统一保证。

────────────────────────────────────────────────────────────────
上下文组成（严格从稳定到易变，这是刻意的顺序）
────────────────────────────────────────────────────────────────
    [0] system      稳定：身份 + 边界 + 工具清单   ← 不变，命中前缀缓存
    [1] user        稳定：用户任务原文
    [2] knowledge   可选：项目资料（RAG，在 ACT 阶段起保持稳定）
    [3..n] 历史轮次  只追加（append-only）：assistant / tool / user
    [n+1] 动态尾部   易变：合并「当前计划」与「当前进度提醒」
    [n+2] 阶段提示   易变：当前阶段（PLAN / ACT / REFLECT / FINAL）

为什么要把「计划」和「当前进度提醒」合并放到历史之后？
  → 一方面，模型对尾部上下文注意力最高；
  → 更重要的是，「当前计划」的步骤状态（[ ] → [→] → [x]）每轮都会变，
    放在历史之后才能保证 [0..n] 前缀跨轮字节级一致，真正激活 LLM KV Prompt Cache。
"""

from __future__ import annotations

from typing import Any

from ..models.adapter import ImageRef, Message, ToolCall
from ..config import MAX_TOOL_RESULT_CHARS
from .state import TaskState, TaskStatus


# --------------------------------------------------------------------------- #
# 轮次消息组
# --------------------------------------------------------------------------- #
class TurnBuilder:
    """
    构建一个轮次的消息组，并保证 OpenAI 协议不变量。

    ★ 不变量：「带 tool_calls 的 assistant，后面必须紧跟**每个** tool_call 对应的 tool 消息」

    破坏它的典型场景：
      · 模型请求调 2 个工具，Policy 拒绝了 1 个 → 只 append 1 条 tool 消息 → 400
      · 工具抛异常没产出消息 → 少一条 → 400

    本类通过在 finish() 时**补齐缺失的 tool 消息**来保证不变量。
    """

    def __init__(self) -> None:
        self._assistant: Message | None = None
        # 本轮工具产出的图片引用（#12）：tool 消息装不下，build() 时单独补一条 user
        self._pending_images: list[ImageRef] = []
        self._tool_msgs: list[Message] = []
        self._expected_ids: list[str] = []
        self._seen_ids: set[str] = set()
        # 缺失 tool 消息时的默认占位文案
        self._default_reason: str = "该调用未被执行（被策略拒绝或未获批准）。请换一种方式，或询问用户。"

    # ---- 添加 assistant（可能带 tool_calls）-------------------------------
    def add_assistant(self, content: str, tool_calls: list[ToolCall], reasoning: str = "") -> "TurnBuilder":
        self._assistant = Message.assistant(text=content, tool_calls=tool_calls, reasoning=reasoning)
        self._expected_ids = [tc.id for tc in tool_calls]
        self._default_reason = "该调用未被执行（被策略拒绝或未获批准）。请换一种方式，或询问用户。"
        self._tool_msgs = []
        self._seen_ids = set()
        return self

    # ---- 添加一条 tool 结果 ----------------------------------------------
    def add_tool(self, call_id: str, name: str, content: str,
                 images: list[ImageRef] | None = None) -> "TurnBuilder":
        """
        追加一条工具结果消息。

        ★ `images` 先收着、不挂在 tool 消息上：OpenAI 的 tool 消息**只允许文本 part**，
          带 image_url 会被拒。图片统一在 build() 末尾作为一条 user 消息补上
          （tool 消息全部覆盖完之后再插 user 是合法的）。
        """
        self._tool_msgs.append(Message.tool_result(call_id, name, content))
        if images:
            self._pending_images.extend(images)
        self._seen_ids.add(call_id)
        return self

    def add_missing_tools(self, name_map: dict[str, str], reason: str) -> "TurnBuilder":
        """
        为「没有产生实际 tool 消息」的调用补齐占位消息。

        什么情况下会有缺失？
          · Policy 拒绝（路径越界 / 熔断 / 预算耗尽）—— 这是主要来源
          · 工具执行抛了未捕获异常
        这两种都是**正常会发生**的，不是异常情况，所以必须处理。
        """
        for cid in self._expected_ids:
            if cid in self._seen_ids:
                continue
            self.add_tool(cid, name_map.get(cid, "unknown"), reason)
        return self

    # ---- 产出 --------------------------------------------------------------
    def build(self) -> list[Message]:
        """
        产出消息组。

        ★ 这里**强制保证协议不变量**，而不是依赖调用方记得调 add_missing_tools：
          ① 补齐缺失的 tool 消息（否则 OpenAI 会 400）
          ② 按 tool_calls 的顺序重排（否则顺序错乱，部分供应商也会报错）

        把不变量放在「产出那一刻」统一保证，比散落在各个调用点更可靠 ——
        调用方漏掉一步不会造成线上 400，这正是「一个地方统一保证」的价值。
        """
        out: list[Message] = []
        if self._assistant is None:
            return out
        out.append(self._assistant)

        # 按 call_id 归集，再按 _expected_ids 顺序输出
        by_id: dict[str, Message] = {m.tool_call_id: m for m in self._tool_msgs}

        for cid in self._expected_ids:
            msg = by_id.pop(cid, None)
            if msg is None:
                msg = Message.tool_result(cid, "unknown", self._default_reason)
            out.append(msg)

        # 不在 expected 里的（模型给了未声明的 id，罕见）追加到末尾，不静默丢弃
        for extra in self._tool_msgs:
            if extra.tool_call_id in by_id:
                out.append(extra)

        # ---- 图片观察（对比表 #12）----------------------------------------
        # ★ 为什么单开一条 user 消息，而不是塞进 tool 消息：
        #   OpenAI 的 tool 消息 content 只接受文本 part，带 image_url 会被拒。
        #   此刻 assistant 的 tool_calls 已全部被 tool 消息覆盖，
        #   在其后插一条 user 是合法序列。
        if self._pending_images:
            labels = "、".join(img.label or "截图" for img in self._pending_images)
            out.append(
                Message.user(
                    f"（以下是本轮工具产出的图片：{labels}。请按图上的实际内容判断，"
                    f"不要凭文字描述猜测。）",
                    images=self._pending_images,
                )
            )

        return out


# --------------------------------------------------------------------------- #
# 图像块卸载（对比表 #12）
# --------------------------------------------------------------------------- #
def offload_images(msgs: list[Message], keep_recent: int) -> int:
    """
    把上下文里"过早"的图片卸载成文本占位符。返回卸载了多少张。

    ★ 策略：保留**最近** keep_recent 张，更早的全部卸载。
      为什么按张数而不是字节/token：各家的图片计价口径不一致（按张/按像素/
      按 token 推算），按张数最可预测；单张过大另由 ImageRef.to_part 的
      max_bytes 拦（读不出来就降级成一句说明）。

    ★ 为什么从后往前数：模型对"最近的观察"最敏感，旧的截图往往已经过时
      （点了三次、截了三次，前两张描述的是同一个界面）。

    ★ 卸载 ≠ 删除：原文件还在磁盘上，占位符里写明路径，模型需要时可以
      按路径再读（capture 的文件本来就在工作区里）。

    ★ 这是"请求前主动卸载"，不是 DSH 那种"被 Provider 拒绝后再重试"：
      Loom 拿不到明确的图片预算信号，等报错再改代价更大（一次完整请求
      已经白花了）。宁可早卸一张。
    """
    if keep_recent < 0:
        return 0
    slots = [(i, j) for i, m in enumerate(msgs) for j in range(len(m.images))]
    if len(slots) <= keep_recent:
        return 0

    drop = slots[: len(slots) - keep_recent]
    by_msg: dict[int, set[int]] = {}
    for i, j in drop:
        by_msg.setdefault(i, set()).add(j)

    for i, idxs in by_msg.items():
        m = msgs[i]
        dropped = [img for j, img in enumerate(m.images) if j in idxs]
        m.images = [img for j, img in enumerate(m.images) if j not in idxs]
        note = "；".join(f"{img.label or '截图'}（{img.path}）" for img in dropped)
        m.content = (m.content + f"\n\n［图片已卸载，原文件仍在：{note}］").strip()
    return len(drop)


# --------------------------------------------------------------------------- #
# 上下文构建器
# --------------------------------------------------------------------------- #
class ContextBuilder:
    """
    由 TaskState 构建完整的消息序列。

    刻意做成**无状态**的纯函数式组件 —— 同样的 State 构建两次得到同样的消息。
    这让「重放一次运行」变成可能：只要有 State 快照，就能重建上下文。
    """

    def __init__(
        self,
        *,
        max_tool_result_chars: int = MAX_TOOL_RESULT_CHARS,
        keep_full_results: int = 3,
        keep_images: int = 24,
        sliding_compress: bool = False,
    ) -> None:
        # 最近 N 个工具结果喂完整内容，更早的降级成摘要（仅在滑动模式或显式调用时使用）
        self.max_tool_result_chars = max_tool_result_chars
        self.keep_full_results = keep_full_results
        # 上下文里最多保留几张图（#12）：更早的卸载成文本占位符。
        # 默认 2 —— 够模型"看当前界面 + 对照上一张"，又不至于把请求撑爆。
        self.keep_images = keep_images
        # 默认关闭每轮滑动截断（P1 §3.2）：避免每新增 1 条 tool 结果就改写前缀破坏 KV Cache；
        # 历史缩减交由压缩检查点（prune_messages / ContextCompactor / compress_before_idx）固定处理。
        self.sliding_compress = sliding_compress
        # 最近一次 build 卸载了几张图（观测用，不影响行为）
        self.last_offloaded_images = 0

    # ===================================================================== #
    # 主入口
    # ===================================================================== #
    def build(
        self,
        state: TaskState,
        *,
        system_prompt: str,
        history: list[Message],
        include_plan: bool = True,
        include_reminder: bool = True,
        phase_hint: str = "",
        compress_before_idx: int | None = None,
        prior_messages: list[Message] | None = None,
        goal_after_prefix: int = 0,
    ) -> list[Message]:
        """
        组装消息序列（严格按稳定 → 易变排列，最大化 KV Prompt Cache 前缀命中率）。

        参数 history 是「已发生的轮次消息」（由 AgentCore 累积维护）。
        `prior_messages` 用于同 Session 多轮对话衔接（排在当前 goal 之前，只追加不篡改前缀）；
        `goal_after_prefix` 用于改写目标的分支任务（把新 goal 放在分支历史前缀之后，保持时间顺序）。
        """
        msgs: list[Message] = [Message.system(system_prompt)]

        # ---- 同 Session 历史轮次衔接（P0-3：append-only 前缀）--------------
        if prior_messages:
            msgs.extend(prior_messages)

        # ---- 历史轮次（默认只追加，仅在检查点固定或显式开启滑动时截断）--
        if compress_before_idx is not None:
            rendered_history = self.compress_history(history, compress_before_idx=compress_before_idx)
        elif self.sliding_compress:
            rendered_history = self.compress_history(history)
        else:
            rendered_history = list(history)

        knowledge = self.render_knowledge(state)

        # ---- 当前目标 + 项目资料 + 历史轮次（按时间顺序组装）--------------
        if goal_after_prefix > 0 and goal_after_prefix <= len(rendered_history):
            msgs.extend(rendered_history[:goal_after_prefix])
            msgs.append(Message.user(state.goal))
            if knowledge:
                msgs.append(Message.system(knowledge))
            msgs.extend(rendered_history[goal_after_prefix:])
        else:
            msgs.append(Message.user(state.goal))
            if knowledge:
                msgs.append(Message.system(knowledge))
            msgs.extend(rendered_history)

        # ---- 动态尾部：当前计划 + 当前进度提醒（最易变，合并放历史之后）--
        # ★ 计划步骤状态（[ ] → [→] → [x]）每轮都在变，必须放到 history 之后，
        #   否则每轮都会从消息 [2] 起失效全部 KV Cache。
        tail_blocks: list[str] = []
        if include_plan and state.plan:
            tail_blocks.append(self.render_plan(state))
        elif include_plan and state.plan_note:
            tail_blocks.append(f"# 关于计划\n{state.plan_note}")
        todo_anchor = self.render_todo_anchor(state)
        if todo_anchor:
            tail_blocks.append(todo_anchor)
        if include_reminder:
            tail_blocks.append(self.render_progress(state))
        if tail_blocks:
            msgs.append(Message.system("\n\n".join(tail_blocks)))

        # ---- 阶段提示（如 PLAN / REFLECT 要求 JSON）----------------------
        if phase_hint:
            msgs.append(Message.system(phase_hint))

        # ---- 图像块卸载（#12）--------------------------------------------
        # ★ 放在**最后一刻**执行：前面的压缩/裁剪都可能改变图片数量，
        #   只有这里才是"真正要发给模型的那一份"。
        self.last_offloaded_images = offload_images(msgs, self.keep_images)

        return msgs

    # ===================================================================== #
    # 渲染
    # ===================================================================== #
    @staticmethod
    def render_knowledge(state: TaskState) -> str:
        """
        渲染检索到的项目资料块（M3）。

        ★ 为什么原样返回 state 里存的字符串，而不是在这里重新拼：
          这样"模型实际看到的资料"与 state 里留痕的**是同一份字节**，
          审计/前端/测试都不用担心两处格式漂移。拼装逻辑在
          `agent/rag/service.py::build_context_block`（唯一一处）。
        ★ 没有命中就返回空串 —— 绝不塞一个"没有检索到资料"的空块，
          那只会白烧 token 并让模型以为必须引用点什么。
        """
        return state.rag_context_block or ""

    @staticmethod
    def render_plan(state: TaskState) -> str:
        lines = ["# 当前计划"]
        for step in state.plan:
            mark = {
                "pending": "[ ]",
                "in_progress": "[→]",
                "done": "[x]",
                "skipped": "[-]",
                "failed": "[!]",
            }.get(step.status.value, "[ ]")
            lines.append(f"{mark} {step.index + 1}. {step.title}")
        if state.plan_note:
            lines.append(f"\n备注：{state.plan_note}")
        return "\n".join(lines)

    @staticmethod
    def render_todo_anchor(state: TaskState) -> str:
        """渲染持久任务清单与关键进展笔记（放在尾部动态区，跨压缩/裁剪全程保留）。"""
        todos = getattr(state, "todos", None) or []
        notes = getattr(state, "progress_notes", None) or []
        if not todos and not notes:
            return ""
        lines: list[str] = ["# 持久任务清单与进展锚点（跨压缩保留）"]
        if todos:
            marks = {"done": "[x]", "in_progress": "[→]", "pending": "[ ]", "blocked": "[!]"}
            for t in todos:
                m = marks.get(getattr(t, "status", "pending"), "[ ]")
                tid = f"({t.id}) " if getattr(t, "id", "") else ""
                note = f" —— {t.note}" if getattr(t, "note", "") else ""
                lines.append(f"- {m} {tid}{t.content}{note}")
        if notes:
            lines.append("\n## 关键进展笔记")
            for n in notes:
                lines.append(f"- {n}")
        return "\n".join(lines)

    @staticmethod
    def render_progress(state: TaskState) -> str:
        """
        进度提醒。

        ★ 为什么要把「证据数」写进提示词？
          因为 C3 要求至少一条证据才能收尾。如果模型不知道这条规则，
          它会在第一轮就急着给结论，然后被程序拒绝，白跑一轮。

          把约束**提前告知**，比事后拒绝便宜得多。
          这是一个通用经验：程序侧的硬规则，应当尽量体现在提示词里。

        ★ 为什么**绝不**把预算上限、剩余轮次/工具配额、自动续期状态写进提示词？
          预算限制、多轴联动续期与循环/错误熔断均属于后端内部安全护栏。
          实测若暴露 `turn / max_turns` 或剩余配额，模型会自行做减法并在高轮次时
          产生“快到上限”的焦虑，进而带伤草率交付有缺陷的中间产物，而不是冷静重构或换路。
        """
        b = state.budgets
        lines = [
            "# 当前进度",
            f"- 已获得有效观测：{len([e for e in state.evidence_summary if e.ok])} 条"
            f"（收尾前至少需要 {b.min_evidence} 条）",
        ]

        if state.consecutive_errors >= 2:
            lines.append(f"- ⚠ 已连续失败 {state.consecutive_errors} 次，请换一种方法，不要重复同样的调用")

        if state.tool_events:
            lines.append("\n# 最近的工具调用")
            for ev in state.tool_events[-5:]:
                flag = "成功" if ev.ok else f"失败({ev.error_kind})"
                lines.append(f"- `{ev.tool}` → {flag}：{ev.summary[:80]}")

        # ---- 第五批：范围冲突与读取缓存状态 ------------------------------
        # ★ 这两样必须在**每一轮**都出现在模型眼前：
        #   冲突 → 模型才会知道自己撞了权限墙，而不是反复重试；
        #   缓存 → 模型才知道某个文件它已经读过，不必重复读。
        if getattr(state, "scope_conflicts", None):
            lines.append("\n# ⚠ 任务要求与权限范围存在冲突（需要用户授权，不要擅自扩大权限）")
            for c in state.scope_conflicts[:5]:
                lines.append(f"- {c.get('path')}：{c.get('reason')}")
        if getattr(state, "cache_notes", None):
            lines.append("\n# 文件读取状态")
            for note in state.cache_notes[-4:]:
                lines.append(f"- {note}")

        # ---- 第六批：已读取文件清单 + 复用规则 --------------------------
        # ★ 目的：让模型**主动复用**已读内容，而不是机械地再读一遍。
        #   只放索引与状态（不放全文），避免"为了省读取而涨上下文"的反效果。
        idx = getattr(state, "read_index", None)
        if idx:
            lines.append("\n# 已读取文件（复用指南）")
            lines.append("规则：原文仍在上下文且文件未变化 → 直接用，不必重读；"
                         "原文已被压缩 → 需要精确内容时重新读取；"
                         "不确定文件是否变化 → 重新读取；此清单不改变任何权限。")
            for item in idx:
                avail = "原文在上下文中可用" if item.get("in_context") else "原文已被压缩（需要时请重读）"
                rng = f"，范围 {item.get('range')}" if item.get("range") else ""
                lines.append(
                    f"- {item.get('path')}｜hash:{item.get('hash')}｜"
                    f"{item.get('lines')} 行{rng}｜{avail}"
                )

        return "\n".join(lines)

    def compress_history(
        self,
        history: list[Message],
        *,
        compress_before_idx: int | None = None,
    ) -> list[Message]:
        """
        历史压缩：按固定检查点边界（`compress_before_idx`）或保留最近 N 个工具结果截断更早内容。

        ★ 当提供 `compress_before_idx` 时，仅对该固定下标之前的长 tool 消息截断，
          后续追加轮次不会滑动边界，从而保持压缩检查点之间前缀完全稳定；
        ★ 当 `compress_before_idx is None` 时，保留最近 `keep_full_results` 条 tool 结果
          （供显式 `sliding_compress=True` 或直接单元测试使用）。
        """
        if compress_before_idx is not None:
            keep_from = max(0, compress_before_idx)
            if keep_from == 0:
                return list(history)
        else:
            # 找出所有 tool 消息的位置
            tool_idx = [i for i, m in enumerate(history) if m.role == "tool"]
            if len(tool_idx) <= self.keep_full_results:
                return list(history)

            # 保留最后 keep_full_results 条，其余截断
            keep_from = tool_idx[-self.keep_full_results]

        out: list[Message] = []
        for i, m in enumerate(history):
            if m.role == "tool" and i < keep_from and len(m.content) > 400:
                truncated = self._summarize_tool_content(m.content)
                out.append(
                    Message(
                        role="tool",
                        content=truncated,
                        tool_call_id=m.tool_call_id,
                        tool_name=m.tool_name,
                    )
                )
            else:
                out.append(m)
        return out

    @staticmethod
    def _summarize_tool_content(content: str, head: int = 300) -> str:
        """把一条过长的工具结果压成「开头小结 + 截断标记」。"""
        head_text = content[:head].rstrip()
        return (
            f"{head_text}\n\n…（此结果因上下文长度限制被压缩，"
            f"原长 {len(content)} 字符。如需完整内容可重新读取）"
        )

    # ===================================================================== #
    # 估计
    # ===================================================================== #
    @staticmethod
    def estimate_chars(messages: list[Message]) -> int:
        """粗估字符数（用于日志与预算观察）。1 token ≈ 1.5 中文字符，仅供参考。"""
        n = 0
        for m in messages:
            n += len(m.content) + len(m.reasoning) + 40  # 40 大致是 role/结构开销
            for tc in m.tool_calls:
                n += len(tc.arguments_raw) + len(tc.name) + 20
        return n


# --------------------------------------------------------------------------- #
# 阶段提示
# --------------------------------------------------------------------------- #
PHASE_HINTS: dict[str, str] = {
    "plan": (
        "现在处于 PLAN 阶段。请先给出执行计划（JSON，见系统提示中的格式要求），"
        "不要在此阶段调用任何工具。"
    ),
    "act": (
        "现在处于 ACT 阶段。请根据计划决定下一步动作："
        "需要调用工具就调用；若已掌握足够信息，就直接给出最终答复。"
    ),
    "reflect": (
        "现在处于 REFLECT 阶段。请评估进展（JSON，见系统提示），"
        "不要在此阶段调用工具。"
    ),
    "final": (
        "现在处于 FINAL 阶段。工具观测已经结束，请直接给出面向用户的最终答复，"
        "不要调用任何工具。"
    ),
}


def phase_hint(phase: str, *, extra: str = "") -> str:
    base = PHASE_HINTS.get(phase, "")
    if extra:
        return f"{base}\n\n{extra}".strip()
    return base
