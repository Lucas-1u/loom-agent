"""
Loom Agent · Agent Core（瘦内核单循环 + 声明式 Hooks 编排）

默认采用前沿 Coding Agent 瘦内核模式：
  - 单循环执行（`orchestrator="loop"`，零 LangGraph 启动开销；`graph`/`legacy` 保留可选）
  - 稳定静态前缀（`LOOM.md`/`AGENTS.md` 分层记忆 + 稳定 `tools[]` schema 保 KV Cache）
  - 连续只读工具并发批处理（`tool_batch`）+ 运行中插话纠偏（`steering`）
  - 生命周期 Hooks（`PreToolUse` / `PostToolUse` / `Stop`）承接确定性验证，前置 `PLAN` 与独立 `REFLECT` 默认关闭（可显式开启）

所有过程均以结构化 `Event` 经 `EventBus` 发出，且显式标记 `end_reason`（`agent_done` /
`no_more_actions` / `budget_*` / `repeated_call` / `too_many_errors` / `model_error` /
`verification_failed` / `hook_stop_failed` / `cancelled`）。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from pathlib import Path
from typing import Any, Callable

from ..events import Event, EventBus, EventType
from ..prompts.system import RISK_REVIEW_PROMPT
from ..config import MAX_TOOL_RESULT_CHARS
from ..models.adapter import ImageRef, Message, ModelAdapter, ModelError, ToolCall
from ..tools.base import ErrorKind, ToolContext, ToolResult
from ..tools.path_safety import normalize_root
from ..tools.registry import ToolRegistry, execute
from . import audit_gate, budget_policy, capability_guard, domain_verifier, hooks, project_memory, rag_coordinator, read_cache, steering, tool_batch
from .approval import args_fingerprint  # noqa: F401  # 保留导出：历史代码/测试可能引用
from .context import ContextBuilder, TurnBuilder, phase_hint
from .policy import Policy, make_context
from .compaction import (
    ContextCompactor,
    ContextStats,
    measure,
    measure_non_reasoning_chars,
)
from .history_log import (HistorySink, StoreHistorySink, dump_entries,
                          entries_to_messages, find_tool_call_gaps,
                          has_rewritten_branch_goal, messages_to_entries)
from .intent import (classify_intent, detect_scope_conflicts,
                     extract_scoped_allowed, extract_scoped_forbidden)
from .scope import hits as _scope_hits, norm_rel as _scope_norm, scan_tree, within_allowed
from .state import (
    Evidence,
    PlanStep,
    RiskLevel,
    TaskState,
    TaskStatus,
    normalize_session_mode,
)

log = logging.getLogger("loom.core")

# 计划步骤可声明的完成条件类型（第二批）。
# ★ 收敛成三种，是刻意的：模型很容易发明一堆花哨的 check 类型，
#   而程序只可能可靠判定这三种。不认识的类型回落到 observation。
_STEP_CHECKS = ("observation", "change", "command_ok")

# --------------------------------------------------------------------------- #
# M2.2：反思答复的「零进展」处理档位
# --------------------------------------------------------------------------- #
# ★ 这两个常数**不是"反思次数上限"**。判据是「两次反思答复之间有没有真实进展增量」
#   （工具调用 / 证据 / 命令 / 计划步进任一变化 → 有进展，计数归 1）。
#   只有在**连续零进展**时才会升级：
#     第 2 次零进展 → 发一次受控恢复提示（明确要求下一条是工具调用或答复）
#     第 3 次零进展 → 按 no_progress 终止，并在答复里说明判据
#   恢复只做一次：既然"零进展"这个事实没变，第二次恢复提示不会有新信息。
_REFLECT_STREAK_RECOVER = 2
_REFLECT_MAX_RECOVERIES = 1

_REFLECT_RECOVERY_PROMPT = (
    "[系统] 你刚刚又提交了一份进展汇报，而且自上一份以来**没有任何工具执行、"
    "没有新证据、计划也没有推进** —— 这不构成进展。\n"
    "下一条消息只能是以下两种之一：\n"
    "1) 一次真实的工具调用（list_files / read_file / edit_file / run_command 等），去真正推进下一步；\n"
    "2) 面向用户的最终答复正文（做了什么、结果如何、还有什么没做完）。\n"
    "不要再输出 progress/next_action/done 这类 JSON。"
    "如果确实无法继续，请在答复里直接说明卡在哪里，而不是重复汇报。"
)


# --------------------------------------------------------------------------- #
# 配置
# --------------------------------------------------------------------------- #
class AgentConfig:
    """AgentCore 的运行参数（与 config.BudgetConfig 解耦，便于测试注入）。"""

    def __init__(
        self,
        *,
        max_turns: int = 20,
        max_seconds: float = 300.0,
        max_tool_calls: int = 40,
        max_same_call_repeat: int = 3,
        max_errors: int = 5,
        approval_timeout_s: float = 180.0,
        min_evidence: int = 1,
        # 默认瘦内核：关闭前置 PLAN 与独立 REFLECT 阶段，编排默认单循环 loop；
        # 均保留显式开关供对照实验与历史单测兼容。
        use_plan_phase: bool = False,
        use_reflect_phase: bool | None = None,
        fast_path: bool = True,
        reflect_mode: str = "never",
        reflect_every_n_turns: int = 4,
        max_verification_retries: int = 2,
        verification_mode: str = "auto",
        max_hook_stop_retries: int = 2,
        hooks: Any = None,
        stream: bool = True,
        context_window: int = 0,
        compact_max_chars: int = 60_000,
        compact_keep_turns: int = 3,
        compact_long_turn_chars: int = 20_000,
        main_vision: bool = False,
        image_keep_recent: int = 24,
        budget_extend_turns: int = 10,
        budget_extend_tool_calls: int = 20,
        budget_max_extensions: int = -1,
        budget_extend_enabled: bool = True,
        desktop_max_seconds: float = 0.0,
        desktop_max_turns: int = 0,
        desktop_max_tool_calls: int = 0,
        budget_extend_seconds: float = 180.0,
        orchestrator: str = "loop",
        rag_auto: bool = False,
        spill: Any = None,
        checkpoint: Any = None,
        skills: Any = None,
    ) -> None:
        self.max_turns = max_turns
        self.max_seconds = max_seconds
        self.max_tool_calls = max_tool_calls
        self.max_same_call_repeat = max_same_call_repeat
        self.max_errors = max_errors
        self.approval_timeout_s = approval_timeout_s
        self.min_evidence = min_evidence
        self.use_plan_phase = use_plan_phase
        self.fast_path = fast_path
        mode_norm = (reflect_mode or "never").strip().lower()
        if mode_norm not in ("auto", "always", "never"):
            mode_norm = "never"
        if use_reflect_phase is None:
            self.use_reflect_phase = mode_norm != "never"
        else:
            self.use_reflect_phase = bool(use_reflect_phase)
            if self.use_reflect_phase and mode_norm == "never":
                mode_norm = "auto"
        self.reflect_mode = mode_norm
        self.reflect_every_n_turns = max(0, int(reflect_every_n_turns))
        self.max_verification_retries = max_verification_retries
        vmode = (verification_mode or "auto").strip().lower()
        self.verification_mode = vmode if vmode in ("auto", "hooks", "heuristic", "off") else "auto"
        self.max_hook_stop_retries = max(0, int(max_hook_stop_retries))
        self.hooks = hooks
        self.stream = stream
        self.context_window = max(0, int(context_window or 0))
        self.compact_max_chars = compact_max_chars
        self.compact_keep_turns = compact_keep_turns
        self.compact_long_turn_chars = compact_long_turn_chars
        self.main_vision = main_vision
        self.image_keep_recent = image_keep_recent
        self.budget_extend_turns = budget_extend_turns
        self.budget_extend_tool_calls = budget_extend_tool_calls
        self.budget_max_extensions = budget_max_extensions
        self.budget_extend_enabled = budget_extend_enabled
        self.desktop_max_seconds = desktop_max_seconds
        self.desktop_max_turns = desktop_max_turns
        self.desktop_max_tool_calls = desktop_max_tool_calls
        self.budget_extend_seconds = budget_extend_seconds
        self.orchestrator = orchestrator
        self.rag_auto = rag_auto
        self.spill = spill
        self.checkpoint = checkpoint
        self.skills = skills

    @classmethod
    def from_budget_config(cls, b: Any, **overrides: Any) -> "AgentConfig":
        cfg = cls(
            orchestrator=getattr(b, "orchestrator", "loop"),
            fast_path=getattr(b, "fast_path", True),
            reflect_mode=getattr(b, "reflect_mode", "never"),
            reflect_every_n_turns=getattr(b, "reflect_every_n_turns", 4),
            verification_mode=getattr(b, "verification_mode", "auto"),
            context_window=getattr(b, "context_window", 0),
            compact_max_chars=getattr(b, "compact_max_chars", 60_000),
            compact_keep_turns=getattr(b, "compact_keep_turns", 3),
            main_vision=getattr(b, "main_vision", False),
            image_keep_recent=getattr(b, "image_keep_recent", 24),
            max_turns=b.max_turns,
            max_seconds=b.max_seconds,
            max_tool_calls=b.max_tool_calls,
            max_same_call_repeat=b.max_same_call_repeat,
            max_errors=b.max_errors,
            approval_timeout_s=b.approval_timeout_s,
            min_evidence=b.min_evidence,
            budget_extend_turns=getattr(b, "budget_extend_turns", 10),
            budget_extend_tool_calls=getattr(b, "budget_extend_tool_calls", 20),
            budget_max_extensions=getattr(b, "budget_max_extensions", -1),
            budget_extend_enabled=getattr(b, "budget_extend_enabled", True),
            desktop_max_seconds=getattr(b, "desktop_max_seconds", 0.0),
            desktop_max_turns=getattr(b, "desktop_max_turns", 0),
            desktop_max_tool_calls=getattr(b, "desktop_max_tool_calls", 0),
            budget_extend_seconds=getattr(b, "budget_extend_seconds", 180.0),
        )
        for k, v in overrides.items():
            if hasattr(cfg, k):
                setattr(cfg, k, v)
        return cfg


# --------------------------------------------------------------------------- #
# JSON 抽取
# --------------------------------------------------------------------------- #
def extract_json(text: str) -> dict[str, Any] | None:
    """
    从模型输出里抽出第一个 JSON 对象。

    ★ 为什么需要这么宽容的抽取？
      即便提示词说「只输出 JSON」，模型（尤其非 strict 模式）也常会：
        · 包一层 ```json 围栏
        · 前面加一句「好的，这是计划：」
        · 结尾加「希望有帮助」
      这些都是**正常现象**，不该导致阶段失败。所以按「容忍」处理。

    策略：先剥围栏 → 再找第一个 { 到最后一个 } → 尝试解析。
    """
    if not text:
        return None
    t = text.strip()

    # 剥 markdown 围栏
    if "```" in t:
        m = re.search(r"```(?:json)?\s*(.*?)```", t, re.DOTALL | re.IGNORECASE)
        if m:
            t = m.group(1).strip()

    # 直接尝试
    try:
        obj = json.loads(t)
        return obj if isinstance(obj, dict) else None
    except json.JSONDecodeError:
        pass

    # 截取第一个 { … 最后一个 }
    i, j = t.find("{"), t.rfind("}")
    if 0 <= i < j:
        try:
            obj = json.loads(t[i : j + 1])
            return obj if isinstance(obj, dict) else None
        except json.JSONDecodeError:
            return None
    return None


def extract_text_answer(text: str) -> str:
    """
    从模型输出里提取「最终答复」正文。

    若模型把答复包在 JSON 里（{"answer": "..."}），取出来；
    否则原样返回。这让 FINAL 阶段对模型的输出格式差异免疫。
    """
    if not text:
        return ""
    obj = extract_json(text)
    if obj and isinstance(obj.get("answer"), str):
        return obj["answer"]
    if obj and isinstance(obj.get("text"), str):
        return obj["text"]
    return text.strip()


def _as_reflect_payload(text: str) -> dict[str, Any] | None:
    """
    识别「模型把 REFLECT 的 JSON 当成最终答复交上来」的情况。

    ★ 真实 E2E 抓到的（讯飞 spark-x2.6）：修���任务里模型跑完测试、列完目录，
      交上来的是 {"progress": ..., "next_action": ..., "done": false} ——
      这是"我还要继续干"，不是给用户的答复。
      旧实现直接把它当正文收尾，于是 done:false 被记成 done，答复还是一段 JSON。

    ★ 为什么要单独识别：REFLECT 阶段有自己的提示词和 JSON 结构，
      但模型完全可能在 ACT 阶段就用同样的形状说话。程序得认得出来。
    """
    obj = extract_json(text or "")
    if not isinstance(obj, dict):
        return None
    if "progress" in obj and "next_action" in obj:
        return obj
    return None


def _flat_text(value: Any) -> str:
    """把任意值压成单行小写文本（用于比对"是不是同一段话"）。"""
    return " ".join(str(value or "").split()).lower()


def reflect_answer_fingerprint(obj: dict[str, Any]) -> str:
    """
    反思答复的内容指纹：progress + next_action + done。

    ★ 只用来回答"这次是不是又把同一段话交上来了"，
      不参与"要不要终止"的判断（终止看的是进展增量，见下）。
    """
    raw = "|".join(
        (_flat_text(obj.get("progress")), _flat_text(obj.get("next_action")),
         "1" if obj.get("done") else "0")
    )
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def progress_key(state: TaskState) -> str:
    """
    任务"真实进展"的指纹：工具调用 / 证据 / 命令 / 计划步进。

    ★ 为什么用这四个而不是 state.turn：
      轮次每轮必然 +1，用它做判据等于"永远有进展"，检测不到空转。
      这四个量只在**真的做了事**时才变（读文件、跑命令、计划推进）。
    """
    return ":".join((
        str(len(state.tool_events)),
        str(len(state.evidence_summary)),
        str(len(state.command_history)),
        str(state.current_step_index),
    ))


