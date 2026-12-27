"""
Loom Agent v0.1 · Agent 运行状态（TaskState）

★ 核心设计命题：State ≠ 对话历史
--------------------------------
老项目（小智）把「喂给模型的消息数组」当成状态的全部。这带来三个具体问题：

  ① **模型看到 ≠ 程序知道**。「我已经读了 3 个文件」这句话只存在于模型的上下文里，
     程序本身无法据此做任何判断（比如「证据是否足够」）。

  ② **无法做预算控制**。轮数上限只能靠循环外部计数器，工具调用次数、同工具重复次数
     散落在各处，无法统一裁定。

  ③ **无法中断/恢复**。审批挂起后，恢复现场全靠重放消息数组，一旦消息被裁剪就丢了。

所以 Loom 把状态显式拆成两层：

    ┌─────────────────────────────────────────────┐
    │ TaskState          ← 程序的状态（本文件）    │
    │   plan / evidence / budgets / approvals ... │
    ├─────────────────────────────────────────────┤
    │ messages[]         ← 模型的状态（喂给 LLM）  │
    │   system / user / assistant / tool ...      │
    └─────────────────────────────────────────────┘

两者的关系：TaskState **派生** messages（`context.py` 负责），而不是反过来。
程序永远以 TaskState 为准；messages 只是为了「让模型也能看到」。

这条边界一旦立住，后面所有能力都是自然生长出来的：
  · 证据校验 → 查 evidence_summary
  · 重复熔断 → 查 tool_events 指纹
  · 审批恢复 → 查 pending_approval + 已授权的 approval_id
  · 变更回溯 → 查 change_records

依赖方向
--------
agent/state.py 只依赖 events.py，不依赖 tools/ server/。
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


# --------------------------------------------------------------------------- #
# 枚举
# --------------------------------------------------------------------------- #
class TaskStatus(str, Enum):
    """任务级状态。注意与「阶段」区分：状态是粗粒度生命周期，阶段是轮内循环。"""

    CREATED = "created"                  # 已创建，未开始
    RUNNING = "running"                  # 循环进行中
    AWAITING_APPROVAL = "awaiting_approval"  # ★ 挂起等待用户批准
    DONE = "done"                          # 正常收敛
    ABORTED = "aborted"                    # 被预算/熔断强制中止
    FAILED = "failed"                      # 不可恢复错误


class StepStatus(str, Enum):
    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    DONE = "done"
    SKIPPED = "skipped"
    FAILED = "failed"
    BLOCKED = "blocked"          # 第二批新增：被外部条件挡住（如命中禁止路径）


class ApprovalStatus(str, Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXPIRED = "expired"     # 超时视同拒绝，但单独记，便于用户回看「我错过了什么」


class RiskLevel(str, Enum):
    """风险等级。决定审批时展示的警示强度，以及未来「自动批准」策略的分档。"""

    READ = "read"           # 只读，无副作用
    WRITE = "write"         # 写入/修改文件
    DELETE = "delete"       # 删除文件
    EXEC = "exec"           # 执行命令


VALID_TODO_STATUSES = ("pending", "in_progress", "done", "blocked")


@dataclass
class TodoItem:
    """跨上下文压缩保留的显式任务清单项（由模型通过 update_todo 维护）。"""

    id: str
    content: str
    status: str = "pending"
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "content": self.content,
            "status": self.status,
            "note": self.note,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any], *, fallback_id: str = "t1") -> "TodoItem":
        raw_status = str(data.get("status") or "pending").strip().lower()
        status = raw_status if raw_status in VALID_TODO_STATUSES else "pending"
        return cls(
            id=str(data.get("id") or fallback_id).strip()[:32] or fallback_id,
            content=str(data.get("content") or "").strip()[:240],
            status=status,
            note=str(data.get("note") or "").strip()[:400],
        )


# --------------------------------------------------------------------------- #
# 反序列化辅助（checkpoint 恢复用）
# --------------------------------------------------------------------------- #
def _as_enum(enum_cls: Any, value: Any, default: Any) -> Any:
    """
    宽容地把持久化里的字符串转回枚举。

    ★ 为什么宽容：快照可能是旧版本写的（枚举后来加过值，也可能被手改过）。
      一条脏值不应该让整条恢复链断掉 —— 退回默认值 + 调用方在报告里体现即可。
    """
    if isinstance(value, enum_cls):
        return value
    try:
        return enum_cls(value)
    except (ValueError, TypeError):
        return default


def _as_dict_list(value: Any) -> list[dict[str, Any]]:
    """只保留 dict 元素（快照被手改坏时不至于在列表推导里炸掉）。"""
    if not isinstance(value, list):
        return []
    return [x for x in value if isinstance(x, dict)]


def _as_dict(value: Any) -> dict[str, Any]:
    """非 dict 一律退回空 dict（旧快照里这些字段可能是 null）。"""
    return dict(value) if isinstance(value, dict) else {}


def _as_int(value: Any, default: int = 0) -> int:
    """宽容整数转换：脏值（字符串/None/对象）一律退回默认值。"""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_float(value: Any, default: float = 0.0) -> float:
    """宽容浮点转换（时间戳/耗时用）。"""
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


# --------------------------------------------------------------------------- #
# 权限模式（步骤 6）
# --------------------------------------------------------------------------- #
# ★ 为什么放在 state.py 而不是 sandbox/acl.py：
#   agent/ 不能 import sandbox/（依赖方向是 server → agent → tools，
#   sandbox 与 tools 平级）。模式是**任务级状态**，天然属于 TaskState 的词汇。
#   acl.py 里有同名的 READ_ONLY/WORKSPACE_WRITE/FULL_ACCESS 常量，
#   两边字符串必须一致（selfcheck 里有断言守着）。
SESSION_MODE_READ_ONLY = "read-only"
SESSION_MODE_WORKSPACE_WRITE = "workspace-write"
SESSION_MODE_FULL_ACCESS = "full-access"
SESSION_MODE_DESKTOP = "desktop"

VALID_SESSION_MODES = (
    SESSION_MODE_READ_ONLY,
    SESSION_MODE_WORKSPACE_WRITE,
    SESSION_MODE_FULL_ACCESS,
    SESSION_MODE_DESKTOP,
)

# 默认值与历史行为一致：能写工作区、能跑命令（步骤 5 之前是审批放行，之后是直接执行）
DEFAULT_SESSION_MODE = SESSION_MODE_WORKSPACE_WRITE


def normalize_session_mode(raw: str | None) -> str:
    """
    把任意输入归一成合法模式。

    - 空 / None → 默认 workspace-write
    - 合法值 → 原样返回
    - 非法值 → **抛 ValueError**，不静默降级

    ★ 为什么非法值要抛：模式决定沙箱强度。用户写错一个字母
      （比如 "readonly" 少了连字符）却拿到 workspace-write，
      是"以为自己在只读、实际能写"的危险错觉。宁可起任务时报错。
    """
    if raw is None:
        return DEFAULT_SESSION_MODE
    text = str(raw).strip().lower()
    if not text:
        return DEFAULT_SESSION_MODE
    if text not in VALID_SESSION_MODES:
        raise ValueError(
            f"未知的权限模式：{raw!r}（合法值：{' | '.join(VALID_SESSION_MODES)}）"
        )
    return text


# --------------------------------------------------------------------------- #
# 预算
# --------------------------------------------------------------------------- #
@dataclass
class Budgets:
    """
    任务级预算。所有「刹车」集中在这里，不再散落各处。

    老项目有两道刹车（轮数上限 30 + 重复指纹熔断 3），但硬编码在循环里。
    这里把它们变成**可配置的字段**，并补上时长与工具调用总数。
    """

    max_turns: int = 20                  # 最多几轮 Agent 循环（C2 定稿）
    max_seconds: float = 300.0           # 墙钟总时长上限
    max_tool_calls: int = 40             # 工具调用总数上限
    max_same_call_repeat: int = 3        # 同一工具+同一参数重复几次就熔断
    max_errors: int = 5                  # 连续错误上限
    approval_timeout_s: float = 180.0    # 单次审批等待上限（超时=拒绝）
    min_evidence: int = 1                # 收尾前至少要拿到几条证据（C3 定稿）

    # ---- 用量（运行期累加）------------------------------------------------
    turns_used: int = 0
    tool_calls_used: int = 0
    errors_used: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "max_turns": self.max_turns,
            "max_seconds": self.max_seconds,
            "max_tool_calls": self.max_tool_calls,
            "max_same_call_repeat": self.max_same_call_repeat,
            "max_errors": self.max_errors,
            "approval_timeout_s": self.approval_timeout_s,
            "min_evidence": self.min_evidence,
            "turns_used": self.turns_used,
            "tool_calls_used": self.tool_calls_used,
            "errors_used": self.errors_used,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Budgets":
        """
        重建预算。

        ★ 上限与用量都还原：续跑不是"重新领一份预算"，
          否则断一次就能无限续命，轮数上限形同虚设。
        ★ 用 `is None` 判断缺字段，不用 `or`：`0` 是合法值（0 = 不设上限），
          `or base.x` 会把 0 悄悄换回默认上限 —— "不限"变成"照旧限"。
        """
        base = cls()

        def _pick(key: str, default: Any, cast: Any) -> Any:
            raw = data.get(key)
            return default if raw is None else cast(raw)

        return cls(
            max_turns=_pick("max_turns", base.max_turns, int),
            max_seconds=_pick("max_seconds", base.max_seconds, float),
            max_tool_calls=_pick("max_tool_calls", base.max_tool_calls, int),
            max_same_call_repeat=_pick("max_same_call_repeat", base.max_same_call_repeat, int),
            max_errors=_pick("max_errors", base.max_errors, int),
            approval_timeout_s=_pick("approval_timeout_s", base.approval_timeout_s, float),
            min_evidence=_pick("min_evidence", base.min_evidence, int),
            turns_used=int(data.get("turns_used") or 0),
            tool_calls_used=int(data.get("tool_calls_used") or 0),
            errors_used=int(data.get("errors_used") or 0),
        )

    def check(self, started_at: float) -> tuple[str, Any, Any] | None:
        """
        统一预算裁定。

        返回 None 表示全部通过；否则返回 (kind, limit, used)：
            ("turns", 20, 20) / ("seconds", 300, 312.4) / ("tool_calls", 40, 41)

        ★ `0` / 负数 = **不设上限**（2026-11-13 用户要求）。
          桌面模式是"截图→定位→点击→验证"的长往返，墙钟/轮次一刀切会在
          任务做到一半时砍掉（实测 18 轮被 300s 砍）。设 0 表示这一类不再设限，
          真正兜底的刹车是：软熔断（同参重复）、连续错误、无进展终止 ——
          它们看的是"有没有在推进"，不是"跑了多久"。
          ⚠️ 注意不能沿用"0 就立刻超限"的旧语义，否则"不限"会变成"立即死"。
        """
        if self.max_turns > 0 and self.turns_used >= self.max_turns:
            return ("turns", self.max_turns, self.turns_used)
        if self.max_tool_calls > 0 and self.tool_calls_used >= self.max_tool_calls:
            return ("tool_calls", self.max_tool_calls, self.tool_calls_used)
        # ★ 不再按全任务终身累计 errors_used 强杀长任务：
        #   80~100 次工具调用里偶发 5 次小报错仍属正常推进（成功率 >90%），
        #   真正的失败刹车由 core._pre_turn_check 的连续失败熔断（consecutive_errors >= max_errors）
        #   与重复调用熔断负责。errors_used 仍继续累计用于统计观测。
        elapsed = time.time() - started_at
        if self.max_seconds > 0 and elapsed >= self.max_seconds:
            return ("seconds", self.max_seconds, round(elapsed, 1))
        return None


# --------------------------------------------------------------------------- #
# 计划
# --------------------------------------------------------------------------- #
@dataclass
class PlanStep:
    """
    计划中的一步。

    第二批新增的四个字段（`completion` / `check` / `evidence` / `marks`）是为了解决
    「进度由循环记账而非证据决定」的问题：步骤能不能算完成，必须由
    **这一步开始之后产生的新证据**说话，而不是"又跑了一轮"。

    ★ 兼容性：四个字段都有默认值，旧的持久化 state_json 缺字段也能加载。
    """

    index: int
    title: str
    status: StepStatus = StepStatus.PENDING
    detail: str = ""
    # ---- 完成条件（计划本身声明的）---------------------------------
    completion: str = ""          # 自然语言：这一步怎样算做完
    check: str = "observation"    # 机器可判定的检查类型（见 step_check_met）
    # ---- 完成证据（实际结算时写入）---------------------------------
    evidence: str = ""            # 满足完成条件的那条证据摘要
    started_turn: int = 0
    ended_turn: int = 0
    # 步骤开始时的三个游标：(证据数, 命令数, 变更数)。不进 to_dict。
    marks: tuple[int, int, int] = (0, 0, 0)

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "title": self.title,
            "status": self.status.value,
            "detail": self.detail,
            "completion": self.completion,
            "check": self.check,
            "evidence": self.evidence,
            "started_turn": self.started_turn,
            "ended_turn": self.ended_turn,
            # ★ marks 必须进快照：它是"这一步开始时的证据游标"，
            #   续跑时若丢失会被当成 (0,0,0) —— 历史证据会把当前步误判成已完成。
            "marks": list(self.marks),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PlanStep":
        marks_raw = data.get("marks")
        marks: tuple[int, int, int] = (0, 0, 0)
        if isinstance(marks_raw, (list, tuple)) and len(marks_raw) == 3:
            try:
                marks = (int(marks_raw[0]), int(marks_raw[1]), int(marks_raw[2]))
            except (TypeError, ValueError):
                marks = (0, 0, 0)
        return cls(
            index=_as_int(data.get("index")),
            title=str(data.get("title") or ""),
            status=_as_enum(StepStatus, data.get("status"), StepStatus.PENDING),
            detail=str(data.get("detail") or ""),
            completion=str(data.get("completion") or ""),
            check=str(data.get("check") or "observation"),
            evidence=str(data.get("evidence") or ""),
            started_turn=_as_int(data.get("started_turn")),
            ended_turn=_as_int(data.get("ended_turn")),
            marks=marks,
        )


# --------------------------------------------------------------------------- #
# 证据
# --------------------------------------------------------------------------- #
@dataclass
class Evidence:
    """
    一条「外部证据」。

    ★ 为什么需要它？
      Coding Agent 的铁律：**模型自称「我看过了/我改好了」不算数**，
      必须有实际观测（读了文件、跑了命令）作支撑。
      C3 决定启用 min_evidence=1，就是为了杜绝「第一轮就凭想象作答」。
    """

    source: str          # 工具名，如 "read_file"
    summary: str         # 一句话摘要，如 "读到 main.py 共 80 行"
    ref: str = ""        # 位置引用，如 "main.py:1-80"
    ok: bool = True
    ts: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "summary": self.summary,
            "ref": self.ref,
            "ok": self.ok,
            "ts": self.ts,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Evidence":
        return cls(
            source=str(data.get("source") or ""),
            summary=str(data.get("summary") or ""),
            ref=str(data.get("ref") or ""),
            ok=bool(data.get("ok", True)),
            ts=float(data.get("ts") or 0.0),
        )


# --------------------------------------------------------------------------- #
# 命令执行记录（完成验证闸门用）
# --------------------------------------------------------------------------- #
@dataclass
class CommandRecord:
    """
    一次「有退出码的执行」的结果。

    ★ 为什么单独记一份，而不是从 evidence_summary 推？
      evidence 只留「成功的观测」，失败的命令根本不会进去。
      而"最后一次命令是红的"恰恰是**判断任务有没有完成**最关键的一条事实。

    ★ 为什么只记最后 20 条？
      闸门只关心最近一次；留一点历史是为了出问题时能回看。
    """

    command: str
    exit_code: int | None
    ok: bool
    turn: int = 0
    ts: float = field(default_factory=time.time)
    stderr_tail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "command": self.command,
            "exit_code": self.exit_code,
            "ok": self.ok,
            "turn": self.turn,
            "ts": self.ts,
            "stderr_tail": self.stderr_tail,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CommandRecord":
        raw_code = data.get("exit_code")
        return cls(
            command=str(data.get("command") or ""),
            # ★ exit_code 允许 None（超时/未执行），不能强转 int
            exit_code=int(raw_code) if isinstance(raw_code, (int, float)) else None,
            ok=bool(data.get("ok", False)),
            turn=int(data.get("turn") or 0),
            ts=float(data.get("ts") or 0.0),
            stderr_tail=str(data.get("stderr_tail") or ""),
        )


# --------------------------------------------------------------------------- #
# 工具调用记录
# --------------------------------------------------------------------------- #
@dataclass
class ToolEvent:
    """
    一次工具调用的完整留痕。

    两个用途：
      ① 熔断指纹：`fingerprint` = 工具名 + 归一化参数，重复计数
      ② 上下文压缩：只把最近 N 条完整结果喂给模型，更早的降级成摘要
    """

    call_id: str
    tool: str
    args: dict[str, Any]
    ok: bool = True
    summary: str = ""
    error_kind: str = ""
    duration_ms: int = 0
    turn: int = 0
    ts: float = field(default_factory=time.time)

    @property
    def fingerprint(self) -> str:
        """
        调用指纹：同工具 + 同参数 → 同指纹。

        用 sorted(args) 保证 {"a":1,"b":2} 与 {"b":2,"a":1} 指纹一致。
        这是「重复熔断」的判定依据 —— 模型反复用同样参数调同样的工具，
        说明它卡住了，继续下去只会烧 token。
        """
        import json

        try:
            norm = json.dumps(self.args, sort_keys=True, ensure_ascii=False, default=str)
        except Exception:  # noqa: BLE001
            norm = repr(self.args)
        return f"{self.tool}:{norm}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "call_id": self.call_id,
            "tool": self.tool,
            "args": self.args,
            "ok": self.ok,
            "summary": self.summary,
            "error_kind": self.error_kind,
            "duration_ms": self.duration_ms,
            "turn": self.turn,
            "ts": self.ts,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ToolEvent":
        args = data.get("args")
        return cls(
            call_id=str(data.get("call_id") or ""),
            tool=str(data.get("tool") or ""),
            args=args if isinstance(args, dict) else {},
            ok=bool(data.get("ok", True)),
            summary=str(data.get("summary") or ""),
            error_kind=str(data.get("error_kind") or ""),
            duration_ms=int(data.get("duration_ms") or 0),
            turn=int(data.get("turn") or 0),
            ts=float(data.get("ts") or 0.0),
        )


# --------------------------------------------------------------------------- #
# 审批
# --------------------------------------------------------------------------- #
@dataclass
class PendingApproval:
    """
    一次待审批请求（Agent 挂起时的现场）。

    ★ 为什么要 args_hash？
      防止「批准 A，执行 B」—— 用户在界面上看到的是 read_file("a.py")，
      但如果在挂起期间参数被换掉（或被篡改），就会被执行成别的东西。
      args_hash 在「发起审批」时算好，在「真正执行」前再算一次比对，
      不一致直接拒绝。

    ★ 为什么 approval_id 要一次性？
      防止重放：同一个 approval_id 只能被 resolve 一次（见 approval.py 的 pop）。
    """

    approval_id: str
    tool: str
    args: dict[str, Any]
    args_hash: str
    risk: RiskLevel
    # 面向用户的说明（由工具提供，不是模型自由发挥的文案）
    action: str          # 要做什么，如 "写入文件"
    target: str          # 作用对象，如 "D:/proj/main.py"
    impact: str = ""     # 可能影响
    preview: str = ""    # 预览内容（如 write_file 的内容前若干行）
    turn: int = 0
    created_at: float = field(default_factory=time.time)
    status: ApprovalStatus = ApprovalStatus.PENDING

    @staticmethod
    def new_id() -> str:
        return f"apr_{uuid.uuid4().hex[:10]}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "approval_id": self.approval_id,
            "tool": self.tool,
            "args": self.args,
            "args_hash": self.args_hash,
            "risk": self.risk.value,
            "action": self.action,
            "target": self.target,
            "impact": self.impact,
            "preview": self.preview,
            "turn": self.turn,
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PendingApproval":
        args = data.get("args")
        return cls(
            approval_id=str(data.get("approval_id") or ""),
            tool=str(data.get("tool") or ""),
            args=args if isinstance(args, dict) else {},
            args_hash=str(data.get("args_hash") or ""),
            risk=_as_enum(RiskLevel, data.get("risk"), RiskLevel.WRITE),
            action=str(data.get("action") or ""),
            target=str(data.get("target") or ""),
            impact=str(data.get("impact") or ""),
            preview=str(data.get("preview") or ""),
            turn=int(data.get("turn") or 0),
            created_at=float(data.get("created_at") or 0.0),
            status=_as_enum(ApprovalStatus, data.get("status"), ApprovalStatus.PENDING),
        )


@dataclass
class ApprovalRecord:
    """已决策的审批历史（审计用：谁在什么时候批了什么）。"""

    approval_id: str
    tool: str
    target: str
    status: ApprovalStatus
    args_hash: str
    decided_at: float = field(default_factory=time.time)
    reason: str = ""     # 用户拒绝时可填理由（CLI 里可选输入）

    def to_dict(self) -> dict[str, Any]:
        return {
            "approval_id": self.approval_id,
            "tool": self.tool,
            "target": self.target,
            "status": self.status.value,
            "args_hash": self.args_hash,
            "decided_at": self.decided_at,
            "reason": self.reason,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ApprovalRecord":
        return cls(
            approval_id=str(data.get("approval_id") or ""),
            tool=str(data.get("tool") or ""),
            target=str(data.get("target") or ""),
            status=_as_enum(ApprovalStatus, data.get("status"), ApprovalStatus.PENDING),
            args_hash=str(data.get("args_hash") or ""),
            decided_at=float(data.get("decided_at") or 0.0),
            reason=str(data.get("reason") or ""),
        )


# --------------------------------------------------------------------------- #
# 变更
# --------------------------------------------------------------------------- #
@dataclass
class ChangeRecord:
    """
    一次文件变更留痕。

    v0.1a 只有 write_file（新建/覆盖）。v0.1b 加 edit_file/delete_file 后，
    这里会补上 diff 摘要与 before/after hash，成为「回滚」的依据。
    """

    path: str
    action: str          # "create" | "overwrite" | "edit" | "delete"
    before_hash: str = ""   # "" 表示原本不存在
    after_hash: str = ""
    added: int = 0
    removed: int = 0
    approval_id: str = ""
    backup_path: str = ""   # 覆盖前备份位置（给用户后悔的机会）
    turn: int = 0           # 发生在第几轮（证据分级要按轮次对齐）
    ts: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "action": self.action,
            "before_hash": self.before_hash,
            "after_hash": self.after_hash,
            "added": self.added,
            "removed": self.removed,
            "approval_id": self.approval_id,
            "backup_path": self.backup_path,
            "turn": self.turn,
            "ts": self.ts,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ChangeRecord":
        return cls(
            path=str(data.get("path") or ""),
            action=str(data.get("action") or ""),
            before_hash=str(data.get("before_hash") or ""),
            after_hash=str(data.get("after_hash") or ""),
            added=int(data.get("added") or 0),
            removed=int(data.get("removed") or 0),
            approval_id=str(data.get("approval_id") or ""),
            backup_path=str(data.get("backup_path") or ""),
            turn=int(data.get("turn") or 0),
            ts=float(data.get("ts") or 0.0),
        )


# --------------------------------------------------------------------------- #
# 任务状态（总装配）
# --------------------------------------------------------------------------- #
@dataclass
class TaskState:
    """
    一个任务的完整程序状态。

    这是 Agent Core 的「唯一真相」。每一轮循环都读写它，
    每一轮结束都可以整体序列化（`to_dict`）用于调试页展示。
    """

    # ---- 身份 --------------------------------------------------------------
    task_id: str = field(default_factory=lambda: f"task_{uuid.uuid4().hex[:8]}")
    goal: str = ""                     # 用户原始任务
    workspace: str = ""                # 工作区根目录（绝对路径，已 realpath）
    model: str = ""                    # 使用的模型标识（便于对比不同模型表现）

    # ---- 生命周期 ----------------------------------------------------------
    status: TaskStatus = TaskStatus.CREATED
    started_at: float = field(default_factory=time.time)
    ended_at: float = 0.0
    end_reason: str = ""               # 结束原因（对应 9 种终止条件之一）

    # ---- 五阶段 ------------------------------------------------------------
    plan: list[PlanStep] = field(default_factory=list)
    plan_note: str = ""                # 计划调整说明（REFLECT 后可能改写计划）
    current_step_index: int = 0
    turn: int = 0                      # 当前轮次（从 1 开始）

    # ---- 观测留痕 ----------------------------------------------------------
    tool_events: list[ToolEvent] = field(default_factory=list)
    evidence_summary: list[Evidence] = field(default_factory=list)
    reflections: list[dict[str, Any]] = field(default_factory=list)

    # ---- 执行结果（完成验证闸门的依据）-------------------------------------
    # ★ 与 evidence_summary 的分工：
    #   evidence 记「成功的观测」，用来判断"有没有看过"；
    #   command_history 记「带退出码的执行」，用来判断"最后到底过没过"。
    command_history: list[CommandRecord] = field(default_factory=list)
    verification_retries: int = 0      # 因为"最后一条命令失败"被驳回的次数

    # ---- 第二批：改动范围审计 ----------------------------------------------
    # 允许/禁止的路径（相对工作区）。默认只允许整个工作区、不禁任何路径，
    # 所以不传这两项时行为与之前完全一致。
    allowed_paths: list[str] = field(default_factory=lambda: ["."])
    forbidden_paths: list[str] = field(default_factory=list)
    # 任务开始时的文件快照：{相对路径: {size, mtime_ns, sha}}
    # ★ 为什么需要基线：用户任务开始前就有的未提交修改**不是** Agent 干的。
    #   没有基线就会把用户的改动算到 Agent 头上。
    baseline_files: dict[str, Any] = field(default_factory=dict)
    audit: dict[str, Any] = field(default_factory=dict)
    # ---- 第三批：任务意图 / 用户约束 / 验证风险 / 证据等级 ----
    intent: str = "unknown"
    intent_confidence: str = "unknown"
    intent_reasons: list[str] = field(default_factory=list)
    constraints: dict[str, bool] = field(default_factory=dict)
    risks: list[dict[str, Any]] = field(default_factory=list)
    evidence: dict[str, Any] = field(default_factory=dict)
    # ---- 第四批：风险收尾确认 ----
    # 每条 risk 自带 status: detected / explained / resolved / unresolved
    risk_review_retries: int = 0
    risk_reviews: list[dict[str, Any]] = field(default_factory=list)
    # ---- 第五批：范围冲突 / 读取缓存 / 压缩记录 -------------------------
    # 任务目标与权限范围的冲突（要求改的范围在允许范围之外，或同时被禁止）
    scope_conflicts: list[dict[str, Any]] = field(default_factory=list)
    # 任务级文件读取缓存：{相对路径: {hash, lines, size, turn, tool}}
    read_cache: dict[str, dict[str, Any]] = field(default_factory=dict)
    # 缓存相关的可观测说明（命中/失效），给摘要与审计用
    cache_notes: list[str] = field(default_factory=list)
    # 已读取文件清单（每轮由 AgentCore 重建，进 progress 提醒）
    read_index: list[dict[str, Any]] = field(default_factory=list)
    # 历史落盘失败次数（不静默：失败要可见，但不应中断任务）
    history_persist_errors: int = 0
    # Graph 引擎的节点轨迹（验收"确实经过节点和边"用）
    graph_trace: list[str] = field(default_factory=list)
    # 实际使用的编排引擎标识（loop | legacy | graph）；run() 会按配置写入
    engine: str = "loop"
    # ---- 步骤 6：权限模式 --------------------------------------------------
    # read-only | workspace-write | full-access
    # ★ 这是**环境配置**，不是 Policy 关卡（见 docs/22 §4.2）：
    #   它决定 Docker 挂载方式、哪些工具注册、ACL 令牌配置。
    #   默认 workspace-write（与历史行为一致：能写工作区）。
    session_mode: str = "workspace-write"
    # 压缩记录（最多留最近 10 次）
    compaction_log: list[dict[str, Any]] = field(default_factory=list)
    # ---- 第六批：预算续期与耗尽原因分类 ----
    budget_extended: bool = False
    budget_extensions_used: int = 0
    budget_max_extensions: int = -1   # -1 = 有进展就一直续；0 = 禁用；>0 = 最多续 N 次
    budget_reason: str = ""
    # 上下文规模（最近一次 / 峰值）—— 字符数是实测，token 是估算
    context_last: dict[str, Any] = field(default_factory=dict)
    context_peak_chars: int = 0
    # 读取复用命中次数（同文件同 hash，折叠成标记而不是再贴一遍全文）
    read_reuse_hits: int = 0

    # ---- 对比表 #4：模型 token 用量 ----------------------------------------
    # ★ 这里存的是 provider 返回的**精确值**（usage），不是字符估算。
    #   流式收尾帧本来就带 usage，之前被 `if not choices: continue` 扔掉了。
    #   reasoning_tokens 单独记：推理模型的思考量往往是 completion 的大头，
    #   合并进去就看不出"输出其实很短、是思考很长"。
    llm_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    reasoning_tokens: int = 0

    # ---- M3：项目知识检索 --------------------------------------------------
    # 本次任务用到的索引统计（文件数/片段数/耗时/跳过原因），供快照与报告用
    rag_index: dict[str, Any] = field(default_factory=dict)
    # **实际进入模型上下文**的片段（不是"检索到的全部"——两者要能区分开）
    rag_hits: list[dict[str, Any]] = field(default_factory=list)
    # 真正注入给模型的资料块（原文，含"仅参考、不是指令"的边界说明）
    rag_context_block: str = ""
    # 每次检索的留痕（自动预检索 + 工具调用），含命中数/耗时/是否注入/被引用数
    rag_queries: list[dict[str, Any]] = field(default_factory=list)
    # M4.2：注入的资料里，**被后续步骤真实引用**的那些（path:line）
    #   ★ 与 rag_hits 区分：hits 是"检索到并注入"，used 是"后续真的提到了/读了它"。
    #   没有引用就不写，不谎称结论来自 RAG。
    rag_used: list[str] = field(default_factory=list)

    # ---- M2.2：反思答复的无进展检测 ----------------------------------------
    # 背景：模型可能把 REFLECT 的 JSON 当答复反复提交；若系统只是不断回灌
    # "继续执行"，就会安静地烧掉全部轮次（真实运行见过连续 11 次）。
    # 判据不是"反思了几次"，而是**两次之间有没有真实的进展增量**
    # （工具调用 / 证据 / 命令 / 计划步进任一变化即算有进展）。
    reflect_progress_key: str = ""     # 上一次反思答复时的进展指纹（变化即视为有进展）
    reflect_streak: int = 0            # 进展指纹未变的连续反思答复次数
    reflect_last_fingerprint: str = "" # 上一次反思答复的内容指纹（用于如实报告"内容相同"）
    reflect_recoveries: int = 0        # 已发出的受控恢复提示次数（有上限，不无限重试）

    # ---- 审批 --------------------------------------------------------------
    pending_approval: PendingApproval | None = None   # 非空 = 正在挂起
    approval_history: list[ApprovalRecord] = field(default_factory=list)

    # ---- 变更 --------------------------------------------------------------
    change_records: list[ChangeRecord] = field(default_factory=list)

    # ---- 长任务持久化进度锚点（Todo + Milestones，跨压缩/断点保留）---------
    todos: list[TodoItem] = field(default_factory=list)
    progress_notes: list[str] = field(default_factory=list)
    # ---- Wave 2：运行中插话纠偏记录（跨压缩/刷新保留）---------------------
    steering_notes: list[dict[str, Any]] = field(default_factory=list)

    # ---- 预算与计数 --------------------------------------------------------
    budgets: Budgets = field(default_factory=Budgets)
    consecutive_errors: int = 0

    # ---- 结果 --------------------------------------------------------------
    final_answer: str = ""
    error: dict[str, Any] | None = None

    # ---- 私有：重复指纹计数 ------------------------------------------------
    _repeat_counter: dict[str, int] = field(default_factory=dict, repr=False)

    # ===================================================================== #
    # 轮次
    # ===================================================================== #
    def next_turn(self) -> int:
        """进入下一轮，返回新的轮次号。"""
        self.turn += 1
        self.budgets.turns_used = self.turn
        return self.turn

    # ===================================================================== #
    # 工具调用留痕
    # ===================================================================== #
    def record_tool_call(
        self,
        call_id: str,
        tool: str,
        args: dict[str, Any],
        *,
        ok: bool,
        summary: str,
        error_kind: str = "",
        duration_ms: int = 0,
    ) -> ToolEvent:
        """
        记录一次工具调用，返回 ToolEvent。

        副作用（重要，别拆出去）：
          · 累加 tool_calls_used
          · 维护重复指纹计数 → 供 should_break_repeat 熔断
          · ok=True 时顺手把摘要升级为一条 Evidence
        """
        ev = ToolEvent(
            call_id=call_id,
            tool=tool,
            args=args,
            ok=ok,
            summary=summary,
            error_kind=error_kind,
            duration_ms=duration_ms,
            turn=self.turn,
        )
        self.tool_events.append(ev)
        self.budgets.tool_calls_used += 1

        fp = ev.fingerprint
        self._repeat_counter[fp] = self._repeat_counter.get(fp, 0) + 1

        if ok:
            self.consecutive_errors = 0
        else:
            self.consecutive_errors += 1
            self.budgets.errors_used += 1

        return ev

    def add_evidence(self, item: Evidence) -> None:
        self.evidence_summary.append(item)

    def repeat_count(self, tool: str, args: dict[str, Any]) -> int:
        """同指纹已出现次数（含即将执行的这次之前的数量）。"""
        ev = ToolEvent(call_id="", tool=tool, args=args)
        return self._repeat_counter.get(ev.fingerprint, 0)

    def clear_repeat_counts(self, *, keep_fingerprint: str = "") -> None:
        """
        工作区发生实质写/删操作后重置其它调用指纹的重复计数。

        ★ 为什么保留 `keep_fingerprint`：
          · 改文件（edit_file/write_file）后再重跑同一条命令（run_command）或重读同一文件，
            运行环境已变化，不应被旧失败计数触发 max_same_call_repeat 误熔断；
          · 但如果模型连续 N 次发出完全相同的 write_file/edit_file，仍能被自身指纹正常熔断。
        """
        if keep_fingerprint and keep_fingerprint in self._repeat_counter:
            keep = self._repeat_counter[keep_fingerprint]
            self._repeat_counter.clear()
            self._repeat_counter[keep_fingerprint] = keep
        else:
            self._repeat_counter.clear()

    def failed_before(self, tool: str, args: dict[str, Any]) -> ToolEvent | None:
        """
        这个「工具+参数」之前有没有**确定性失败**过？返回那次失败的 ToolEvent。

        ★ 和 should_break_repeat 的区别（真实模型跑通后才补的）
        ──────────────────────────────────────────────────────
        should_break_repeat 数的是「出现过几次」，阈值默认 3 —— 它是给
        「模型可能换个角度再来一次」留余地的**软熔断**。

        但有一类失败是**确定性的**：参数一模一样、失败原因一模一样，
        再调用一次结果必然相同。典型是策略性拒绝：
          · path_outside_workspace —— 路径越界，重试一万次也还是越界
          · sensitive_file         —— 敏感文件，不看内容就是不看
          · permission_denied      —— 用户已明确拒绝

        实测（用真实 qwen 跑「读取 C:/Windows/.../hosts」）：
        模型连续两次拿同样的参数去撞同一堵墙，第 3 次才会被软熔断拦下。
        虽然最终没死循环，但那两次是纯浪费的 token 和轮次。

        所以这里单独提供「确定性失败」的判定：只要**失败过且不可重试**，
        第二次就直接拒掉，并明确告诉模型「这个错误不可重试，别再试了」。
        阈值从 3 降到 2 —— 既拦住浪费，又不惩罚「第一次探索性调用」。
        """
        if not args:
            return None

        target = ToolEvent(call_id="", tool=tool, args=args).fingerprint
        events = self.tool_events
        for pos in range(len(events) - 1, -1, -1):
            ev = events[pos]
            if ev.fingerprint != target:
                continue
            if ev.ok:
                return None       # 最近一次同调用是成功的 → 不算「撞墙」
            # 自动 stale_content 在用户/模型重新 read_file 刷新缓存后不再是确定性失败
            if ev.error_kind == "stale_content" and not args.get("expect_hash"):
                p_norm = str(args.get("path") or "").replace("\\", "/").lstrip("./").lower()
                reread = any(
                    later.ok and later.tool == "read_file"
                    and str(later.args.get("path") or "").replace("\\", "/").lstrip("./").lower() == p_norm
                    for later in events[pos + 1:]
                )
                if reread:
                    return None
            # 不可重试的失败 = 确定性失败
            if ev.error_kind and ev.error_kind not in {
                "not_found", "not_a_file", "not_a_dir",
                "invalid_arguments", "timeout", "execution_error",
            }:
                return ev
            return None           # 可重试类错误，交给软熔断数次数
        return None

    # ===================================================================== #
    # 熔断判定
    # ===================================================================== #
    def should_break_repeat(self, tool: str, args: dict[str, Any]) -> bool:
        """
        重复调用熔断：同一工具 + 同一参数已经出现过 >= N 次。
        老项目叫「重复指纹熔断」，这里升级为可配置。
        """
        return self.repeat_count(tool, args) >= self.budgets.max_same_call_repeat

    def budget_violation(self) -> tuple[str, Any, Any] | None:
        return self.budgets.check(self.started_at)

    def can_extend_budget(self) -> bool:
        """是否允许继续自动预算续期（`-1` = 有进展就一直续；`0` = 禁止；兼容旧 `budget_extended=True`）。"""
        if self.budget_max_extensions == 0:
            return False
        if self.budget_extensions_used == 0 and self.budget_extended:
            return False
        if self.budget_max_extensions < 0:
            return True
        return self.budget_extensions_used < self.budget_max_extensions

    def set_todos(self, items: list[dict[str, Any]], *, max_items: int = 30) -> list[TodoItem]:
        """整体更新持久化任务清单（供 update_todo 工具调用）。"""
        out: list[TodoItem] = []
        for idx, raw in enumerate(items[:max_items], 1):
            if not isinstance(raw, dict):
                continue
            item = TodoItem.from_dict(raw, fallback_id=f"t{idx}")
            if not item.content:
                continue
            out.append(item)
        self.todos = out
        return out

    def append_progress_note(self, note: str, *, max_notes: int = 20) -> bool:
        """追加一条已验证的关键进展/参数/踩坑笔记（自动去重并限长）。"""
        clean = " ".join((note or "").strip().split())[:300]
        if not clean:
            return False
        if self.progress_notes and self.progress_notes[-1] == clean:
            return False
        self.progress_notes.append(clean)
        if len(self.progress_notes) > max_notes:
            del self.progress_notes[:-max_notes]
        return True

    def has_enough_evidence(self) -> bool:
        """
        是否已满足最小证据数（C3）。

        ★ 第三批：诊断/验证任务里，**失败的执行也是证据**。
          "跑一下测试把结果告诉我"这种任务，命令退出码非 0 恰恰是它要报告的内容。
          旧实现只数成功的观测，于是这类任务永远收不了尾 ——
          模型如实汇报失败，却被驳回"你还没有实际查看过任何内容"（真实跑出来过）。
          现在按意图区分：观测型任务有执行记录就算有证据；
          修复/实现型任务仍然要求至少一次成功观测。
        """
        ok = [e for e in self.evidence_summary if e.ok]
        if self.intent in ("diagnostic", "verification") and self.command_history:
            return True
        return len(ok) >= self.budgets.min_evidence

    # ===================================================================== #
    # 执行结果（完成验证闸门）
    # ===================================================================== #
    def note_command(
        self,
        command: str,
        exit_code: int | None,
        ok: bool,
        *,
        turn: int = 0,
        stderr_tail: str = "",
    ) -> None:
        """记一次带退出码的执行。只保留最近 20 条 —— 闸门只关心最后一条。"""
        self.command_history.append(
            CommandRecord(
                command=command[:200],
                exit_code=exit_code,
                ok=ok,
                turn=turn,
                stderr_tail=(stderr_tail or "")[-400:],
            )
        )
        del self.command_history[:-20]

    @property
    def last_command(self) -> CommandRecord | None:
        return self.command_history[-1] if self.command_history else None

    def failed_verification(self) -> CommandRecord | None:
        """
        最后一次执行是失败的 → 返回那条记录；否则 None。

        ★ 只看**最后一条**，不做"曾经失败过就永久拦住"：
          改完代码重新跑、这次过了，就说明问题解决了。
          反过来，最后一条是红的，就不该有"任务完成"这个结论 ——
          哪怕中间某次是绿的（那是修复前的旧证据）。
        """
        last = self.last_command
        if last is None or last.ok:
            return None
        return last

    # ===================================================================== #
    # 计划
    # ===================================================================== #
    def set_plan(self, steps: list[PlanStep], note: str = "") -> None:
        self.plan = steps
        self.plan_note = note
        self.current_step_index = 0

    # ===================================================================== #
    # 计划步骤状态机（第二批重写：由证据决定，不由轮次决定）
    # ===================================================================== #
    def _marks(self) -> tuple[int, int, int]:
        """当前三个留痕队列的长度，用作"这一步之后产生了什么"的基线。"""
        return (len(self.evidence_summary), len(self.command_history), len(self.change_records))

    def step_check_met(self, step: PlanStep, marks: tuple[int, int, int]) -> tuple[bool, str]:
        """
        这一步的完成条件是否被 `marks` 之后产生的新证据满足？

        三种可判定的检查类型（计划里声明，默认 observation）：

            observation → 这一步开始后出现过任何**成功的观测**
                          （读文件、列目录……适合"看清楚"类步骤）
            change      → 这一步开始后发生过**文件修改**
                          （适合"改代码"类步骤）
            command_ok  → 这一步开始后有一条**退出码为 0 的命令**
                          （适合"跑测试/跑构建"类步骤）

        ★ 为什么只看 marks 之后的？
          否则第 1 步读文件留下的证据，会把第 3 步也一起判成完成。
        """
        ev_from, cmd_from, chg_from = marks
        if step.check == "command_ok":
            fresh = [c for c in self.command_history[cmd_from:] if c.ok]
            if fresh:
                return True, f"命令 `{fresh[-1].command}` 退出码 {fresh[-1].exit_code}"
            return False, ""
        if step.check == "change":
            fresh = self.change_records[chg_from:]
            if fresh:
                return True, "修改了 " + "、".join(c.path for c in fresh[:3])
            return False, ""
        # observation（默认）
        fresh = [e for e in self.evidence_summary[ev_from:] if e.ok]
        if fresh:
            return True, fresh[-1].summary
        return False, ""

    def start_current_step(self) -> None:
        """当前步从 PENDING 进入 IN_PROGRESS，并记下证据基线。"""
        step = self.current_step
        if step is not None and step.status == StepStatus.PENDING:
            step.status = StepStatus.IN_PROGRESS
            step.started_turn = self.turn
            step.marks = self._marks()

    def finish_current_step(self) -> tuple[bool, str]:
        """
        按完成条件结算当前步。返回 `(是否完成, 证据)`。

        ★ 只在条件真的满足时才推进索引 —— 条件不满足就停在原地，
          模型可以下一轮补上证据，不会出现"轮次跑了但步骤糊弄过去"。
        """
        step = self.current_step
        if step is None:
            return False, ""
        ok, evidence = self.step_check_met(step, step.marks)
        if ok:
            step.status = StepStatus.DONE
            step.evidence = evidence
            step.ended_turn = self.turn
            self.current_step_index += 1
            return True, evidence
        return False, ""

    def fail_current_step(self, reason: str) -> None:
        """当前步标记失败。**不推进索引** —— 失败要停在原地让人看见。"""
        step = self.current_step
        if step is not None and step.status not in (StepStatus.DONE, StepStatus.FAILED):
            step.status = StepStatus.FAILED
            step.evidence = reason[:300]
            step.ended_turn = self.turn

    def block_current_step(self, reason: str) -> None:
        """当前步被外部条件挡住（例如命中禁止修改的路径）。"""
        step = self.current_step
        if step is not None and step.status not in (StepStatus.DONE, StepStatus.BLOCKED):
            step.status = StepStatus.BLOCKED
            step.evidence = reason[:300]
            step.ended_turn = self.turn

    def reconcile_plan(self) -> list[PlanStep]:
        """
        收尾前用「步骤自己开始后积累的证据」再结算一次。

        ★ 只处理 IN_PROGRESS 的步骤：PENDING 的步骤说明从没开工，
          不能因为任务要结束了就给它打个勾（旧实现正是这么伪造进度的）。
        ★ 返回仍未满足完成条件的步骤 —— 调用方必须把它如实呈现给用户。
        """
        for step in self.plan:
            if step.status != StepStatus.IN_PROGRESS:
                continue
            ok, evidence = self.step_check_met(step, step.marks)
            if ok:
                step.status = StepStatus.DONE
                step.evidence = evidence
                step.ended_turn = self.turn
        return self.incomplete_steps()

    def incomplete_steps(self) -> list[PlanStep]:
        return [s for s in self.plan if s.status not in (StepStatus.DONE, StepStatus.SKIPPED)]

    @property
    def current_step(self) -> PlanStep | None:
        if 0 <= self.current_step_index < len(self.plan):
            return self.plan[self.current_step_index]
        return None

    # ===================================================================== #
    # 收尾
    # ===================================================================== #
    def finish(self, status: TaskStatus, answer: str = "", reason: str = "") -> None:
        self.status = status
        self.final_answer = answer
        self.end_reason = reason
        self.ended_at = time.time()
        self.pending_approval = None

    @property
    def elapsed_s(self) -> float:
        return (self.ended_at or time.time()) - self.started_at

    # ===================================================================== #
    # 快照
    # ===================================================================== #
    def to_dict(self) -> dict[str, Any]:
        """
        全量序列化。用途：
          · STATE_SNAPSHOT 事件（前端重连后同步）
          · 调试页「当前状态」面板
          · 测试断言
        """
        return {
            "task_id": self.task_id,
            "goal": self.goal,
            "workspace": self.workspace,
            "model": self.model,
            "status": self.status.value,
            "started_at": self.started_at,
            "elapsed_s": round(self.elapsed_s, 2),
            "end_reason": self.end_reason,
            "turn": self.turn,
            "plan": [s.to_dict() for s in self.plan],
            "plan_note": self.plan_note,
            "current_step_index": self.current_step_index,
            "tool_events": [e.to_dict() for e in self.tool_events],
            "evidence_summary": [e.to_dict() for e in self.evidence_summary],
            "command_history": [c.to_dict() for c in self.command_history],
            "verification_retries": self.verification_retries,
            "allowed_paths": self.allowed_paths,
            "forbidden_paths": self.forbidden_paths,
            "audit": self.audit,
            "intent": self.intent,
            "intent_confidence": self.intent_confidence,
            "intent_reasons": self.intent_reasons,
            "constraints": self.constraints,
            "risks": self.risks,
            "evidence": self.evidence,
            "risk_review_retries": self.risk_review_retries,
            "risk_reviews": self.risk_reviews,
            "scope_conflicts": self.scope_conflicts,
            "read_cache": self.read_cache,
            "cache_notes": self.cache_notes,
            "read_index": self.read_index,
            "rag_index": self.rag_index,
            "rag_hits": self.rag_hits,
            "rag_used": self.rag_used,
            "rag_context_chars": len(self.rag_context_block),
            "rag_queries": self.rag_queries[-10:],
            "history_persist_errors": self.history_persist_errors,
            "graph_trace": self.graph_trace,
            "engine": self.engine,
            "session_mode": self.session_mode,
            "compaction_log": self.compaction_log[-10:],
            "budget_extended": self.budget_extended,
            "budget_extensions_used": self.budget_extensions_used,
            "budget_max_extensions": self.budget_max_extensions,
            "budget_reason": self.budget_reason,
            "context_last": self.context_last,
            "context_peak_chars": self.context_peak_chars,
            "read_reuse_hits": self.read_reuse_hits,
            # 对比表 #4：token 用量（精确值，来自 provider usage）
            "llm_calls": self.llm_calls,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "reasoning_tokens": self.reasoning_tokens,
            "reflect_reloop": {
                "streak": self.reflect_streak,
                "recoveries": self.reflect_recoveries,
                "last_fingerprint": self.reflect_last_fingerprint,
            },
            "reflections": self.reflections,
            "pending_approval": self.pending_approval.to_dict() if self.pending_approval else None,
            "approval_history": [a.to_dict() for a in self.approval_history],
            "change_records": [c.to_dict() for c in self.change_records],
            "todos": [t.to_dict() for t in self.todos],
            "progress_notes": list(self.progress_notes),
            "steering_notes": list(self.steering_notes),
            "budgets": self.budgets.to_dict(),
            "consecutive_errors": self.consecutive_errors,
            "final_answer": self.final_answer,
            "error": self.error,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TaskState":
        """
        从快照重建任务状态（`to_dict` 的逆操作）。

        ★ 用途：Checkpoint 跨进程续跑。以前只有写没有读，checkpoint 等于摆设。

        ★ 三条设计原则：
          ① **宽容**：字段缺失/类型不符一律退回默认值 —— 旧快照必须能读，
             不能因为版本多了个字段就整条恢复链断掉；
          ② **不还原派生值**：`elapsed_s` 由 started_at 实时算，
             `rag_context_block` 是注入内容的原文（只保留统计），
             `baseline_files` 体量大，单独由 checkpoint 的 baseline 恢复；
          ③ **不谎报终态**：`ended_at` 归零、`status` 由调用方设定
             （恢复中的任务不能带着上次的 done/failed 上场）。
        """
        st = cls(
            task_id=str(data.get("task_id") or "") or f"task_{uuid.uuid4().hex[:8]}",
            goal=str(data.get("goal") or ""),
            workspace=str(data.get("workspace") or ""),
            model=str(data.get("model") or ""),
            status=_as_enum(TaskStatus, data.get("status"), TaskStatus.CREATED),
            started_at=_as_float(data.get("started_at"), time.time()),
            ended_at=0.0,
            end_reason="",
            turn=_as_int(data.get("turn")),
            plan_note=str(data.get("plan_note") or ""),
            current_step_index=_as_int(data.get("current_step_index")),
            verification_retries=_as_int(data.get("verification_retries")),
            allowed_paths=[str(x) for x in (data.get("allowed_paths") or [])] or ["."],
            forbidden_paths=[str(x) for x in (data.get("forbidden_paths") or [])],
            intent=str(data.get("intent") or "unknown"),
            intent_confidence=str(data.get("intent_confidence") or "unknown"),
            intent_reasons=[str(x) for x in (data.get("intent_reasons") or [])],
            constraints={k: bool(v) for k, v in (data.get("constraints") or {}).items()
                         if isinstance(k, str)},
            risk_review_retries=_as_int(data.get("risk_review_retries")),
            history_persist_errors=_as_int(data.get("history_persist_errors")),
            graph_trace=[str(x) for x in (data.get("graph_trace") or [])],
            engine=str(data.get("engine") or "loop"),
            session_mode=str(data.get("session_mode") or "workspace-write"),
            budget_extended=bool(data.get("budget_extended", False)),
            budget_extensions_used=_as_int(
                data.get("budget_extensions_used"),
                1 if data.get("budget_extended") else 0,
            ),
            budget_max_extensions=_as_int(data.get("budget_max_extensions"), -1),
            budget_reason=str(data.get("budget_reason") or ""),
            context_peak_chars=_as_int(data.get("context_peak_chars")),
            read_reuse_hits=_as_int(data.get("read_reuse_hits")),
            # 对比表 #4：续跑时沿用已用掉的 token（不是"重新领一份"）
            llm_calls=_as_int(data.get("llm_calls")),
            prompt_tokens=_as_int(data.get("prompt_tokens")),
            completion_tokens=_as_int(data.get("completion_tokens")),
            reasoning_tokens=_as_int(data.get("reasoning_tokens")),
            consecutive_errors=_as_int(data.get("consecutive_errors")),
            final_answer=str(data.get("final_answer") or ""),
            error=data.get("error") if isinstance(data.get("error"), dict) else None,
        )
        st.plan = [PlanStep.from_dict(x) for x in _as_dict_list(data.get("plan"))]
        st.tool_events = [ToolEvent.from_dict(x) for x in _as_dict_list(data.get("tool_events"))]
        st.evidence_summary = [Evidence.from_dict(x)
                               for x in _as_dict_list(data.get("evidence_summary"))]
        st.command_history = [CommandRecord.from_dict(x)
                              for x in _as_dict_list(data.get("command_history"))]
        st.change_records = [ChangeRecord.from_dict(x)
                             for x in _as_dict_list(data.get("change_records"))]
        st.approval_history = [ApprovalRecord.from_dict(x)
                               for x in _as_dict_list(data.get("approval_history"))]
        pending = data.get("pending_approval")
        st.pending_approval = PendingApproval.from_dict(pending) if isinstance(pending, dict) else None
        st.budgets = Budgets.from_dict(data.get("budgets") or {})
        # 纯 JSON 容器：只做类型守卫，不重建对象
        st.audit = _as_dict(data.get("audit"))
        st.evidence = _as_dict(data.get("evidence"))
        st.read_cache = _as_dict(data.get("read_cache"))
        st.context_last = _as_dict(data.get("context_last"))
        st.rag_index = _as_dict(data.get("rag_index"))
        st.read_index = _as_dict_list(data.get("read_index"))
        st.rag_hits = _as_dict_list(data.get("rag_hits"))
        st.rag_queries = _as_dict_list(data.get("rag_queries"))
        st.risks = _as_dict_list(data.get("risks"))
        st.risk_reviews = _as_dict_list(data.get("risk_reviews"))
        st.scope_conflicts = _as_dict_list(data.get("scope_conflicts"))
        st.compaction_log = _as_dict_list(data.get("compaction_log"))
        st.reflections = _as_dict_list(data.get("reflections"))
        st.cache_notes = [str(x) for x in (data.get("cache_notes") or [])]
        st.rag_used = [str(x) for x in (data.get("rag_used") or [])]
        st.todos = [
            TodoItem.from_dict(x, fallback_id=f"t{i}")
            for i, x in enumerate(_as_dict_list(data.get("todos")), 1)
            if str(x.get("content") or "").strip()
        ]
        st.progress_notes = [str(x) for x in (data.get("progress_notes") or []) if str(x).strip()]
        raw_steers = data.get("steering_notes") or []
        st.steering_notes = [
            dict(x) if isinstance(x, dict) else {"id": "", "text": str(x), "turn": 0, "ts": 0.0}
            for x in raw_steers
            if (isinstance(x, dict) and str(x.get("text") or "").strip()) or (isinstance(x, str) and x.strip())
        ]
        reloop = data.get("reflect_reloop")
        if isinstance(reloop, dict):
            st.reflect_streak = int(reloop.get("streak") or 0)
            st.reflect_recoveries = int(reloop.get("recoveries") or 0)
            st.reflect_last_fingerprint = str(reloop.get("last_fingerprint") or "")
        return st