# --------------------------------------------------------------------------- #
# Agent Core
# --------------------------------------------------------------------------- #
class AgentCore:
    """
    五阶段 Agent 循环。

    使用：
        core = AgentCore(adapter, registry, config, bus)
        state = await core.run("分析当前项目", workspace="D:/proj")

    ★ 线程/协程模型：全部单协程异步。审批挂起时本协程真的停住，
      但事件循环继续转 —— 于是 CLI 能读输入、HTTP 能收请求。
    """

    def __init__(
        self,
        adapter: ModelAdapter,
        registry: ToolRegistry,
        *,
        config: AgentConfig | None = None,
        history_sink: "HistorySink | None" = None,
        bus: EventBus | None = None,
        extra_rules: str = "",
        knowledge: "KnowledgeBase | None" = None,
        spawner: Any = None,
        # Spill：溢出存储后端（不传 = 不启用 spill，退化为旧行为）
        spill_store: Any = None,
        spill_enabled: bool = True,
        spill_max_inline_chars: int = 12_000,
        # 工具结果修剪器（compaction 时修剪历史 tool 消息）
        prune_threshold_chars: int = 8_192,
        prune_head_chars: int = 4_096,
        prune_tail_chars: int = 1_024,
        # Checkpoint：跨进程恢复（对齐 DSH dsh-session-checkpoint-policy）
        checkpoint_store: Any = None,
        checkpoint_enabled: bool = True,
        checkpoint_policy: Any = None,
        # 治理层：能力分级门禁（ApprovalManager 挂起-恢复）与领域验证器闭环
        approvals: Any = None,
        capability_guard_instance: Any = None,
        domain_verifier_runner: Any = None,
    ) -> None:
        self.adapter = adapter
        self.registry = registry
        self.config = config or AgentConfig()
        self.bus = bus or EventBus()
        self.policy = Policy(registry)
        # 对比表 #12：keep_images 控制"上下文里最多留几张图"，更早的卸载成占位符；
        # P1 §3.2：显式关闭逐轮滑动截断，KV 前缀稳定性由写入期 Spill + _prepare_messages 检查点修剪/压缩保障。
        self.context = ContextBuilder(
            keep_images=getattr(self.config, "image_keep_recent", 24),
            sliding_compress=False,
        )
        self.extra_rules = extra_rules
        # M1：历史落盘的抽象出口（runtime 传 StoreHistorySink；单测不传 → 不持久化）
        self.history_sink = history_sink
        # M3：项目知识库（不传 = 没有 RAG；两条引擎共用同一份实现）
        self.knowledge = knowledge
        # M5：子任务派生器（不传 = 不能派生子任务；由 TaskRuntime 注入）
        self.spawner = spawner
        # ask_user：用户输入挂起-恢复管理器（per-task，每个任务一个）
        from .user_input import UserInputManager
        self._user_input = UserInputManager(timeout_s=self.config.approval_timeout_s)
        # Skill：按工作区扫描的技能库（run() 里构建；这里先占位，
        #   否则"没走到 run 就被调用"的路径会 AttributeError）
        self._skills: Any = None
        self._preloaded_skills: list[Any] = []
        # Spill：溢出存储 + 工具结果修剪（对齐 DeepSeek Harness dsh-spill-policy）
        from .spill import SpillPolicyConfig, apply_spill
        from .tool_result_pruner import PrunerConfig, prune_messages
        self._spill_store = spill_store
        self._spill_policy_config = SpillPolicyConfig(
            enabled=spill_enabled,
            max_inline_chars=spill_max_inline_chars,
        )
        self._spill_apply = apply_spill
        self._pruner_config = PrunerConfig(
            threshold_chars=prune_threshold_chars,
            head_chars=prune_head_chars,
            tail_chars=prune_tail_chars,
        )
        self._prune_messages = prune_messages
        self._spill_count = 0  # 统计本任务触发了几次 spill（测试用）

        # Checkpoint：跨进程恢复（对齐 DeepSeek Harness dsh-session-checkpoint-policy）
        from .checkpoint import CheckpointPolicyConfig, save_checkpoint as _ckpt_save
        self._checkpoint_store = checkpoint_store
        self._checkpoint_policy = checkpoint_policy or CheckpointPolicyConfig(
            enabled=checkpoint_enabled,
        )
        self._ckpt_save = _ckpt_save
        self._checkpoint_count = 0  # 统计本任务保存了几次 checkpoint（测试用）
        # 恢复来源的 checkpoint 序号（0 = 新任务）。用于"别重规划/别重置现场"这类判断。
        self._resumed_from = 0

        # 运行期状态（每次 run 重置）
        self._state: TaskState | None = None
        self._history: list[Message] = []
        self._prior_messages: list[Message] = []
        self._goal_after_prefix: int = 0
        self._system_prompt: str = ""
        self._last_prompt_tokens: int = 0
        self._total_cached_tokens: int = 0
        # 取消事件、运行中插话队列（Wave 2）、Hooks（Wave 3）与能力分级门禁/领域验证器
        self._cancel_event: asyncio.Event = asyncio.Event()
        self._steer_inbox: steering.SteerInbox = steering.SteerInbox()
        self._hooks: hooks.HookEngine = hooks.HookEngine([], enabled=False)
        self._approvals: Any = approvals
        self._custom_capability_guard: Any = capability_guard_instance
        self._custom_domain_verifiers: Any = domain_verifier_runner
        self._capability_guard: capability_guard.CapabilityGuard = capability_guard.CapabilityGuard([], enabled=False)
        self._domain_verifiers: domain_verifier.DomainVerifierRunner = domain_verifier.DomainVerifierRunner([], enabled=False)

    # ===================================================================== #
    # 公开属性
    # ===================================================================== #
    @property
    def state(self) -> TaskState | None:
        return self._state

    # ===================================================================== #
    # 取消
    # ===================================================================== #
    def cancel(self) -> None:
        """请求取消当前任务（下一轮循环开始时生效，并立刻唤醒挂起中的能力审批）。"""
        if self._cancel_event is not None:
            self._cancel_event.set()
        if self._approvals is not None:
            self._approvals.cancel_all("任务已取消")

    def steer(self, text: str) -> dict[str, Any]:
        """运行中插入用户纠偏指令（FIFO 入队，在下一个安全检查点注入历史）。"""
        state = self._state
        if state is None or state.status in (TaskStatus.DONE, TaskStatus.FAILED, TaskStatus.ABORTED):
            return {"accepted": False, "reason": "task_not_running", "note": "任务未在运行中，无法插话"}
        try:
            msg = self._steer_inbox.enqueue(text, turn=state.turn)
        except ValueError:
            return {"accepted": False, "reason": "empty_message", "note": "插话内容不能为空"}
        except OverflowError:
            return {"accepted": False, "reason": "queue_full", "note": "待处理插话过多，请稍候再试"}
        self.bus.user_steer(
            msg.steer_id, msg.text, status="queued",
            pending_count=self._steer_inbox.pending_count(), turn=state.turn,
        )
        return {
            "accepted": True,
            "steer_id": msg.steer_id,
            "text": msg.text,
            "pending": self._steer_inbox.pending_count(),
            "turn": state.turn,
        }

    def _drain_steers(self, state: TaskState) -> list[Any]:
        return steering.apply_pending_steers(self._steer_inbox, self._history, state, self.bus)

    # ===================================================================== #
    # 主循环
    # ===================================================================== #
    async def run(
        self,
        goal: str,
        *,
        workspace: str,
        model_label: str = "",
        allowed_paths: list[str] | None = None,
        forbidden_paths: list[str] | None = None,
        task_id: str = "",
        session_mode: str = "",
        resume: Any = None,
        seed_entries: list[dict[str, Any]] | None = None,
        prior_messages: list[Message] | None = None,
        initial_steers: list[str] | None = None,
    ) -> TaskState:
        """
        跑一个完整任务并返回最终 TaskState。
        编排引擎默认 `loop`（瘦单循环内核，零 LangGraph 开销）；`legacy` 为兼容别名，`graph` 为可选 LangGraph 适配。
        """
        # ---- 编排引擎选择（M1/M2）----------------------------------------
        # ★ 合法值校验在配置层（validate_orchestrator）；这里只分派。
        # ★ graph 引擎异常直接向上抛 → 由下方顶层 except 收尾为 failed，
        #   绝不静默切回 legacy 重跑（工具副作用可能已经发生）。
        orch = getattr(self.config, "orchestrator", "loop")
        if orch not in ("loop", "legacy", "graph"):
            raise ValueError(
                f"未知的编排器配置：{orch!r}（合法值：loop | legacy | graph）"
            )

        # ---- 初始化 -----------------------------------------------------
        root = normalize_root(workspace)
        # ★ M2.1：task_id 可以由调用方（TaskRuntime）指定。
        #   不指定时自生成 —— 但那样历史会挂在另一个 id 下，
        #   与 tasks 表 / 前端 / 事件里的 task_id 对不上（真实事故：7 条历史成了孤儿）。
        # ---- 初始化：新建 vs 从 checkpoint 恢复 ---------------------------
        resumed = resume is not None
        if resumed:
            # ★ 恢复路径（2026-11-11）：不在 run 里重建任何"任务输入"，
            #   直接接管快照里的现场 —— 重算 intent/scope 会把原始约束
            #   （例如"只许改 src/"）覆盖成调用方这次的默认值，等于偷偷放宽权限。
            state = resume.state
            if normalize_root(state.workspace) != root:
                raise ValueError(
                    f"恢复现场的工作区（{state.workspace}）与本次工作区（{root}）不一致"
                )
            state.engine = orch
            mode_source = "resume"
            log.info(
                "任务 %s 从 checkpoint #%s 恢复（第 %d 轮，历史 %d 条，停机 %.0fs）",
                state.task_id, resume.report.checkpoint_seq, state.turn,
                len(resume.messages), resume.downtime_s,
            )
        else:
            state = TaskState(
                goal=goal.strip(),
                workspace=root,
                model=model_label or getattr(self.adapter, "model", "") or self.adapter.name,
                **({"task_id": task_id} if task_id else {}),
            )
            state.engine = orch
            state.allowed_paths = list(allowed_paths) if allowed_paths else ["."]
            state.forbidden_paths = list(forbidden_paths) if forbidden_paths else []

            # ---- 步骤 6：权限模式 ---------------------------------------
            # ★ 非法值直接抛 ValueError（不静默降级）：模式决定沙箱强度，
            #   用户写 "readonly"（少个连字符）却拿到 workspace-write，
            #   是「以为自己在只读、实际能写」的危险错觉。宁可起任务时报错。
            mode_raw = str(session_mode or "").strip()
            state.session_mode = normalize_session_mode(mode_raw)
            mode_source = "api" if mode_raw else "default"

            # ---- 第三批：任务意图与用户约束 -----------------------------
            self._init_intent_scope(state, allowed_paths)

        # ---- ask_user：迟到的回答往哪送 -----------------------------------
        # ★ 超时（pending）之后用户仍可能作答，但那一刻 ask_user 的工具协程
        #   早就返回了 —— 没有 await 可以唤醒。唯一可行的通道是把答案当成
        #   一条用户消息塞进对话历史，让模型在**下一步**自然看到。
        #   `_active_state` 用来判断"任务是不是还活着"，防止往已结束的任务里投。
        self._active_state = state
        self._user_input.on_late_answer = self._on_late_answer

        # ---- 技能库扫描 & 用户 `/skill` 显式选择解析 --------------------
        # ★ 必须早于 min_evidence / fast_path 判定：用户显式选中 `/skill` 时，
        #   哪怕只带简短指令，也不走"纯聊天 fast-path"，保证工具链与证据门禁生效。
        from ..prompts.system import build_system_prompt
        from ..skills import SkillLibrary, parse_slash_skills, render_skill

        self._skills = SkillLibrary.from_config(
            getattr(self.config, "skills", None), workspace=root,
        )
        self._preloaded_skills, _ = parse_slash_skills(state.goal, self._skills)
        if self._skills.count:
            log.info("任务 %s 可用技能 %d 个：%s",
                     state.task_id, self._skills.count, "、".join(self._skills.names))
        if self._preloaded_skills:
            log.info("任务 %s 用户显式预载入技能 %d 个：%s",
                     state.task_id, len(self._preloaded_skills),
                     "、".join(s.name for s in self._preloaded_skills))
        for bad in self._skills.skipped:
            log.warning("跳过技能目录 %s：%s", bad.get("dir", "?"), bad.get("reason", "?"))

        # ---- 预算：上限始终跟随配置 -------------------------------------
        # ★ 恢复时**只有上限**被刷新，用量（turns_used / tool_calls_used / errors_used）
        #   保持快照里的值 —— 否则"断一次续一次"就能无限续命，预算形同虚设。
        b = state.budgets
        b.max_turns = self.config.max_turns
        b.max_seconds = self.config.max_seconds
        b.max_tool_calls = self.config.max_tool_calls
        b.max_same_call_repeat = self.config.max_same_call_repeat
        b.max_errors = self.config.max_errors
        b.approval_timeout_s = self.config.approval_timeout_s
        b.min_evidence = 0 if self._is_fast_path(state) else self.config.min_evidence
        state.budget_max_extensions = (
            self.config.budget_max_extensions if self.config.budget_extend_enabled else 0
        )
        if resumed:
            # ★ 墙钟预算的口径是"实际在跑的时间"：进程死掉的那段不该算进预算，
            #   否则断一次就把长任务的剩余时间吃掉一大截，恢复等于白恢复。
            state.started_at += max(0.0, resume.downtime_s)

        self._state = state
        self._history = []
        self._prior_messages = list(prior_messages or [])
        self._goal_after_prefix = 0
        # 清理复用实例跨任务时残留的已修剪 tool_call_id 集合
        self._pruner_config.shadowed_tool_call_ids.clear()
        self._resumed_from = int(resume.report.checkpoint_seq) if resumed else 0
        # 上下文压缩器：每轮调用模型前判断规模，超了就压。
        # ★ 摘要器复用同一个 adapter（不新建模型连接、不建第二套 Agent）。
        self.compactor = ContextCompactor(
            max_chars=self.config.compact_max_chars,
            keep_recent_turns=self.config.compact_keep_turns,
            long_turn_chars=self.config.compact_long_turn_chars,
            context_window=self.config.context_window,
            summarizer=self._summarize_history,
        )
        self._last_prompt_tokens = 0
        self._total_cached_tokens = 0
        # ---- 历史持久化（M1）：sink 在 __init__ 注入；这里只重置游标 ------
        self._history_persisted = 0
        self._history_seq = 0
        self._tool_turns_since_reflect = 0
        self._cancel_event.clear()
        self._steer_inbox.clear()
        cfg_hooks = getattr(self.config, "hooks", None)
        if isinstance(cfg_hooks, hooks.HookEngine):
            self._hooks = cfg_hooks
        elif isinstance(cfg_hooks, list):
            self._hooks = hooks.HookEngine(cfg_hooks, enabled=True)
        else:
            self._hooks = hooks.load_hook_engine(root)
        self._capability_guard = self._custom_capability_guard or capability_guard.load_capability_guard(root)
        self._domain_verifiers = self._custom_domain_verifiers or domain_verifier.load_domain_verifiers(root)
        self.bus.bind_task(state.task_id)

        # ---- 恢复：把中断前的对话与基线接管回来 ---------------------------
        if resumed:
            # ★ 用 restore_history 装配（它负责缺口检查与游标对齐），
            #   但不保留它的诊断 marker —— 换成一条明确的"继续"提示。
            self.restore_history(state, resume.entries)
            resumed_marker = Message.system(
                f"[恢复] 本任务在第 {state.turn} 轮中断，现从中断处继续"
                f"（checkpoint #{resume.report.checkpoint_seq}）。"
                "上下文中的工具结果都是**已经执行过**的，不要重复执行同样的调用；"
                "按计划推进剩余步骤即可。"
            )
            # 去掉诊断 marker（index 0），保留真实历史
            self._history = [resumed_marker] + self._history[1:]
            self._history_persisted = len(self._history)  # 这些消息已在库里，不重写
            state.baseline_files = dict(resume.baseline_files or {})
        elif seed_entries:
            # P0-2：分支任务已提前写入前缀（含原 goal / 放弃路径摘要），启动时装载并对齐游标避免首轮覆盖
            seed_msgs = entries_to_messages(seed_entries)
            if seed_msgs and not find_tool_call_gaps(seed_msgs):
                self._history = list(seed_msgs)
                self._history_persisted = len(self._history)
                self._history_seq = max((int(e.get("seq") or 0) for e in seed_entries), default=0)
                if has_rewritten_branch_goal(seed_entries):
                    self._goal_after_prefix = len(self._history)

        # ---- 系统提示（工具完整 Schema 已由 API tools[] 提供，不再在系统提示词重复贴 tool_lines）----
        self._system_prompt = build_system_prompt(
            workspace=root,
            extra_rules=self.extra_rules,
            rag=self.knowledge is not None,
            session_mode=state.session_mode,
            skill_catalog=self._skills.catalog_text(),
            preloaded_skills=[render_skill(s) for s in self._preloaded_skills],
            mcp_instructions=None if self._is_fast_path(state) else self.registry.mcp_instructions(),
            project_memory=project_memory.load_project_memory_block(
                root, allowed_paths=state.allowed_paths
            ),
        )

        # ---- 主模型视觉协议（对比表 #12）--------------------------------
        # ★ 只在开关打开时说这段话：否则模型会以为自己能看图，
        #   实际上下文里只有占位符，照样猜。
        if getattr(self.config, "main_vision", False):
            self._system_prompt += (
                "\n\n## 视觉输入（已启用 · 思考与多模态统一）\n"
                "当前主模型已具备直接视觉理解能力：\n"
                "1. 调用 `capture_screen` 截屏或 `view_image` 读取工作区图片后，图片会随消息直接送达，"
                "请**直接依据图上的实际内容**判断，不要经 `vision_look` 中转。\n"
                "2. 如在 desktop 模式下需定位 UIA 树里找不到的画布/非标准控件像素坐标，可调用 `desktop_locate`。\n"
                "3. 每张图片带时间戳/文件标签；较早的图片会被卸载成文本占位符"
                "（形如「［图片已卸载，原文件仍在：<路径>］」）——那不是图片内容，"
                "需要复看时请调用 `view_image`（按路径重读）或 `capture_screen` 重新截取。\n"
            )

        # ---- 开始 -------------------------------------------------------
        state.status = TaskStatus.RUNNING
        if not resumed and not self._is_fast_path(state):
            # ★ 任务开始时的文件快照：用户在此之前就有的未提交修改**不是** Agent 干的。
            #   没有这个基线，事后审计会把用户的改动算到 Agent 头上。
            #   ★ 恢复时**必须沿用**快照里的基线：重扫会把中断前 Agent 已经改过的
            #     文件当成"用户原有状态"，审计直接漏报。
            #   ★ P1 §3.1：轻量对话任务跳过初始全盘扫描；若中途真调用工具再懒补采。
            state.baseline_files = await asyncio.to_thread(scan_tree, root)
        self.bus.task_start(
            state.goal, root, state.model,
            **({"resumed": True, "resumed_from_turn": resume.report.resumed_from_turn,
                "checkpoint_seq": resume.report.checkpoint_seq} if resumed else {}),
        )
        for raw_s in (initial_steers or ()):
            self.steer(raw_s)

        # ---- 步骤 6：广播权限模式 ---------------------------------------
        # ★ 模式是**环境配置**，不是 Policy 关卡（docs/22 §4.2）。
        #   `enforced` 字段如实报告"这个模式在当前进程里是否真的生效"：
        #   read-only 只有在写/执行工具都没注册时才算真生效；
        #   注册表是全局一份、在 server 启动时构建，per-task 切换还没接（步骤 7）。
        #   与其假装安全，不如把"记录但未强制"说出来。
        write_tools = [
            n for n in sorted(self.registry.names)
            if (self.registry.get(n) is not None
                and getattr(self.registry.get(n), "risk", None) is not None
                and self.registry.get(n).risk.value != "read")
        ]
        enforced = state.session_mode != "read-only" or not write_tools
        self.bus.permission_mode({
            "mode": state.session_mode,
            "source": mode_source,
            "tools": len(self.registry.names),
            "enforced": enforced,
        })
        if state.session_mode == "read-only" and write_tools:
            log.warning(
                "任务 %s 请求 read-only，但注册表里仍有 %d 个写/执行工具（%s）"
                "—— 本步只记录模式，未强制；注册表切换随步骤 7 接入",
                state.task_id, len(write_tools), ", ".join(write_tools[:5]),
            )
        log.info("任务开始 %s：%s（工作区 %s，基线文件 %d 个）",
                 state.task_id, state.goal[:60], root, len(state.baseline_files))

        # ---- M3：项目知识预检索（索引 + 一次检索，失败不影响任务）----------
        await self._prefetch_knowledge(state)

        try:
            if self.config.orchestrator == "graph":
                # M2：LangGraph 编排引擎驱动同一组阶段方法与安全检查点
                from .graph_engine import GraphTaskEngine
                await GraphTaskEngine(self).run(state)
            else:
                await self._loop(state)
        except asyncio.CancelledError:
            state.finish(TaskStatus.ABORTED, self._fallback_answer(state, "cancelled"), "cancelled")
            self.bus.emit(
                Event.make(
                    EventType.TASK_END,
                    {"status": "aborted", "answer": state.final_answer, "reason": "cancelled"},
                )
            )
            try:
                await self._record_audit(state)
            except asyncio.CancelledError:
                pass
            raise
        except Exception as exc:  # noqa: BLE001 —— 顶层兜底，保证一定有 TASK_END
            log.exception("任务 %s 发生未处理异常", state.task_id)
            state.error = {"kind": "internal_error", "message": f"{type(exc).__name__}: {exc}"}
            state.finish(TaskStatus.FAILED, self._fallback_answer(state, "internal_error"), "internal_error")
            self.bus.error("internal_error", f"{type(exc).__name__}: {exc}", fatal=True)
            self.bus.task_end("failed", state.final_answer, "internal_error")

        # ---- 最终历史落盘（M1）：保证"任务结束 → 历史已到最新"------------
        try:
            await self._flush_history(state)
        except Exception as exc:  # noqa: BLE001 —— 落盘失败已在 _flush 里记录
            log.warning("任务 %s 最终历史落盘失败：%s", state.task_id, exc)
        await self._record_audit(state)
        return state

    # ===================================================================== #
    # 循环主体
    # ===================================================================== #
    # ===================================================================== #
    # ask_user：迟到的回答
    # ===================================================================== #
    def _on_late_answer(self, req: Any, answers: list[dict[str, Any]]) -> None:
        """
        ask_user 前台等待超时（pending）之后，用户仍然回答了。

        ★ 为什么不能"唤醒工具"：工具协程在超时那一刻已经返回，没有 await 可以恢复。
          唯一可行的通道 = 把这个答案当成一条用户消息放进对话历史，
          模型下一步自然读到。

        ★ 协程安全：本方法由 HTTP 协程调用，和 agent 循环在同一个事件循环里，
          只做内存 append、不 await —— 不会和循环交错出"半个状态"。
          落盘由循环下一次 `_persist_history()` 顺带完成（它按游标只写新增部分）。
        """
        state = getattr(self, "_active_state", None)
        if state is None or state.status in (
            TaskStatus.DONE, TaskStatus.FAILED, TaskStatus.ABORTED,
        ):
            log.info("ask_user 迟到的回答没有接收方（任务已结束：%s），已丢弃",
                     getattr(state, "status", "?"))
            return
        if req.task_id and state.task_id and req.task_id != state.task_id:
            log.warning("ask_user 迟到的回答 task_id 不匹配（%s ≠ %s），已丢弃",
                        req.task_id, state.task_id)
            return

        from .user_input import render_answers

        body = render_answers(req.questions, answers)
        self._history.append(Message.user(
            "用户在我上一次提问超时之后补充了回答（那个问题当时没等到，不代表被拒绝）：\n"
            f"{body}\n"
            "请据此继续手头的工作，不要把这条当成新的任务目标。"
        ))
        log.info("ask_user 迟到的回答已并入任务 %s（%d 条答案）", state.task_id, len(answers))

    def _init_intent_scope(self, state: TaskState, allowed_paths: list[str] | None) -> None:
        """
        新建任务的一次性初始化：意图分类 + 用户约束 + 范围冲突检测。

        ★ 为什么抽成方法：**恢复路径不能走这里** —— 重算 intent/scope 会把
          checkpoint 里的原始约束（例如"只许改 src/"）覆盖成调用方这次的默认值，
          等于偷偷放宽权限。抽出来，两边各自清楚。
        """
        # ★ 为什么在 run 开头就定：意图决定了后面每一步怎么验证
        #   （诊断任务不该被"测试失败"拦，修复任务不能只凭 exit_code=0 收尾）。
        #   分类只用**用户写的文字**，不看文件变化 —— 后者是结果不是原因。
        if getattr(self.config, "verification_mode", "auto") == "hooks":
            from .intent import is_lightweight_chat
            is_chat, chat_reason = is_lightweight_chat(
                state.goal, forbidden_paths=state.forbidden_paths, allowed_paths=allowed_paths,
            )
            if is_chat:
                state.intent = "chat"
                state.intent_confidence = "high"
                state.intent_reasons = [chat_reason]
            return
        verdict = classify_intent(state.goal, forbidden_paths=state.forbidden_paths)
        state.intent = verdict.intent
        state.intent_confidence = verdict.confidence
        state.intent_reasons = list(verdict.reasons)
        state.constraints = dict(verdict.constraints)
        if state.intent != "unknown":
            log.info("任务 %s 意图判定：%s（%s）%s", state.task_id, state.intent,
                     state.intent_confidence, verdict.reasons)

        # ★ 用户说了"别改测试"而调用方没传 forbidden_paths → 自动补上，
        #   复用现有 Policy 机制，不另建一套审批。
        #   测试编写任务例外：那时改测试正是用户要的交付物。
        if state.constraints.get("no_test_modification") and state.intent != "test_authoring":
            for p in ("tests/", "conftest.py", "pytest.ini", "tox.ini"):
                if not _scope_hits(p, state.forbidden_paths):
                    state.forbidden_paths.append(p)
            state.intent_reasons.append("用户要求不改测试 → 已自动加入禁止修改范围")
        # ★ 「不许修改 <具体路径>」→ 路径约束（第四批：不再误判成全局只读）
        for p in verdict.scoped_forbidden:
            if not _scope_hits(p, state.forbidden_paths):
                state.forbidden_paths.append(p)
                state.intent_reasons.append(f"用户禁止修改 {p} → 已加入禁止范围")
        # ★ 「其余只许改 <路径>」→ 允许范围（超出即越界，会被审计标记）
        #   ★ 取**交集**而不是并集：调用方给的 allowed 是外层硬边界，
        #   用户原话里的范围更具体 → 生效范围是两者中更严的那个。
        api_allowed = list(allowed_paths) if allowed_paths else []
        goal_allowed = verdict.scoped_allowed
        if goal_allowed:
            effective = [p for p in goal_allowed
                         if not api_allowed or within_allowed(p, api_allowed)]
            if effective:
                state.allowed_paths = effective
                state.intent_reasons.append(f"用户限定只许改 {', '.join(effective)} → 生效允许范围")
            else:
                state.intent_reasons.append(
                    "用户原话的范围与调用方给的允许范围无交集 → 按更严的调用方范围执行")

        # ---- 范围冲突检测（目标 vs 权限）--------------------------------
        # ★ 只检测、只披露，**不自动放开权限**。
        state.scope_conflicts = detect_scope_conflicts(
            state.goal,
            allowed_paths=state.allowed_paths,
            forbidden_paths=state.forbidden_paths,
        )
        if state.scope_conflicts:
            log.info("任务 %s 检测到范围冲突 %d 项：%s", state.task_id,
                     len(state.scope_conflicts),
                     [c.get("path") for c in state.scope_conflicts])


    def _is_fast_path(self, state: TaskState) -> bool:
        """是否为轻量/对话型 Fast-Path（跳过预检索、强制规划与强制证据门禁）。"""
        if getattr(self, "_preloaded_skills", None):
            return False
        return bool(getattr(self.config, "fast_path", True)) and state.intent == "chat"

    def _should_plan(self, state: TaskState) -> bool:
        """双引擎共用的规划判定（Graph node_budget 与 Legacy _loop 同源）。"""
        if not self.config.use_plan_phase:
            return False
        if self._is_fast_path(state):
            return False
        if self._resumed_from and state.plan:
            return False
        return not state.plan and not state.plan_note

    def _should_reflect(self, state: TaskState) -> tuple[bool, str]:
        """双引擎共用的反思判定：支持 auto（按需）/ always（每轮）/ never（关闭）。"""
        if self._steer_inbox.has_pending():
            return False, "user_steer_pending"
        if not self.config.use_reflect_phase:
            return False, "disabled"
        mode = getattr(self.config, "reflect_mode", "auto")
        if mode == "never":
            return False, "never"
        if mode == "always":
            return True, "always"
        if state.consecutive_errors >= 2:
            return True, "consecutive_errors"
        if state.budgets.max_turns > 0 and (state.budgets.max_turns - state.turn) <= 3:
            return True, "low_remaining_turns"
        interval = getattr(self.config, "reflect_every_n_turns", 4)
        if interval > 0 and self._tool_turns_since_reflect >= interval:
            return True, "interval"
        return False, "skipped"

    def _pre_turn_check(self, state: TaskState) -> tuple[str, str]:
        """
        每轮入口前置检查（Legacy _loop 与 GraphTaskEngine.node_budget 共用）：
          1. 外部取消（优先级最高，不可被续期覆盖）
          2. 预算超限（支持一次有界轮次/秒数续期）
          3. 连续错误熔断

        返回 `(action, note)`：
          - `("stop", reason)`     已写入 finish() 并发送终止事件，调用方应结束循环
          - `("extended", label)`  刚触发一次有界续期，本轮跳过规划直接继续执行
          - `("proceed", "")`      允许正常推进本轮
        """
        if self._cancel_event is not None and self._cancel_event.is_set():
            state.finish(
                TaskStatus.ABORTED,
                self._fallback_answer(state, "cancelled"),
                "cancelled",
            )
            self.bus.task_end("aborted", state.final_answer, "cancelled")
            return "stop", "cancelled"

        violation = state.budget_violation()
        if violation is not None:
            kind, limit, used = violation
            verdict = self._budget_verdict(state, kind)
            if self._apply_budget_extension(state, kind, verdict, proactive=False):
                return "extended", verdict["label"]
            state.budget_reason = verdict["label"] if kind == "turns" else f"budget_{kind}"
            self.bus.budget_exceeded(kind, limit, used, turn=state.turn)
            reason = f"budget_{kind}"
            state.finish(TaskStatus.ABORTED, self._fallback_answer(state, reason), reason)
            self.bus.task_end("aborted", state.final_answer, reason)
            return "stop", reason

        if state.consecutive_errors >= state.budgets.max_errors:
            reason = "too_many_errors"
            self.bus.budget_exceeded("errors", state.budgets.max_errors, state.consecutive_errors)
            state.finish(TaskStatus.ABORTED, self._fallback_answer(state, reason), reason)
            self.bus.task_end("aborted", state.final_answer, reason)
            return "stop", reason

        # ★ 临近阈值预续期（Proactive）：在模型看到"快超限"而提前退缩之前自动扩容。
        if self.config.budget_extend_enabled and state.can_extend_budget():
            near = budget_policy.approaching_budget(state)
            if near is not None:
                verdict = self._budget_verdict(state, near)
                if verdict["extend"]:
                    self._apply_budget_extension(state, near, verdict, proactive=True)

        return "proceed", ""

    async def _loop(self, state: TaskState) -> None:
        # ---- PLAN（第一轮之前）------------------------------------------
        if self._should_plan(state):
            await self._plan_phase(state)

        # ---- 主循环 -----------------------------------------------------
        while True:
            action, _note = self._pre_turn_check(state)
            if action == "stop":
                return

            # ---- 新一轮 -------------------------------------------------
            turn = state.next_turn()

            # Checkpoint：每轮开始前（对齐 DSH agent/pre-step）
            ref = self._ckpt_save(
                self._checkpoint_store, state,
                phase="at_turn_start",
                policy=self._checkpoint_policy,
            )
            if ref is not None:
                self._checkpoint_count += 1

            # ---- ACT：问模型要动作 --------------------------------------
            reply = await self._act_phase(state)

            if self._cancel_event.is_set():
                state.finish(TaskStatus.ABORTED, self._fallback_answer(state, "cancelled"), "cancelled")
                self.bus.task_end("aborted", state.final_answer, "cancelled")
                return

            if reply is None:
                # 模型层失败，已经在 _act_phase 里发过事件
                return

            # ---- 分支 A：模型要调工具 ----------------------------------
            if reply.tool_calls:
                # ★ 先标记当前步骤"开工"并记下证据基线，**再**执行工具 ——
                #   顺序反了的话，基线会把这一轮新产生的证据一起算进去，
                #   步骤就永远看不到"自己这一轮的成果"。
                state.start_current_step()
                await self._execute_tools(state, reply)

                # ---- 计划步骤结算（由证据决定，不由轮次决定）------------
                self._advance_plan_by_evidence(state)

                # ---- REFLECT（按需 / 每轮）--------------------------------
                should_ref, _ = self._should_reflect(state)
                if should_ref:
                    finished = await self._reflect_phase(state)
                    if finished:
                        # REFLECT 阶段已判定完成并收尾
                        return
                continue

            # ---- 分支 B：模型直接给文本 → 收尾 -------------------------
            # M2：逻辑提取到 _finalize_text_reply（legacy 与 graph 引擎共用），
            # 返回 "continue"（回灌继续）或 "stop"（已收尾）。
            route = await self._finalize_text_reply(state, reply)
            if route != "continue":
                return

    # ===================================================================== #
    # PLAN 阶段
    # ===================================================================== #
    async def _plan_phase(self, state: TaskState) -> None:
        """
        PLAN 阶段：只做规划，不碰环境。

        ★ 为什么单独设一个阶段，而不是让模型在第一轮自己决定要不要规划？
          因为**约束输出空间**比**期待模型自觉**可靠。
          明确告诉它「现在只规划，不许调工具」，它就不会在第一轮
          一边规划一边乱调工具 —— 那种混合输出很难解析，也很难展示。
        """
        from ..prompts.system import PLAN_PROMPT

        # ★ 恢复任务：checkpoint 里已有计划和步进位置 —— 重规划会把它们抹掉，
        #   模型会从第 1 步重新开始（等于假装之前的工作没发生）。
        if self._resumed_from and state.plan:
            log.info("任务 %s 恢复：沿用 checkpoint 里的 %d 步计划（步进 %d），不重规划",
                     state.task_id, len(state.plan), state.current_step_index)
            return

        state.next_turn()

        msgs = await self._prepare_messages(
            state,
            history=self._history,
            include_plan=False,
            include_reminder=False,
            phase_hint=phase_hint("plan"),
        )
        msgs.append(Message.system(PLAN_PROMPT))

        # Checkpoint：模型调用前（对齐 DSH llm/stream）
        ref = self._ckpt_save(
            self._checkpoint_store, state,
            phase="before_model_call",
            policy=self._checkpoint_policy,
        )
        if ref is not None:
            self._checkpoint_count += 1
        try:
            reply = await self._call_model(msgs, turn=state.turn, allow_tools=False)
        except ModelError as exc:
            self._fail_on_model_error(state, exc)
            return

        obj = extract_json(reply.content)
        if obj and isinstance(obj.get("steps"), list):
            steps: list[PlanStep] = []
            for i, raw in enumerate(obj["steps"][:8]):
                if isinstance(raw, dict):
                    title = str(raw.get("title") or raw.get("step") or f"步骤 {i + 1}")
                    detail = str(raw.get("detail") or raw.get("description") or "")
                    completion = str(raw.get("completion") or raw.get("done_when") or "")
                    check = str(raw.get("check") or "").strip().lower()
                else:
                    title, detail, completion, check = str(raw), "", "", ""
                # 只接受已知的检查类型，别的回落到默认值（不让模型发明 DSL）
                if check not in _STEP_CHECKS:
                    check = "observation"
                # ---- 第六批：修改/验证类步骤不能只凭"观测"打勾 ----------------
                # 第五批真实数据：模型的计划全是 check=observation，
                # 于是"修改 pipeline/ 源码"被一次 list_files 标成 done，
                # "重跑 pytest 验证"被一次 list_files 标成 done —— 计划面板
                # 显示 4/4 完成，实际一行代码都没改。
                # 修复类/实现类任务里，按步骤标题推断更严格的完成条件。
                if check == "observation" and state.intent in (
                    "repair", "implementation", "test_authoring",
                ):
                    title_and_detail = f"{title} {detail}".lower()
                    if any(k in title_and_detail for k in (
                            "修改", "改 ", "修好", "修复", "实现", "新增", "添加",
                            "写入", "重构", "更新", "fix", "implement", "add ")):
                        check = "change"
                    elif any(k in title_and_detail for k in (
                            "重跑", "重新运行", "运行测试", "跑测试", "跑一遍测试",
                            "验证通过", "验证修复", "verify", "pytest")):
                        check = "command_ok"
                steps.append(
                    PlanStep(
                        index=i,
                        title=title[:60],
                        detail=detail[:200],
                        completion=completion[:200],
                        check=check,
                    )
                )
            state.set_plan(steps, note=str(obj.get("note") or ""))
            self.bus.plan([s.to_dict() for s in steps], state.plan_note, turn=state.turn)
            # M4.2：有了步骤标题 → 再检索一次（有界，见 _plan_knowledge）
            await self._plan_knowledge(state, [s.title for s in steps])
        else:
            # 模型没按格式输出 → 降级：不设计划，继续跑（不因此失败）
            state.set_plan([], note="模型未给出结构化计划，直接开始执行")
            self.bus.plan([], state.plan_note, turn=state.turn)
            log.warning("PLAN 阶段未解析出 JSON，降级为无计划执行")

        # 把 PLAN 的往返也记进历史（让模型后续能看到自己的计划来源）
        self._history.append(Message.assistant(reply.content, reasoning=reply.reasoning))

    # ===================================================================== #
    # ACT 阶段
    # ===================================================================== #
    async def _act_phase(self, state: TaskState) -> Any:
        """ACT 阶段：问模型要下一步动作。返回 ModelReply，失败返回 None。"""
        self._drain_steers(state)
        # ★ M2.2：ACT 的阶段提示改为**每轮都给**。
        #   旧写法是 `if not state.tool_events` —— 第一次工具调用之后就再也不提示
        #   "现在处于 ACT 阶段"，而 PLAN/REFLECT/FINAL 三种提示是无条件给的。
        #   于是模型在 ACT 轮里既没有"该调工具"的信号，又刚看过自己上一轮的
        #   REFLECT JSON，容易顺着那个形状继续输出 → 真实运行里连续 11 次
        #   reflect_as_answer，把轮次烧在空转上。
        #   提示词原文没改，只是不再"只在第一轮出现"。
        msgs = await self._prepare_messages(
            state,
            history=self._history,
            phase_hint=phase_hint("act"),
        )
        # Checkpoint：模型调用前（对齐 DSH llm/stream）
        ref = self._ckpt_save(
            self._checkpoint_store, state,
            phase="before_model_call",
            policy=self._checkpoint_policy,
        )
        if ref is not None:
            self._checkpoint_count += 1
        try:
            return await self._call_model(msgs, turn=state.turn, allow_tools=True)
        except ModelError as exc:
            self._fail_on_model_error(state, exc)
            return None

    # ===================================================================== #
    # 工具执行（含审批）
    # ===================================================================== #
    async def _execute_tools(self, state: TaskState, reply: Any) -> None:
        """执行本轮工具调用：连续只读安全段由 tool_batch 并发执行，写/副作用工具严格串行。"""
        calls: list[ToolCall] = reply.tool_calls
        if self._is_fast_path(state) and not state.baseline_files:
            # Fast-Path 对话任务若中途意外调用了工具，执行前懒补采一次文件基线
            state.baseline_files = await asyncio.to_thread(scan_tree, state.workspace)
        tb = TurnBuilder()
        tb.add_assistant(reply.content, calls, reasoning=reply.reasoning)

        name_map = {tc.id: tc.name for tc in calls}

        # Checkpoint：工具执行前（对齐 DSH tools/execute）
        ref = self._ckpt_save(
            self._checkpoint_store, state,
            phase="before_tool_exec",
            policy=self._checkpoint_policy,
        )
        if ref is not None:
            self._checkpoint_count += 1

        spill_active = bool(self._spill_store is not None and self._spill_policy_config.enabled)
        raw_limit = 2_000_000 if spill_active else MAX_TOOL_RESULT_CHARS
        executed: list[tuple[ToolCall, ToolResult | None]] = []
        for is_parallel, group in tool_batch.partition_tool_calls(self.registry, calls):
            if is_parallel:
                executed.extend(await tool_batch.execute_parallel_batch(self, state, group))
            else:
                for tc in group:
                    executed.append((tc, await self._one_tool_call(state, tc)))

        for tc, result in executed:
            if result is not None:
                content = result.to_message_content(raw_limit)
                # ---- 读取复用（第五批）：同文件同 hash 读过了就别再塞一遍全文 ----
                if tc.name == "read_file" and result.ok and isinstance(result.data, dict):
                    rp = _scope_norm(str(result.data.get("path") or ""))
                    rh = str(result.data.get("hash") or "")
                    if rp and rh:
                        content = (self._read_cache_header(rp, rh, result.data.get("lines"))
                                   + "\n" + content)
                marker = self._read_cache_marker(state, tc, result)
                if marker:
                    content = marker
                    state.read_reuse_hits += 1
                # ---- Spill（P0-1 修复）：完整存盘 + head/tail 保留，存盘失败兜底截断 ----
                if not marker and spill_active and content and len(content) > self._spill_policy_config.max_inline_chars:
                    content, _ref = await self._spill_apply(
                        content,
                        tool_name=tc.name,
                        owner=state.task_id,
                        store=self._spill_store,
                        config=self._spill_policy_config,
                    )
                    if _ref is not None:
                        self._spill_count += 1
                    elif len(content) > self._spill_policy_config.max_inline_chars:
                        lim = self._spill_policy_config.max_inline_chars
                        content = content[:lim] + f"\n\n…（溢出存盘失败，已降级截断，原长 {len(content)} 字符）"
                # ★ 对比表 #12：只有确认主模型能看图时，才把图片放进上下文。
                #   否则图片会以"模型看不见的内容"占着请求体积，纯粹浪费。
                _imgs = []
                if getattr(self.config, "main_vision", False):
                    _imgs = [
                        ImageRef.from_dict(d)
                        for d in (getattr(result, "images", None) or [])
                        if isinstance(d, dict)
                    ]
                if getattr(result, "_hook_feedback", ""):
                    content = (content + "\n\n" + str(result._hook_feedback)).strip()
                if getattr(result, "_verifier_feedback", ""):
                    content = (content + "\n\n" + str(result._verifier_feedback)).strip()
                tb.add_tool(tc.id, tc.name, content, images=_imgs or None)

        # ★ 补齐缺失的 tool 消息 —— 保证 OpenAI 协议不变量
        tb.add_missing_tools(
            name_map,
            "该调用未被执行（被策略拒绝或未获批准）。请换一种方式，或询问用户。",
        )

        self._history.extend(tb.build())
        self._tool_turns_since_reflect += 1

    # ===================================================================== #
    # 文件读取复用（委托 read_cache）
    # ===================================================================== #
    def _build_read_index(self, state: TaskState) -> list[dict[str, Any]]:
        return read_cache.build_read_index(state, self._history)

    def _track_read_cache(self, state: TaskState, tc: ToolCall, res: ToolResult) -> None:
        read_cache.track_read_cache(state, tc, res)

    def _read_cache_marker(self, state: TaskState, tc: ToolCall, res: ToolResult) -> str | None:
        return read_cache.read_cache_marker(state, self._history, tc, res)

    @staticmethod
    def _read_cache_header(path: str, h: str, lines: Any) -> str:
        return read_cache.read_cache_header(path, h, lines)

    def _build_tool_ctx(self, state: TaskState) -> ToolContext:
        ctx = make_context(state, cancel_event=self._cancel_event)
        ctx.spawner = self.spawner
        ctx.registry = self.registry
        ctx.bus = self.bus
        ctx.user_input = self._user_input
        ctx.skills = getattr(self, "_skills", None)
        ctx.task_state = state
        return ctx

    def _commit_tool_result(
        self,
        state: TaskState,
        tc: ToolCall,
        res: ToolResult,
        duration_ms: int,
        *,
        tool_obj: Any = None,
    ) -> None:
        if tc.name == "search_docs":
            self._note_rag_tool_result(state, tc, res, duration_ms)
        ev = state.record_tool_call(
            tc.id, tc.name, tc.arguments,
            ok=res.ok,
            summary=res.summary,
            error_kind=(res.error or {}).get("kind", ""),
            duration_ms=duration_ms,
        )
        if isinstance(res.data, dict) and "exit_code" in res.data:
            state.note_command(
                self._describe_call(tc),
                res.data.get("exit_code"),
                bool(res.ok),
                turn=state.turn,
                stderr_tail=str(res.data.get("stderr") or ""),
            )
        if res.ok and tc.name != "update_todo":
            state.add_evidence(
                Evidence(
                    source=tc.name,
                    summary=res.summary[:160],
                    ref=str((res.data or {}).get("path", "")) if isinstance(res.data, dict) else "",
                    ok=True,
                )
            )
            if isinstance(res.data, dict) and "change" in res.data:
                from .state import ChangeRecord
                try:
                    cr = res.data["change"]
                    state.change_records.append(
                        ChangeRecord(
                            path=cr.get("path", ""),
                            action=cr.get("action", ""),
                            before_hash=cr.get("before_hash", ""),
                            after_hash=cr.get("after_hash", ""),
                            added=int(cr.get("added", 0) or 0),
                            approval_id=cr.get("approval_id", ""),
                            backup_path=cr.get("backup_path", ""),
                            turn=state.turn,
                        )
                    )
                except Exception:  # noqa: BLE001
                    log.exception("变更记录解析失败")
            has_change = isinstance(res.data, dict) and "change" in res.data
            is_mutation = tool_obj is not None and tool_obj.risk in (RiskLevel.WRITE, RiskLevel.DELETE)
            if has_change or is_mutation:
                state.clear_repeat_counts(keep_fingerprint=ev.fingerprint)

        self._track_read_cache(state, tc, res)
        self.bus.tool_result(
            tc.id, tc.name, res.ok, res.summary,
            data=self._trim_data(res.data),
            error=res.error,
            duration_ms=duration_ms,
            turn=state.turn,
        )
        self.bus.observe(tc.id, res.summary[:120], turn=state.turn)
        if res.ok and tc.name == "update_todo" and state.todos:
            todo_steps = [
                {
                    "title": t.content,
                    "detail": t.note or "",
                    "status": "doing" if t.status == "in_progress" else t.status,
                }
                for t in state.todos
            ]
            latest_note = state.progress_notes[-1] if state.progress_notes else ""
            self.bus.plan(todo_steps, latest_note, turn=state.turn)

    async def _one_tool_call(self, state: TaskState, tc: ToolCall) -> ToolResult | None:
        """处理单个工具调用：ACT 事件 → Policy → 执行 → OBSERVE 事件。"""
        self.bus.act(f"调用 {tc.name}", tool=tc.name, turn=state.turn)
        tool_obj = self.registry.get(tc.name)
        self.bus.tool_call(tc.id, tc.name, tc.arguments, turn=state.turn,
                           source=getattr(tool_obj, "source", None))
        ctx = self._build_tool_ctx(state)
        mid_violation = state.budget_violation()
        if mid_violation is not None:
            mid_kind = mid_violation[0]
            self._apply_budget_extension(
                state, mid_kind, self._budget_verdict(state, mid_kind), proactive=False
            )
        decision = self.policy.check(
            tc.name, tc.arguments, state, ctx, parse_error=tc.parse_error,
        )
        if not decision.allow:
            res = decision.result or ToolResult.failure(
                tc.name, ErrorKind.INTERNAL_ERROR, "策略拒绝但未给出原因"
            )
            state.record_tool_call(
                tc.id, tc.name, tc.arguments,
                ok=False, summary=res.summary,
                error_kind=(res.error or {}).get("kind", "policy_denied"),
            )
            self.bus.tool_result(
                tc.id, tc.name, False, res.summary,
                error=res.error, turn=state.turn,
            )
            log.info("策略拒绝 %s：%s", tc.name, decision.reason)
            if decision.reason == "命中禁止修改路径":
                state.block_current_step(f"被禁止修改的路径挡住：{res.summary[:160]}")
            return res

        hook_denied = await hooks.check_pre_tool_hooks(self._hooks, state, tc, self.bus)
        if hook_denied is not None:
            return hook_denied

        cap_denied = await capability_guard.enforce_capability_guard(
            self._capability_guard, self._approvals, state, tc, self.bus, tool_obj=tool_obj,
        )
        if cap_denied is not None:
            return cap_denied

        if tc.name == "search_docs":
            self.bus.rag_retrieve(
                {"query": str(tc.arguments.get("query") or ""), "mode": "tool",
                 "k": tc.arguments.get("k") or 0, "index": state.rag_index},
                turn=state.turn,
            )
        t0 = time.time()
        res = await execute(self.registry, tc.name, tc.arguments, ctx)
        duration_ms = int((time.time() - t0) * 1000)
        await hooks.apply_post_tool_hooks(self._hooks, state, tc, res)
        await domain_verifier.apply_post_tool_verifiers(self._domain_verifiers, state, tc, res, registry=self.registry)
        self._commit_tool_result(state, tc, res, duration_ms, tool_obj=tool_obj)
        return res

    # ===================================================================== #
    # REFLECT 阶段
    # ===================================================================== #
    async def _reflect_phase(self, state: TaskState) -> bool:
        """
        REFLECT 阶段：让模型自评进展。返回 True 表示任务已在此收敛。
        """
        from ..prompts.system import REFLECT_PROMPT

        self._tool_turns_since_reflect = 0

        msgs = await self._prepare_messages(
            state,
            history=self._history,
            include_reminder=True,
            phase_hint=phase_hint("reflect"),
        )
        msgs.append(Message.system(REFLECT_PROMPT))

        try:
            reply = await self._call_model(msgs, turn=state.turn, allow_tools=False)
        except ModelError as exc:
            self._fail_on_model_error(state, exc)
            return True   # 已收尾（失败态），主循环应停止

        obj = extract_json(reply.content)
        finished = False

        if obj:
            entry = {
                "turn": state.turn,
                "progress": str(obj.get("progress", ""))[:300],
                "next_action": str(obj.get("next_action", ""))[:200],
                "done": bool(obj.get("done", False)),
                "ts": time.time(),
            }
            state.reflections.append(entry)
            self.bus.reflect(entry["progress"], entry["next_action"], entry["done"], turn=state.turn)

            # ---- 完成验证闸门（必须先判，再决定要不要动计划）------------
            gate, gate_detail = ("ok", "")
            if entry["done"]:
                gate, gate_detail = await self._verification_gate(state)

            if gate == "reject":
                # 驳回：不推进计划、不 finish，把证据回灌给模型继续修
                self.bus.error("unverified_completion", gate_detail, fatal=False, turn=state.turn)
                self._history.append(Message.user(gate_detail))
            else:
                # ---- 计划结算 ---------------------------------------------
                # ★ 只在模型说"完成"时做一次全量兜底结算，且只结算**开过工**
                #   的步骤；PENDING 的步骤从没开工，不能因为要收尾就补勾。
                #   gate == "fail" 时干脆不结算 —— 没通过验证就结束，
                #   剩余步骤必须保持原样，那才是真实进度。
                if gate != "fail" and state.plan and entry["done"]:
                    leftover = state.reconcile_plan()
                    self.bus.plan([s.to_dict() for s in state.plan], state.plan_note, turn=state.turn)
                    if leftover:
                        log.info("收尾时仍有 %d 个步骤未满足完成条件", len(leftover))

                # 模型认为完成 且 证据充足 → 提前收敛（若期间收到用户插话则优先响应插话）
                if entry["done"] and state.has_enough_evidence() and not self._steer_inbox.has_pending():
                    if gate == "fail":
                        await self._final_phase(
                            state, reason="verification_failed",
                            status=TaskStatus.ABORTED, note=gate_detail,
                        )
                    else:
                        await self._final_phase(state, reason="agent_done")
                    finished = True
        else:
            log.debug("REFLECT 未解析出 JSON，跳过本轮自评")

        self._history.append(Message.assistant(reply.content, reasoning=reply.reasoning))
        return finished

    # ===================================================================== #
    # FINAL 阶段
    # ===================================================================== #
    async def _final_phase(
        self,
        state: TaskState,
        *,
        reason: str = "agent_done",
        status: TaskStatus = TaskStatus.DONE,
        note: str = "",
    ) -> None:
        """
        收尾作答：让模型基于已观测到的证据，真正回答用户的任务。

        ★ 为什么单独一个阶段（这是真实模型跑通后才暴露的问题）
        ────────────────────────────────────────────────────────
        最初的实现里，REFLECT 判定 done=true 就直接
        `finish(状态, self._fallback_answer(...))` 收尾 ——
        于是用户问「分析当前项目结构」，得到的是：

            任务已完成（第 4 轮，共观测 6 条事实）。
            计划共 4 步，已完成 4 步。
            已执行的动作：
              ✓ list_files：...
              ✓ read_file：读取 main.py...

        这是**记账，不是答案**。模型其实已经在思维链里得出了
        「main.py 引用了 services/ 与 db，但这些目录不存在」这种真结论，
        却因为收尾走了模板而被丢弃了。

        所以收尾必须是**一次独立的模型调用**，且明确要求「回答原始任务」，
        并且**不带 tools** —— 强制它收口，而不是又去调工具。

        失败降级：模型调用出错时回落到 `_fallback_answer`（有记账总比空白好）。
        """
        from ..prompts.system import FINAL_ANSWER_PROMPT

        msgs = await self._prepare_messages(
            state,
            history=self._history,
            include_reminder=True,
            phase_hint=phase_hint("final"),
        )
        msgs.append(Message.system(FINAL_ANSWER_PROMPT))

        # ---- 把计划进度与改动范围一起交给模型（第二批）------------------
        # ★ 为什么要在这时候给它看：
        #   收尾是模型最后一次总结机会。此时它必须知道
        #   ① 哪些步骤其实没完成 ② 文件实际被改了哪些
        #   否则它很容易凭着记忆写一份"看起来都做完了"的报告。
        leftover = state.incomplete_steps()
        if leftover:
            msgs.append(Message.system(
                "[系统] 计划中以下步骤尚未满足完成条件，请在答复里如实说明它们的状态：\n"
                + "\n".join(
                    f"  · 步骤 {s.index + 1}：{s.title}（{s.status.value}）"
                    + (f" —— 完成条件：{s.completion}" if s.completion else "")
                    for s in leftover
                )
            ))
        audit = await self._ensure_audit(state)
        block = self._audit_block(audit)
        if block:
            msgs.append(Message.system(
                "[系统] 本次任务的文件改动范围（机器扫描结果）：\n" + block
                + "\n请在答复里如实列出你改动过的文件；如果上面有你没打算改的，明确指出来。"
            ))
        # ---- 第三批：把意图与证据缺口一起交给模型 ----------------------
        #   收尾是它最后一次总结机会。此时它必须知道：
        #   ① 系统把这个任务理解成了什么类型
        #   ② 证据到哪一级、缺什么
        #   ③ 哪些改动可能影响了验证可信度（需要它解释，而不是掩盖）
        extra: list[str] = []
        if state.intent != "unknown":
            extra.append(f"系统将该任务理解为「{state.intent}」"
                         f"（依据：{'；'.join(state.intent_reasons[:2])}）")
        ev, risks = await self._verification_view(state)
        if ev:
            extra.append(f"当前证据等级 {ev.get('grade')}：{'；'.join(ev.get('reasons') or [])}")
            if ev.get("unverified"):
                extra.append(f"尚未验证：{'；'.join(ev['unverified'])}")
        risky = [r for r in risks if r.get("level") in ("medium", "high")]
        if risky:
            extra.append("以下改动可能影响验证可信度，**必须解释**："
                         + "；".join(f"{r['path']}（{'、'.join(r.get('reasons') or [])}）" for r in risky[:5]))
        if extra:
            msgs.append(Message.system(
                "[系统] 收尾前请如实说明：\n· " + "\n· ".join(extra)
                + "\n区分「我做完了」和「我验证过了」；无法验证的部分要写明原因，不要含糊。"
            ))

        try:
            reply = await self._call_model(msgs, turn=state.turn, allow_tools=False)
        except ModelError as exc:
            # ★ 模型层失败不能吞掉整个任务 —— 已经收集的证据仍然有价值，
            #   降级成记账式答复并如实说明原因。
            self.bus.error(
                "final_answer_failed",
                f"收尾作答时模型调用失败：{exc}",
                fatal=False,
                turn=state.turn,
            )
            self._fail_on_model_error(state, exc)
            return

        answer = extract_text_answer(reply.content).strip()
        if not answer:
            # 模型给了空回复 → 用记账兜底，但不假装它是完整结论
            answer = self._fallback_answer(state, reason, complete=True)

        # ---- 完成门禁（M3 收尾）----------------------------------------
        # ★ 为什么收尾阶段也要过闸门：
        #   空回复路径（no_more_actions）以前**完全绕过**闸门，于是
        #   "repair + 零改动 + 零命令" 会以 done 结束（2026-10-26 真实运行踩到）。
        #   这里已经没有再跑一轮模型的余地，所以 reject/fail 一律按
        #   未通过验证收尾：宁可显示"未通过验证"，也不谎报完成。
        if status is TaskStatus.DONE:
            gate, detail = await self._verification_gate(state)
            if gate != "ok":
                status = TaskStatus.ABORTED
                reason = "verification_failed"
                note = detail

        if status is not TaskStatus.DONE and note:
            # 未通过验证的收尾：把机器判据摆在模型自述前面，两者都保留
            answer = self._stamp_unverified(answer, note)

        # 没做完的步骤要写在答复里，不能只让计划面板自己显示
        answer = self._note_incomplete_steps(state, answer)
        # 意图 / 证据等级 / 验证风险：把"做完"和"验证过"分开说
        answer = await self._note_verification(state, answer, status)
        answer = self._note_rag_sources(state, answer)

        state.finish(status, answer, reason)
        self.bus.final_answer(answer, turn=state.turn)
        self.bus.task_end("done" if status is TaskStatus.DONE else status.value, answer, reason)

    # ===================================================================== #
    # 模型调用
    # ===================================================================== #
    # ===================================================================== #
    # 消息历史持久化（M1）
    # ===================================================================== #
    async def _flush_history(self, state: TaskState) -> None:
        """
        把内存历史里**尚未落盘**的消息追加到存储。

        ★ 语义：
          · append-only 过程记录（不是内存历史的实时镜像）：
            压缩发生时会追加 marker，而旧条目不会删除 —— 读回的是完整过程。
          · 失败**不静默**：计入 state.history_persist_errors 并发事件；
            不更新游标 → 下次 flush 自动重试（seq 不变，幂等覆盖）。
          · 落盘内容是"模型看到了什么"，供诊断与未来恢复机制使用。
        """
        sink = self.history_sink
        if sink is None:
            return
        pending = len(self._history) - self._history_persisted
        if pending <= 0:
            return
        new_msgs = self._history[self._history_persisted:]
        entries = messages_to_entries(new_msgs, start_seq=self._history_seq + 1)
        try:
            await sink.append(state.task_id, entries)
        except Exception as exc:  # noqa: BLE001 —— 不让落盘失败中断任务
            state.history_persist_errors += 1
            log.warning("任务 %s 历史落盘失败（%d 条未持久化）：%s",
                        state.task_id, pending, exc)
            self.bus.error(
                "history_persist_failed",
                f"历史落盘失败（第 {state.history_persist_errors} 次，{pending} 条暂存内存）",
                fatal=False, turn=state.turn,
            )
            return
        self._history_seq += len(entries)
        self._history_persisted = len(self._history)

    async def _persist_marker(self, state: TaskState, seq: int, note: str) -> None:
        """往持久化日志追加一条系统 marker（压缩等编排事件的留痕）。失败不静默但不致命。"""
        sink = self.history_sink
        if sink is None:
            return
        entry = [{"seq": seq, "role": "system", "content": f"[编排事件] {note}",
                  "reasoning": "", "tool_call_id": "", "tool_name": ""}]
        try:
            await sink.append(state.task_id, entry)
        except Exception as exc:  # noqa: BLE001
            state.history_persist_errors += 1
            log.warning("任务 %s 历史事件落盘失败：%s", state.task_id, exc)

    # --------------------------------------------------------------------- #
    # 恢复安全边界（M1-C）：只读恢复，绝不自动续跑
    # --------------------------------------------------------------------- #
    def restore_history(self, state: TaskState, entries: list[dict[str, Any]]) -> dict[str, Any]:
        """
        把持久化历史装载进内存，并给出**可续跑性**判定。

        ★ 判定口径（2026-11-11 更新，原本恒为 False）：
          只有两条硬性理由会判不安全 —— 历史为空、存在工具结果缺口。
          其余风险（工作区是否搬家、预算是否耗尽、快照是否过旧）由
          `checkpoint.restore.plan_resume()` 统一裁定（那里有 workspace/budget/age 信息）。
          两处**故意的分工**：本方法只看"消息层能不能接上"，plan_resume 看"现场能不能接上"。

        ★ 恢复不重放历史动作：messages 原样回灌给模型，已执行过的工具不会再跑。
          所以真正的风险只有一种 —— assistant 声明了 tool_calls、结果却没保存，
          这时重跑有副作用、跳过又不完整，只能拒绝。

        返回 RestoreReport：
          loaded            装载的消息条数
          tool_call_gaps    消息缺口清单（assistant 有 tool_calls 但 tool 结果不足）
          safe_to_resume    消息层是否可安全续跑
          reasons           为什么不能续跑
        """
        messages = entries_to_messages(entries)
        gaps = find_tool_call_gaps(messages)
        reasons: list[str] = []
        if not messages:
            reasons.append("历史为空：没有可装载的上下文")
        if gaps:
            reasons.append(f"存在 {len(gaps)} 处消息缺口（工具可能已执行但结果未保存）")
        safe = not reasons

        marker = Message.system(
            f"[恢复] 已从持久化历史装载 {len(messages)} 条消息"
            f"（消息层可续跑：{'是' if safe else '否'}）"
        )
        self._history = [marker] + messages
        self._history_persisted = len(self._history)
        self._history_seq = (max((int(e.get("seq") or 0) for e in entries), default=0))
        return {
            "loaded": len(messages),
            "tool_call_gaps": gaps,
            "safe_to_resume": safe,
            "reasons": reasons,
        }

    # ===================================================================== #
    # 项目知识检索（委托 rag_coordinator）
    # ===================================================================== #
    def _mark_rag_usage(self, state: TaskState) -> list[str]:
        return rag_coordinator.mark_rag_usage(state)

    def _note_rag_sources(self, state: TaskState, answer: str) -> str:
        return rag_coordinator.note_rag_sources(state, answer)

    async def _prefetch_knowledge(self, state: TaskState) -> None:
        await rag_coordinator.prefetch_knowledge(
            state,
            knowledge=self.knowledge,
            rag_auto=self.config.rag_auto,
            fast_path=self._is_fast_path(state),
            bus=self.bus,
        )

    async def _plan_knowledge(self, state: TaskState, titles: list[str]) -> None:
        await rag_coordinator.plan_knowledge(
            state,
            titles,
            knowledge=self.knowledge,
            rag_auto=self.config.rag_auto,
            fast_path=self._is_fast_path(state),
            bus=self.bus,
        )

    async def _retrieve_and_inject(
        self, state: TaskState, query: str, *, mode: str, k: int,
        query_source: str = "goal",
    ) -> None:
        await rag_coordinator.retrieve_and_inject(
            state,
            query,
            knowledge=self.knowledge,
            bus=self.bus,
            mode=mode,
            k=k,
            query_source=query_source,
        )

    def _note_rag_tool_result(
        self, state: TaskState, tc: ToolCall, res: ToolResult, duration_ms: int
    ) -> None:
        rag_coordinator.note_rag_tool_result(state, tc, res, duration_ms, bus=self.bus)

    # ===================================================================== #
    # 上下文压缩接线（第五批）
    # ===================================================================== #
    async def _prepare_messages(
        self,
        state: TaskState,
        *,
        history: list[Message] | None = None,
        include_plan: bool = True,
        include_reminder: bool = True,
        phase_hint: str = "",
    ) -> list[Message]:
        """
        构建模型消息；必要时**先压缩历史再构建**。

        ★ 为什么压缩要放在这里而不是别处：
          上下文是**每轮重建**的（ContextBuilder 的设计），所以压缩完立刻重建，
          模型下一次看到的就是压缩后的上下文 —— 不需要"重建+替换"两套逻辑。

        ★ 压缩失败/收益不足时一律保持原样继续跑：
          压缩是优化手段，不能让它变成任务失败的原因。
        """
        hist = self._history if history is None else history

        def _build(h: list[Message]) -> list[Message]:
            return self.context.build(
                state,
                system_prompt=self._system_prompt,
                history=h,
                include_plan=include_plan,
                include_reminder=include_reminder,
                phase_hint=phase_hint,
                prior_messages=self._prior_messages or None,
                goal_after_prefix=self._goal_after_prefix,
            )

        # ---- 历史落盘（M1）：每轮构建消息前，把新追加的消息刷进存储 ------
        # 放在这里而不是各 append 点：一次覆盖全部追加路径，顺序有保证。
        await self._flush_history(state)

        # ---- 已读文件清单（第六批）：让模型知道自己手里有什么 ------------
        state.read_index = self._build_read_index(state)

        msgs = _build(hist)
        # 记录上下文规模（实测字符数 + 估算 token），供报告与观测使用
        stats = measure(msgs)
        state.context_last = stats.as_dict()
        state.context_peak_chars = max(state.context_peak_chars, stats.chars)
        compactor = getattr(self, "compactor", None)
        if compactor is None or not self._history:
            return msgs

        need, reason, stats = compactor.should_compact(
            msgs, history=self._history, last_prompt_tokens=self._last_prompt_tokens
        )
        if not need:
            return msgs

        # ---- 工具结果修剪（对齐 DeepSeek Harness dsh-compaction-tool-result-pruner）----
        # compaction 之前先修剪历史里的 tool 消息中间部分：这些大块内容
        # （读大文件的结果）在后续轮次里已无用，模型只需知道"读过"。
        pre_prune_chars = measure_non_reasoning_chars(msgs)
        self._history, pruned = self._prune_messages(
            self._history, config=self._pruner_config
        )
        if pruned:
            msgs = _build(self._history)
            saved_chars = max(0, pre_prune_chars - measure_non_reasoning_chars(msgs))
            adj_tokens = (
                max(0, self._last_prompt_tokens - int(saved_chars / 2.5))
                if self._last_prompt_tokens > 0
                else 0
            )
            need, reason, stats = compactor.should_compact(
                msgs, history=self._history, last_prompt_tokens=adj_tokens
            )
            state.context_last = stats.as_dict()
            log.info(
                "任务 %s 修剪了 %d 条工具结果（中间部分替换为标记）",
                state.task_id, pruned,
            )
            if not need:
                self._last_prompt_tokens = adj_tokens
                return msgs

        outcome = await compactor.compact(
            state, self._history, reason=reason
        )
        state.compaction_log.append(outcome.as_dict())
        if not outcome.triggered:
            log.info("任务 %s 放弃压缩：%s", state.task_id, "；".join(outcome.notes))
            return msgs

        self._history = outcome.new_history
        self._goal_after_prefix = 0
        self._last_prompt_tokens = 0
        self._total_cached_tokens = 0
        # 压缩是历史日志里的一个事件：追加 marker，让持久化日志与内存演进对得上
        self._history_seq += 1
        await self._persist_marker(state, self._history_seq,
                                   f"上下文已压缩（保留最近 {outcome.kept_turns} 轮，"
                                   f"{outcome.summarized_turns} 轮转为摘要）")
        self._history_persisted = len(self._history)
        log.info(
            "任务 %s 上下文已压缩：%s（%d→%d 消息，%d→%d 字符，保留 %d 轮，降级=%s）",
            state.task_id, outcome.reason,
            outcome.before.messages, outcome.after.messages,
            outcome.before.chars, outcome.after.chars,
            outcome.kept_turns, outcome.degraded,
        )
        self.bus.context_compacted(outcome.as_dict(), turn=state.turn)
        if outcome.notes:
            log.info("任务 %s 压缩附注：%s", state.task_id, "；".join(outcome.notes))
        new_msgs = _build(self._history)
        state.context_last = measure(new_msgs).as_dict()
        return new_msgs

    async def _summarize_history(self, text: str) -> str | None:
        """
        用同一个 adapter 生成过程摘要（不含工具、限时）。

        ★ 失败/超时就返回 None —— 压缩器会降级为"只保留权威状态块"，
          绝不会因为摘要失败就丢掉原始用户约束或伪造成功。
        """
        from .compaction import COMPACT_PROMPT

        msgs = [Message.system(COMPACT_PROMPT), Message.user(text)]
        try:
            # ★ max_tokens 要给足：推理型模型会先花一大段 reasoning_content，
            #   预算太小会导致正文（真正的摘要）是空的 → 摘要降级。
            #   实测（讯飞 spark-x2.6）：600 会出现"正文空、只有推理"的情况。
            reply = await asyncio.wait_for(
                self.adapter.chat(msgs, temperature=0.2, max_tokens=2000),
                timeout=90,
            )
        except Exception as exc:  # noqa: BLE001 —— 摘要失败不能毁掉任务
            log.warning("上下文摘要调用失败：%s", exc)
            return None
        out = (getattr(reply, "content", "") or "").strip()
        return out or None

    # ===================================================================== #
    # 预算策略（第六批）：耗尽原因分类 + 有界多轴续期（委托给 budget_policy）
    # ===================================================================== #
    def _apply_budget_extension(
        self,
        state: TaskState,
        trigger_kind: str,
        verdict: dict[str, Any],
        *,
        proactive: bool,
    ) -> bool:
        return budget_policy.apply_budget_extension(
            state, trigger_kind, verdict, config=self.config, bus=self.bus, proactive=proactive,
        )

    def _budget_verdict(self, state: TaskState, kind: str) -> dict[str, Any]:
        cfg = getattr(self, "config", None)
        enabled = getattr(cfg, "budget_extend_enabled", True) if cfg is not None else True
        return budget_policy.budget_verdict(state, kind, extend_enabled=enabled)


    async def _finalize_text_reply(self, state: TaskState, reply: Any) -> str:
        """
        分支 B：模型直接给文本 → 收尾处理（M2 提取，legacy 与 graph 共用）。

        返回路由："continue"（回灌后继续执行）| "stop"（任务已收尾）。
        ★ 提取时不改任何行为：这里的代码就是 legacy _loop 分支 B 的原样搬迁，
          两种编排器走同一份逻辑 → 安全行为不可能分叉。
        """
        turn = state.turn
        # ★ 先看这是不是"REFLECT 形状"的输出（progress/next_action/done）：
        #   是的话它不是答复，不能收尾 —— done:false 记成 done 是虚假完成。
        reflect_obj = _as_reflect_payload(reply.content)
        if reflect_obj is not None:
            return self._handle_reflect_answer(state, reply, reflect_obj)

        answer = extract_text_answer(reply.content)

        if not answer.strip():
            # 既没工具调用也没正文 → 空回复，收尾
            if state.evidence_summary:
                # ★ 不是直接落模板 —— 已经收集到证据，就该让模型真正作答。
                #   走 _final_phase 时它自己会 finish + 发 final_answer/task_end。
                self.bus.error(
                    "empty_reply",
                    "模型未给出正文，转为收尾作答",
                    fatal=False,
                    turn=turn,
                )
                await self._final_phase(state, reason="no_more_actions")
            else:
                state.finish(
                    TaskStatus.ABORTED,
                    "模型没有给出任何内容，也没有调用工具。请换个说法重试，或检查模型配置。",
                    "empty_reply",
                )
                self.bus.final_answer(state.final_answer, turn=turn)
                self.bus.task_end("aborted", state.final_answer, state.end_reason)
            return "stop"

        # ---- 证据闸门（C3）------------------------------------------
        if not state.has_enough_evidence() and state.budgets.min_evidence > 0:
            # 模型急着答，但还没观测过环境 → 不采纳，提示它先看
            self.bus.error(
                "insufficient_evidence",
                f"模型在没有任何观测的情况下试图作答，已驳回（需至少 {state.budgets.min_evidence} 条证据）",
                fatal=False,
                turn=turn,
            )
            self._history.append(Message.assistant(reply.content, reasoning=reply.reasoning))
            self._history.append(
                Message.user(
                    "[系统] 你还没有实际查看过任何内容，不能直接下结论。"
                    "请先调用工具观测工作区，再给出结论。"
                )
            )
            return "continue"

        # ---- FINAL：Stop Hooks 优先，再按 verification_mode 决定是否走启发式闸门 ----
        vmode = getattr(self.config, "verification_mode", "auto")
        hook_enforced_ok = False
        if vmode not in ("heuristic", "off"):
            max_r = getattr(self.config, "max_hook_stop_retries", 2)
            for rej_kind, fail_reason, fn in (
                ("hook_stop_rejected", "hook_stop_failed", lambda: hooks.run_stop_hooks_gate(self._hooks, state, max_retries=max_r)),
                ("domain_verifier_rejected", "domain_verifier_failed", lambda: domain_verifier.run_stop_verifiers_gate(self._domain_verifiers, state, max_retries=max_r, registry=self.registry)),
            ):
                gv, gd, gouts = await fn()
                if gv == "reject":
                    self.bus.error(rej_kind, gd, fatal=False, turn=turn)
                    self._history.append(Message.assistant(reply.content, reasoning=reply.reasoning))
                    self._history.append(Message.user(gd))
                    return "continue"
                if gv == "fail":
                    answer = self._stamp_unverified(answer, gd)
                    state.finish(TaskStatus.ABORTED, answer, fail_reason)
                    self.bus.final_answer(answer, turn=turn)
                    self.bus.task_end("aborted", answer, fail_reason)
                    return "stop"
                if any(o.mode == "enforce" and o.ok and not getattr(o, "skipped", False) for o in gouts):
                    hook_enforced_ok = True

        if vmode not in ("hooks", "off") and not (vmode == "auto" and hook_enforced_ok):
            gate, detail = await self._verification_gate(state)
            if gate == "reject":
                self.bus.error("unverified_completion", detail, fatal=False, turn=turn)
                self._history.append(Message.assistant(reply.content, reasoning=reply.reasoning))
                self._history.append(Message.user(detail))
                return "continue"
            if gate == "fail":
                answer = self._stamp_unverified(answer, detail)
                state.finish(TaskStatus.ABORTED, answer, "verification_failed")
                self.bus.final_answer(answer, turn=turn)
                self.bus.task_end("aborted", answer, "verification_failed")
                return "stop"

        if self._steer_inbox.has_pending():
            self._history.append(Message.assistant(reply.content, reasoning=reply.reasoning))
            self._drain_steers(state)
            return "continue"

        answer = self._note_incomplete_steps(state, answer)
        if vmode not in ("hooks", "off"):
            answer = await self._note_verification(state, answer, TaskStatus.DONE)
        answer = self._note_rag_sources(state, answer)
        # M1：最终答复也进入历史（任务结束 → 持久化历史完整）
        self._history.append(Message.assistant(answer))
        state.finish(TaskStatus.DONE, answer, "agent_done")
        self.bus.final_answer(answer, turn=turn)
        self.bus.task_end("done", answer, "agent_done")
        return "stop"

    # ===================================================================== #
    # 反思答复（M2.2）：识别 + 零进展处理
    # ===================================================================== #
    def _handle_reflect_answer(
        self, state: TaskState, reply: Any, obj: dict[str, Any]
    ) -> str:
        """
        模型把 REFLECT 的 JSON 当答复交上来时的处理。

        返回路由："continue"（继续跑）| "stop"（已按 no_progress 终止）。

        ★ 为什么需要这段（真实运行证据）
        --------------------------------
        旧实现只做一件事：把模型自己的 next_action 复读回去（"继续执行：…"）。
        模型若反复用同一种形状说同一句话，系统就会一直"继续执行"——20 轮预算里
        11 轮烧在这里，而**没有任何一层会判断"它其实没进展"**。

        ★ 判据是"有没有进展"，不是"反思了几次"
        --------------------------------
        每次进来先算 progress_key（工具数 / 证据数 / 命令数 / 计划步进）：
          · 与上次不同 → 中间真的做了事 → streak 归 1，正常回灌；
          · 与上次相同 → 这段反思没伴随任何真实动作 → streak+1。
        只有"零进展"连续出现才升级：第 2 次发一次受控恢复，第 3 次按 no_progress 终止。
        """
        turn = state.turn
        fp = reflect_answer_fingerprint(obj)
        key = progress_key(state)
        same_content = bool(state.reflect_last_fingerprint) and fp == state.reflect_last_fingerprint
        if key == state.reflect_progress_key:
            state.reflect_streak += 1
        else:
            state.reflect_streak = 1
        state.reflect_progress_key = key
        state.reflect_last_fingerprint = fp

        nxt = str(obj.get("next_action") or obj.get("progress") or "").strip()
        self._history.append(Message.assistant(reply.content, reasoning=reply.reasoning))
        self.bus.error(
            "reflect_as_answer",
            "模型交上来的是进展汇报（REFLECT 格式），不是最终答复",
            fatal=False,
            turn=turn,
        )

        # ---- ① 零进展重复：先给一次受控恢复 --------------------------------
        if (state.reflect_streak >= _REFLECT_STREAK_RECOVER
                and state.reflect_recoveries < _REFLECT_MAX_RECOVERIES):
            state.reflect_recoveries += 1
            self.bus.error(
                "no_progress_recovered",
                f"连续 {state.reflect_streak} 次进展汇报没有任何工具/证据/计划变化，"
                "已发出一次受控恢复提示",
                fatal=False,
                turn=turn,
            )
            self._history.append(Message.user(_REFLECT_RECOVERY_PROMPT))
            return "continue"

        # ---- ② 恢复无效：按无进展终止（如实说明，不伪装成完成）-----------
        if state.reflect_streak > _REFLECT_STREAK_RECOVER:
            answer = self._no_progress_answer(state, same_content=same_content, next_action=nxt)
            self.bus.error(
                "no_progress",
                f"连续 {state.reflect_streak} 次零进展的进展汇报，任务按 no_progress 终止",
                fatal=True,
                turn=turn,
            )
            state.finish(TaskStatus.ABORTED, answer, "no_progress")
            self.bus.final_answer(answer, turn=turn)
            self.bus.task_end("aborted", answer, "no_progress")
            return "stop"

        # ---- ③ 首次出现：正常回灌，但提示"下一步要动手，不是再汇报" --------
        if obj.get("done"):
            self._history.append(Message.user(
                "[系统] 你给的是进展汇报，不是给用户的最终答复。"
                "请直接输出最终答复正文（说明做了什么、结果如何、还有什么没做完）。"
                "不要再用 progress/next_action/done 这类 JSON。"
            ))
        else:
            self._history.append(Message.user(
                f"[系统] 继续执行：{nxt}。请**直接调用工具**执行这一步，"
                "不要再用 progress/next_action 这类 JSON 汇报进展。"
                if nxt else
                "[系统] 你还没有完成本次任务，请调用工具推进"
                "（不要再输出进展汇报 JSON）。"
            ))
        return "continue"

    def _no_progress_answer(
        self, state: TaskState, *, same_content: bool, next_action: str
    ) -> str:
        """无进展终止时的答复：先说清判据，再附上中断时的实际进展。"""
        head = [
            f"任务因「无进展循环」终止（第 {state.turn} 轮）。",
            f"模型连续 {state.reflect_streak} 次把进展汇报（REFLECT 格式）当答复提交，"
            f"{'内容完全相同' if same_content else '内容有变化'}；"
            "但期间没有任何工具执行、没有新证据、计划也没有推进。",
            f"已发出 {state.reflect_recoveries} 次受控恢复提示，模型仍未改变行为。",
        ]
        if next_action:
            head.append(
                f"它最后一次声称的下一步是：「{next_action[:200]}」—— 该动作从未被执行。"
            )
        return "\n".join(head) + "\n\n" + self._fallback_answer(state, "no_progress")

    async def _call_model(self, msgs: list[Message], *, turn: int, allow_tools: bool):
        """
        调用模型，把流式增量转成 THINKING 事件。

        ★ 这是「可观测性」的关键落点。
          没有它，用户只能看到 Agent 停下来又继续，不知道在等什么。
          有了它，模型的思维链会实时出现在日志区 —— 这是本项目最核心的体验。
        """
        supports_tc_none = bool(getattr(self.adapter, "supports_tool_choice_none", False))
        if allow_tools:
            tools = self.registry.to_specs()
            tc_kw: dict[str, Any] = {}
        elif supports_tc_none and self.registry.names:
            # 保留 tools 数组 + tool_choice="none"，避免 REFLECT/FINAL 击穿上游 KV Prompt Cache
            tools = self.registry.to_specs()
            tc_kw = {"tool_choice": "none"}
        else:
            tools = None
            tc_kw = {}

        if not self.config.stream:
            reply = await self.adapter.chat(msgs, tools, **tc_kw)
            # 非流式没有"首 token"概念（一次性拿到完整回复）：
            # 用总耗时近似，语义上等于"用户等了这么久才看到东西"。
            self._record_llm_usage(reply, turn, first_token_ms=int(reply.duration_ms))
            return reply

        think_buf: list[str] = []
        last_emit = 0.0
        t_call = time.time()
        first_token_ms: int | None = None

        async def on_delta(delta: Any) -> None:
            nonlocal last_emit, first_token_ms
            # ★ 首个增量到达的时刻 = 首 token 延迟（TTFT）。
            #   reasoning 也算：推理模型的第一个字就是思考内容，
            #   用户确实是这时候开始在界面上看到东西的。
            if first_token_ms is None:
                first_token_ms = int((time.time() - t_call) * 1000)
            if delta.kind == "reasoning":
                think_buf.append(delta.text)
                now = time.time()
                # 节流：每 0.15s 或累积 80 字符推一次，避免事件洪泛
                if now - last_emit > 0.15 or sum(len(x) for x in think_buf) > 80:
                    last_emit = now
                    self.bus.thinking("".join(think_buf), phase="act", turn=turn, done=False)
                    think_buf.clear()
            elif delta.kind == "content" and delta.text:
                pass  # 正文由最终 reply 统一处理，避免碎片化

        reply = await self.adapter.chat_stream_collect(
            msgs, tools, on_delta=on_delta, **tc_kw
        )

        if think_buf:
            self.bus.thinking("".join(think_buf), phase="act", turn=turn, done=False)
        if reply.reasoning:
            self.bus.thinking("", phase="act", turn=turn, done=True)
        # ★ 记录**实际服务本次调用的模型**：模型轮换后（额度不足自动换下一个），
        #   配置里的主模型名已经不是真相，任务快照必须显示真正用的那个。
        if getattr(reply, "model", ""):
            self._state.model = reply.model
        self._record_llm_usage(reply, turn, first_token_ms=first_token_ms)
        return reply

    def _record_llm_usage(self, reply: Any, turn: int, *, first_token_ms: int | None = None) -> None:
        """
        累计一次模型调用的 token，并发 `llm.usage` 事件（对比表 #4）。

        ★ 为什么放在 Core 而不是 adapter 里发事件：
          adapter 只负责"拿到回复"，它不该知道事件总线（模型层不能反向依赖 agent 层）。
          这里同时拿得到 reply 和 state，是唯一合适的位置。
        ★ 为什么 token 全为 0 时不发事件：
          有些 OpenAI 兼容端点不返回 usage。发一条全 0 的记录会让人误以为
          "这次真的没花 token"，比不发更误导 —— 宁可不显示，也不显示假数字。
        """
        prompt = int(getattr(reply, "prompt_tokens", 0) or 0)
        completion = int(getattr(reply, "completion_tokens", 0) or 0)
        reasoning = int(getattr(reply, "reasoning_tokens", 0) or 0)
        cached = int(getattr(reply, "cached_tokens", 0) or 0)
        if prompt <= 0 and completion <= 0:
            return
        state = self._state
        if state is None:
            return

        state.llm_calls += 1
        state.prompt_tokens += prompt
        if prompt > 0:
            self._last_prompt_tokens = prompt
        state.completion_tokens += completion
        state.reasoning_tokens += reasoning
        self._total_cached_tokens += cached

        self.bus.llm_usage(
            prompt, completion, reasoning,
            model=str(getattr(reply, "model", "") or ""),
            duration_ms=int(getattr(reply, "duration_ms", 0) or 0),
            turn=turn,
            total_prompt=state.prompt_tokens,
            total_completion=state.completion_tokens,
            total_reasoning=state.reasoning_tokens,
            total_calls=state.llm_calls,
            first_token_ms=int(first_token_ms) if first_token_ms is not None
            else int(getattr(reply, "duration_ms", 0) or 0),
            cached_tokens=cached,
            total_cached=self._total_cached_tokens,
        )

    def _fail_on_model_error(self, state: TaskState, exc: ModelError) -> None:
        """模型层失败的处理：发 ERROR 事件 + 收尾。"""
        self.bus.error(exc.kind, str(exc), fatal=True, turn=state.turn)
        state.error = {"kind": exc.kind, "message": str(exc)}
        state.finish(TaskStatus.FAILED, self._fallback_answer(state, "model_error"), "model_error")
        self.bus.task_end("failed", state.final_answer, "model_error")

    # ===================================================================== #
    # 辅助
    # ===================================================================== #
    # ===================================================================== #
    # 计划步骤：由证据推进（第二批）
    # ===================================================================== #
    def _advance_plan_by_evidence(self, state: TaskState) -> None:
        """
        每轮工具调用之后结算一次当前计划步骤。

        ★ 与旧实现的区别：旧的是"每轮无条件推进一步"，
          于是跑满 3 轮就等于"计划完成 3 步"，跟实际做成什么无关。
          现在：步骤先进入 IN_PROGRESS，**满足自己的完成条件**才打勾。
        """
        if not state.plan:
            return
        before = [(s.index, s.status) for s in state.plan]
        state.finish_current_step()
        if [(s.index, s.status) for s in state.plan] != before:
            # 状态真的变了才广播 —— GUI 的计划面板据此打勾
            self.bus.plan([s.to_dict() for s in state.plan], state.plan_note, turn=state.turn)

    # ===================================================================== #
    # 改动范围审计与验证闸门（委托 audit_gate）
    # ===================================================================== #
    @classmethod
    def _compute_audit_sync(cls, **kw: Any) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        return audit_gate.compute_audit_sync(scanner=scan_tree, **kw)

    async def _ensure_audit(self, state: TaskState, *, refresh: bool = False) -> dict[str, Any]:
        return await audit_gate.ensure_audit(state, refresh=refresh, scanner=scan_tree)

    async def _verification_view(
        self, state: TaskState, *, refresh: bool = False
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        return await audit_gate.verification_view(state, refresh=refresh, scanner=scan_tree)

    def _grade_now(self, state: TaskState, risks: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        return audit_gate.grade_now(state, risks)

    @staticmethod
    def _audit_block(audit: dict[str, Any]) -> str:
        return audit_gate.audit_block(audit)

    async def _record_audit(self, state: TaskState) -> None:
        await audit_gate.record_audit(state, bus=self.bus, scanner=scan_tree)

    @staticmethod
    def _describe_call(tc: Any) -> str:
        """把一次工具调用还原成"人看得懂的命令串"，用于错误提示和留痕。"""
        cmd = str(tc.arguments.get("command") or tc.name)
        args = tc.arguments.get("args") or []
        if isinstance(args, (list, tuple)) and args:
            cmd += " " + " ".join(str(a) for a in args)
        return cmd[:200]

    async def _verification_gate(self, state: TaskState) -> tuple[str, str]:
        return await audit_gate.verification_gate(
            state,
            max_verification_retries=self.config.max_verification_retries,
            risk_review_cb=self._risk_review_phase,
            scanner=scan_tree,
        )

    # ===================================================================== #
    # 风险收尾确认（第四批）
    # ===================================================================== #
    async def _risk_review_phase(self, state: TaskState, risky: list[dict[str, Any]]) -> None:
        """
        风险收尾确认：让模型对每条中/高风险给出**结构化**解释。

        ★ 为什么是独立的一次模型调用，而不是让它写在最终答复里：
          ① 结构化（JSON）才能被程序逐条评估，自然语言段落没法对账；
          ② 解释要进入 state 持久化，与审计记录并列，而不是混在答复文本里；
          ③ 复用现有 Agent Loop 的 `_call_model`，不新增工具、不建第二套审查 Agent。

        ★ 解释是**新的证据**，不是免检凭证 —— 评估规则在
          `_evaluate_risk_explanations`，全部是确定性规则。
        """
        msgs = await self._prepare_messages(
            state,
            history=self._history,
            include_reminder=True,
            phase_hint=phase_hint("reflect"),
        )
        listing = "\n".join(
            f"  · [{r.get('level')}] {r.get('path')}（{r.get('kind')}）："
            + ("；".join(r.get("reasons") or []) or "可能影响验证可信度")
            for r in risky
        )
        msgs.append(Message.system(RISK_REVIEW_PROMPT.format(risks=listing)))

        try:
            reply = await self._call_model(msgs, turn=state.turn, allow_tools=False)
        except ModelError as exc:
            log.warning("任务 %s 风险收尾确认模型调用失败：%s", state.task_id, exc)
            return

        obj = extract_json(reply.content)
        explanations = obj.get("explanations") if isinstance(obj, dict) else None
        if not isinstance(explanations, list):
            log.warning("任务 %s 风险收尾确认未解析出结构化解释", state.task_id)
            for r in risky:
                if not r.get("explanation"):
                    r["status"] = "detected"
                    r["resolution"] = "未给出解释（模型未输出结构化说明）"
            state.risk_reviews.append({
                "turn": state.turn, "ok": False, "note": "模型未输出结构化解释",
            })
            return

        self._evaluate_risk_explanations(state, risky, explanations)
        resolved = [r for r in risky if r.get("status") == "resolved"]
        unresolved = [r for r in risky if r.get("status") not in ("resolved",)]
        record = {
            "turn": state.turn,
            "ok": True,
            "resolved": [r.get("path") for r in resolved],
            "unresolved": [(r.get("path"), r.get("status"), r.get("resolution", "")[:80])
                           for r in unresolved],
        }
        state.risk_reviews.append(record)
        self._history.append(Message.assistant(reply.content, reasoning=reply.reasoning))
        self.bus.error(
            "risk_review",
            f"风险收尾确认：已解决 {len(resolved)} 条，未解决 {len(unresolved)} 条"
            + (f"（{[r.get('path') for r in unresolved]}）" if unresolved else ""),
            fatal=False,
            turn=state.turn,
        )
        log.info("任务 %s 风险收尾确认：%s", state.task_id, record)

    def _evaluate_risk_explanations(
        self,
        state: TaskState,
        risky: list[dict[str, Any]],
        explanations: list[Any],
    ) -> None:
        audit_gate.evaluate_risk_explanations(state, risky, explanations)

    @staticmethod
    def _command_flipped(state: TaskState) -> bool:
        return audit_gate.command_flipped(state)

    @staticmethod
    def _stamp_unverified(answer: str, detail: str) -> str:
        return audit_gate.stamp_unverified(answer, detail)

    async def _note_verification(self, state: TaskState, answer: str, status: Any) -> str:
        return await audit_gate.note_verification(state, answer, status, scanner=scan_tree)

    @staticmethod
    def _note_incomplete_steps(state: TaskState, answer: str) -> str:
        """
        把"还没满足完成条件的步骤"附到答复后面。

        ★ 为什么两条收尾路径都要加（分支 B 直接作答 / _final_phase 收尾）：
          模型很擅长写一份"看起来都做完了"的总结。步骤状态是程序记的账，
          必须出现在用户能看到的结论里，而不是只躺在计划面板上。
        """
        leftover = state.incomplete_steps()
        if not leftover:
            return answer
        lines = [answer.rstrip(), "", "---", f"⚠ 计划中仍有 {len(leftover)} 步未完成验证："]
        for s in leftover:
            extra = f" —— {s.evidence}" if s.evidence else ""
            cond = f"（完成条件：{s.completion}）" if s.completion else ""
            lines.append(f"  · 步骤 {s.index + 1}：{s.title}（{s.status.value}）{cond}{extra}")
        return "\n".join(lines)

    def _fallback_answer(self, state: TaskState, reason: str = "", complete: bool = False) -> str:
        """
        兜底答复：当模型没能给出最终答复就结束时，用已观测到的事实拼一段。

        ★ 为什么需要兜底？
          因为「任务被预算掐断」是正常结局（长任务本就该有上限）。
          此时用户不该只看到一句「已中止」，而应该看到
          「Agent 已经看到了什么、做到哪一步」—— 这些信息是有价值的。

        ★ 两个参数的含义（都不能省）：
          reason    结束原因。★ 必须**显式传入**而不是读 state.end_reason ——
                    因为调用点是 `finish(..., self._fallback_answer(state), reason)`，
                    参数在 finish 之前求值，那时 state.end_reason 还是空字符串。
                    写成读 state 会出现「任务在「」处结束」这种荒谬输出。
          complete  是否属于「正常完成」。★ 只有被中断才该说「不是完整结论」；
                    正常收敛却加这句话会误导用户以为任务失败。

        ★ 同时要诚实：中断时必须明确说明这不是完整结论。
          绝不能把半成品包装成结论，那比不给更糟。
        """
        if state.final_answer:
            return state.final_answer

        reason = reason or state.end_reason or "未知"
        lines: list[str] = []

        if complete:
            lines.append(f"任务已完成（第 {state.turn} 轮，共观测 {len([e for e in state.evidence_summary if e.ok])} 条事实）。")
        else:
            lines.append(
                f"任务在「{reason}」处中断（第 {state.turn} 轮，已观测 "
                f"{len([e for e in state.evidence_summary if e.ok])} 条事实）。"
            )

        if state.plan:
            done = [s for s in state.plan if s.status.value == "done"]
            lines.append(f"计划共 {len(state.plan)} 步，已完成 {len(done)} 步。")
            for s in state.incomplete_steps():
                lines.append(f"  · 步骤 {s.index + 1} 未完成：{s.title}（{s.status.value}）")

        if state.audit:
            block = self._audit_block(state.audit)
            if block:
                lines.append("\n" + block)

        if state.tool_events:
            lines.append("\n已执行的动作：")
            for ev in state.tool_events[-8:]:
                flag = "✓" if ev.ok else "✗"
                lines.append(f"  {flag} {ev.tool}：{ev.summary[:100]}")

        if state.change_records:
            lines.append("\n已修改的文件：")
            for cr in state.change_records:
                lines.append(f"  · {cr.path}（{cr.action}）")

        if not complete:
            lines.append("\n以上为中断时的实际进展，不是完整结论。")
        return "\n".join(lines)

    @staticmethod
    def _trim_data(data: Any, limit: int = 4000) -> Any:
        """裁剪事件里的 data，避免一个巨大文件内容把事件流撑爆。"""
        if data is None:
            return None
        if isinstance(data, dict):
            out = {}
            for k, v in data.items():
                if k == "content" and isinstance(v, str) and len(v) > limit:
                    out[k] = v[:limit] + f"…（截断，原 {len(v)} 字符）"
                    out["truncated"] = True
                elif isinstance(v, (str, int, float, bool, list, dict)) or v is None:
                    out[k] = v
                else:
                    out[k] = str(v)
            return out
        if isinstance(data, str) and len(data) > limit:
            return data[:limit] + f"…（截断，原 {len(data)} 字符）"
        return data
