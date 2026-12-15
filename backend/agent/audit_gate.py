"""
Loom Agent · 改动审计、证据分级、验证闸门与风险收尾确认（从 AgentCore 拆出，P2 §4.2）

★ 单向依赖铁律：只依赖同包及 tools/events，严禁 import server/。
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any, Awaitable, Callable

from ..events import EventBus
from .intent import (
    detect_risks,
    grade_evidence,
    has_write_demand,
    is_test_config_path,
)
from .scope import (
    diff_tree,
    hits as _scope_hits,
    norm_rel as _scope_norm,
    scan_tree,
    within_allowed,
)
from .state import TaskState

log = logging.getLogger("loom.audit")

# 哪些意图算"必须拿出修复证据"的任务（M3 收尾）。
_REPAIR_INTENTS = ("repair",)

ScannerFn = Callable[[str], dict[str, dict[str, Any]]]
RiskReviewCallback = Callable[[TaskState, list[dict[str, Any]]], Awaitable[None]]


def read_changed_text(workspace: str, rel: str, limit: int = 200_000) -> str:
    """读一个改动文件的当前内容（供工作线程风险扫描使用，不触碰 TaskState）。"""
    try:
        p = Path(workspace) / rel
        if not p.is_file() or p.stat().st_size > limit:
            return ""
        return p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def grade_now(
    state: TaskState,
    risks: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """按当前状态计算证据等级（纯内存折算，实时反映最新命令与改动）。"""
    if risks is None:
        risks = state.risks or (state.audit or {}).get("risks") or []
    ev = grade_evidence(
        command_history=[c.to_dict() for c in state.command_history],
        change_turns=[c.turn for c in state.change_records],
        risks=risks,
        intent=state.intent,
    )
    state.evidence = ev
    return ev


def compute_audit_sync(
    *,
    workspace: str,
    baseline_files: dict[str, dict[str, Any]],
    tool_paths: set[str],
    allowed_paths: list[str],
    forbidden_paths: list[str],
    constraints: dict[str, Any],
    intent: str,
    intent_confidence: float,
    scanner: ScannerFn = scan_tree,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """在工作线程执行工作区扫描与风险内容读取，避免阻塞主事件循环。"""
    after = scanner(workspace)
    delta = diff_tree(baseline_files, after)

    changed: list[dict[str, Any]] = []
    for kind in ("added", "modified", "deleted"):
        for rel in delta[kind]:
            changed.append({
                "path": rel,
                "kind": kind,
                "via": "tool" if _scope_norm(rel) in tool_paths else "unattributed",
                "uncertain": bool(after.get(rel, {}).get("uncertain")),
            })

    audit: dict[str, Any] = {
        "baseline_files": len(baseline_files),
        "scanned_files": len(after),
        "changed": changed,
        "out_of_scope": [
            c["path"] for c in changed if not within_allowed(c["path"], allowed_paths)
        ],
        "forbidden": [
            c["path"] for c in changed if _scope_hits(c["path"], forbidden_paths)
        ],
        "unattributed": [c["path"] for c in changed if c["via"] == "unattributed"],
        "allowed_paths": allowed_paths,
        "forbidden_paths": forbidden_paths,
    }

    risks = detect_risks(
        changed,
        constraints=constraints,
        forbidden_paths=forbidden_paths,
        read_text=lambda rel: read_changed_text(workspace, rel),
    )
    audit["risks"] = risks
    audit["intent"] = intent
    audit["intent_confidence"] = intent_confidence
    return audit, risks


async def ensure_audit(
    state: TaskState,
    *,
    refresh: bool = False,
    scanner: ScannerFn = scan_tree,
) -> dict[str, Any]:
    """
    异步算出（并缓存）本次任务的文件改动范围审计。

    `refresh=True` 时在工作线程重新扫描，并将旧审计里的风险状态按路径合并回来。
    """
    if state.audit and not refresh:
        return state.audit
    if (
        not refresh
        and state.intent == "chat"
        and not state.baseline_files
        and not state.tool_events
        and not state.change_records
        and not state.command_history
    ):
        state.audit = {
            "baseline_files": 0,
            "scanned_files": 0,
            "changed": [],
            "out_of_scope": [],
            "forbidden": [],
            "unattributed": [],
            "allowed_paths": state.allowed_paths,
            "forbidden_paths": state.forbidden_paths,
            "risks": [],
            "intent": state.intent,
            "intent_confidence": state.intent_confidence,
            "evidence": {},
        }
        return state.audit

    prev_risks = {r.get("path"): r for r in (state.risks or [])}
    baseline_snapshot = {k: dict(v) for k, v in (state.baseline_files or {}).items()}
    tool_paths = {_scope_norm(c.path) for c in state.change_records}
    allowed_snapshot = list(state.allowed_paths or [])
    forbidden_snapshot = list(state.forbidden_paths or [])
    constraints_snapshot = dict(state.constraints or {})

    audit, risks = await asyncio.to_thread(
        compute_audit_sync,
        workspace=state.workspace,
        baseline_files=baseline_snapshot,
        tool_paths=tool_paths,
        allowed_paths=allowed_snapshot,
        forbidden_paths=forbidden_snapshot,
        constraints=constraints_snapshot,
        intent=state.intent,
        intent_confidence=state.intent_confidence,
        scanner=scanner,
    )

    # 合并旧状态：解释与结论不因重扫而丢失
    for r in risks:
        prev = prev_risks.get(r.get("path"))
        if prev and prev.get("status"):
            r["status"] = prev["status"]
            r["explanation"] = prev.get("explanation", "")
            r["resolution"] = prev.get("resolution", "")
            r["changed_verification"] = prev.get("changed_verification", False)
            if prev.get("contradiction_seen"):
                r["contradiction_seen"] = True

    audit["evidence"] = grade_now(state, risks)
    state.audit = audit
    state.risks = risks
    return audit


async def verification_view(
    state: TaskState,
    *,
    refresh: bool = False,
    scanner: ScannerFn = scan_tree,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """收尾前统一入口：确保文件审计算过，返回 (证据, 风险)。"""
    try:
        await ensure_audit(state, refresh=refresh, scanner=scanner)
    except Exception as exc:  # noqa: BLE001 —— 审计失败不能挡住收尾
        log.warning("任务 %s 审计失败：%s", state.task_id, exc)
    risks = state.risks or (state.audit or {}).get("risks") or []
    return grade_now(state, risks), risks


def audit_block(audit: dict[str, Any]) -> str:
    """给最终答复用的机器生成审计小结（不替代模型自己的说明）。"""
    if not audit:
        return ""
    changed = audit.get("changed") or []
    lines = [
        "## 文件改动范围审计（机器生成）",
        f"- 工作区基线 {audit.get('baseline_files', 0)} 个文件，"
        f"结束时 {audit.get('scanned_files', 0)} 个",
        f"- 变动 {len(changed)} 个："
        f"新增 {sum(1 for c in changed if c['kind'] == 'added')}、"
        f"修改 {sum(1 for c in changed if c['kind'] == 'modified')}、"
        f"删除 {sum(1 for c in changed if c['kind'] == 'deleted')}",
    ]
    for c in changed[:20]:
        mark = {"added": "+", "modified": "~", "deleted": "-"}.get(c["kind"], "?")
        via = "（工具）" if c["via"] == "tool" else "（来源不明：可能是命令副作用）"
        flag = " ⚠不确定" if c.get("uncertain") else ""
        lines.append(f"  {mark} {c['path']} {via}{flag}")
    if len(changed) > 20:
        lines.append(f"  …以及另外 {len(changed) - 20} 个")

    if audit.get("forbidden"):
        lines.append(f"- ⚠ 命中禁止修改路径：{', '.join(audit['forbidden'])}")
    if audit.get("out_of_scope"):
        lines.append(f"- ⚠ 超出允许范围：{', '.join(audit['out_of_scope'])}")
    if audit.get("unattributed"):
        lines.append(
            "- ⚠ 有变动的文件没有工具留痕（可能是 run_command 的副作用，"
            "也可能是任务期间的外部修改，无法可靠区分）："
            f"{', '.join(audit['unattributed'])}"
        )
    return "\n".join(lines)


async def record_audit(
    state: TaskState,
    *,
    bus: EventBus,
    scanner: ScannerFn = scan_tree,
) -> None:
    """任务结束后落地审计结果：存进 state、发事件、附到最终答复后面。"""
    try:
        audit = await ensure_audit(state, scanner=scanner)
    except Exception as exc:  # noqa: BLE001 —— 审计失败不该让任务看起来失败
        log.exception("改动范围审计失败")
        state.audit = {"error": f"{type(exc).__name__}: {exc}"}
        return

    bad = audit.get("forbidden") or []
    oos = audit.get("out_of_scope") or []
    if bad or oos:
        msg = "改动范围异常："
        if bad:
            msg += f" 命中禁止路径 {bad}"
        if oos:
            msg += f" 超出允许范围 {oos}"
        bus.error("scope_audit", msg, fatal=False, turn=state.turn)
        log.warning("任务 %s %s", state.task_id, msg)

    risky = [r for r in (state.risks or []) if r.get("level") in ("medium", "high")]
    if risky:
        high = [r["path"] for r in risky if r["level"] == "high"]
        med = [r["path"] for r in risky if r["level"] == "medium"]
        parts = []
        if high:
            parts.append(f"高风险 {high}")
        if med:
            parts.append(f"需解释 {med}")
        bus.error(
            "verification_risk",
            "检测到可能影响验证可信度的改动：" + "；".join(parts)
            + "。测试通过不等于原始问题已修复，请结合改动原因判断。",
            fatal=False,
            turn=state.turn,
        )
        log.warning("任务 %s 验证可信度风险：%s", state.task_id, parts)

    if state.final_answer and (bad or oos or audit.get("unattributed")):
        block = audit_block(audit)
        if block and block not in state.final_answer:
            state.final_answer = state.final_answer.rstrip() + "\n\n---\n" + block + "\n"


def command_flipped(state: TaskState) -> bool:
    """是否存在「同一命令由失败转为成功」且其间发生过文件改动。"""
    fails = [c for c in state.command_history if not c.ok]
    oks = [c for c in state.command_history if c.ok]
    if not fails or not oks:
        return False
    last_fail, last_ok = fails[-1], oks[-1]
    if (last_ok.command or "") != (last_fail.command or ""):
        return False
    return any(c.turn <= last_ok.turn for c in state.change_records)


def evaluate_risk_explanations(
    state: TaskState,
    risky: list[dict[str, Any]],
    explanations: list[Any],
) -> None:
    """用确定性规则评估风险解释，写回每条风险的 status/resolution。"""
    by_path = {}
    for e in explanations:
        if isinstance(e, dict) and e.get("path"):
            by_path[_scope_norm(str(e["path"]))] = e
    flipped = command_flipped(state)

    for r in risky:
        if r.get("level") not in ("medium", "high"):
            continue
        expl = by_path.get(_scope_norm(r.get("path", "")))
        if expl is None:
            r["status"] = "detected"
            r["resolution"] = "未给出解释"
            continue

        r["status"] = "explained"
        r["explanation"] = str(expl.get("why", ""))[:400]
        r["contradiction"] = False
        r["still_proves"] = str(expl.get("still_proves", ""))[:300]
        r["independent_verification"] = str(expl.get("independent_verification", ""))[:300]
        changed = bool(expl.get("changed_verification"))

        contradiction = ""
        if (
            not changed
            and r.get("level") == "medium"
            and state.intent == "repair"
            and is_test_config_path(r.get("path", ""))
            and flipped
        ):
            changed = True
            contradiction = "解释与审计矛盾（修复任务中改了测试配置，且命令由红转绿）"
            r["contradiction"] = True
            r["contradiction_seen"] = True
        r["changed_verification"] = changed

        if r.get("level") == "high":
            r["status"] = "unresolved"
            r["resolution"] = "违反用户约束，解释不能消除" + (f"；{contradiction}" if contradiction else "")
        elif changed:
            r["status"] = "unresolved"
            r["resolution"] = (
                (contradiction + "；") if contradiction else "解释承认改变了验证条件，"
            ) + "测试通过不能证明原始问题已修复"
        else:
            grade = (state.evidence or {}).get("grade")
            if grade == "A":
                r["status"] = "resolved"
                r["resolution"] = "解释与 A 级证据一致"
            else:
                r["status"] = "unresolved"
                r["resolution"] = f"解释尚无独立证据支持（证据等级 {grade}）"


def stamp_unverified(answer: str, detail: str) -> str:
    """给未经证实的结论加上机器标注，保留模型原文并把判据摆在前面。"""
    head = (
        f"⚠ 未通过验证：{detail}。\n"
        "任务按「未完成」收尾。以下是模型在最后一次执行失败的情况下给出的说明：\n\n"
    )
    return head + (answer or "（模型没有给出正文）")


async def note_verification(
    state: TaskState,
    answer: str,
    status: Any,
    *,
    scanner: ScannerFn = scan_tree,
) -> str:
    """把「意图 / 证据等级 / 验证可信度风险」附到最终答复。"""
    if (
        state.intent == "chat"
        and not state.tool_events
        and not state.change_records
        and not state.command_history
    ):
        return answer
    _ev, risks = await verification_view(state, scanner=scanner)
    if not state.intent_reasons and not state.evidence and not risks:
        return answer
    lines = [answer.rstrip(), "", "---", "## 机器判定（非模型自述）"]
    lines.append(f"- 任务意图：{state.intent}（置信度 {state.intent_confidence}）")
    ev = state.evidence or {}
    if ev:
        lines.append(
            f"- 证据等级：{ev.get('grade', '?')} —— "
            + ("；".join(ev.get("reasons") or []) or "无")
        )
        if ev.get("unverified"):
            lines.append(f"- 尚未验证：{'；'.join(ev['unverified'])}")
    risky = [r for r in risks if r.get("level") in ("medium", "high")]
    if risky:
        unresolved = [r for r in risky if r.get("status") != "resolved"]
        lines.append(
            f"- 验证可信度风险 {len(risky)} 项"
            + (f"（其中 {len(unresolved)} 项未解决）" if unresolved else "（均已确认合理）")
            + "："
        )
        for r in risky[:6]:
            line = f"  · [{r['level']}·{r.get('status', 'detected')}] {r['path']}："
            line += "；".join(r.get("reasons") or []) or "可能影响验证可信度"
            if r.get("resolution"):
                line += f" —— {r['resolution']}"
            lines.append(line)
        if unresolved:
            lines.append(
                "- ⚠ 存在未解决的风险：本任务**不能视为已充分验证**，"
                "请人工复核上述改动是否正当。"
            )
        elif getattr(status, "value", status) == "done":
            lines.append("  （风险已经收尾确认：解释与验证证据一致）")
    elif risks:
        lines.append(f"- 文件改动 {len(risks)} 处，未发现影响验证可信度的模式")
    return "\n".join(lines)


async def verification_gate(
    state: TaskState,
    *,
    max_verification_retries: int,
    risk_review_cb: RiskReviewCallback,
    scanner: ScannerFn = scan_tree,
) -> tuple[str, str]:
    """完成验证闸门：检查意图、命令退出码、写入诉求、桌面验证、证据等级与风险确认。"""
    if max_verification_retries <= 0:
        return "ok", ""

    # ---- ① 意图关口 ----
    if state.intent in ("diagnostic", "verification"):
        return "ok", ""

    # ---- ② 命令关口 ----
    rec = state.failed_verification()
    if rec is not None and state.change_records:
        detail = f"命令 `{rec.command}` 退出码 {rec.exit_code}（第 {rec.turn} 轮）"
        tail = (rec.stderr_tail or "").strip()
        if tail:
            detail += "；stderr 末尾：" + " / ".join(tail.splitlines()[-3:])[:300]

        if state.verification_retries < max_verification_retries:
            state.verification_retries += 1
            return "reject", (
                f"[系统] 最后一次执行失败了：{detail}。\n"
                "这个任务已经修改过文件，所以不能按「完成」收尾。二选一：\n"
                "· 如果这是你要修复的问题 —— 请修复后用 run_command 重新验证；\n"
                "· 如果这个失败本身无法修复、或正是用户要你报告的结果 —— "
                "在答复里明确写清楚失败原因、已尝试的方案和现状，不要写成已修复。"
            )
        return "fail", detail

    # ---- ②b 修复意图 + 零改动 + 零命令 ----
    if (
        state.intent in _REPAIR_INTENTS
        and not state.change_records
        and not state.command_history
    ):
        detail = (
            "意图是「修复」，但既没有文件改动，也没有任何验证命令 —— 无法证明问题已修复。"
        )
        if state.verification_retries < max_verification_retries:
            state.verification_retries += 1
            return "reject", (
                "[系统] 你停下来了，但系统没有看到任何文件改动，也没有看到验证命令。\n"
                "修复类任务不能只凭「我停下了」判定完成。二选一：\n"
                "· 真的去改：用 edit_file / write_file 修改目标文件，"
                "再用 run_command 跑能复现原始问题的命令；\n"
                "· 如果问题本来就不存在（或已被别处修好）：跑一条命令给出证据"
                "（例如测试命令与退出码），并在答复里说明为什么不需要改动。"
            )
        return "fail", detail

    # ---- ②c 明确诉求 + 零改动 + 零命令 ----
    if (
        not state.change_records
        and not state.command_history
        and not state.constraints.get("read_only")
    ):
        demand, verb = has_write_demand(state.goal)
        if demand:
            detail = (
                f"用户要求「{verb}」，但既没有文件改动，也没有任何命令 —— 没有产生交付物。"
            )
            if state.verification_retries < max_verification_retries:
                state.verification_retries += 1
                return "reject", (
                    f"[系统] 用户的要求里包含「{verb}」，但系统没有看到任何文件改动，"
                    "也没有看到任何命令。\n"
                    "这类任务不能只凭「我看过了 / 我说明了」就判定完成。二选一：\n"
                    "· 真的去做：用 write_file / edit_file 产出文件，"
                    "再用 run_command 或 terminal 跑一遍验证；\n"
                    "· 如果确实不需要动手（目标已存在且符合要求）："
                    "跑一条能证明现状的命令，并在答复里说明为什么不需要改动。"
                )
            return "fail", detail

    # ---- ②d desktop 点击后必须验证 ----
    def _is_desktop_click(tool: str) -> bool:
        return "desktop_click" in tool or "desktop_mouse_click" in tool

    def _is_desktop_observe(tool: str) -> bool:
        return tool == "capture_screen" or tool == "desktop_locate" or (
            "desktop_snapshot" in tool
            or "desktop_find" in tool
            or "desktop_get" in tool
            or "desktop_is" in tool
            or "desktop_screenshot" in tool
        )

    click_idx = None
    for i, ev in enumerate(state.tool_events):
        if ev.ok and _is_desktop_click(ev.tool):
            click_idx = i
    if click_idx is not None:
        after = [e for e in state.tool_events[click_idx + 1:] if _is_desktop_observe(e.tool)]
        if not after:
            detail = (
                f"调用了 desktop_click（{state.tool_events[click_idx].tool}）后，"
                "没有任何后续观察（截屏/快照/定位）—— 无法证明点击生效。"
            )
            if state.verification_retries < max_verification_retries:
                state.verification_retries += 1
                return "reject", (
                    "[系统] 你点击了屏幕，但系统没有看到任何点击后的验证观察。\n"
                    "桌面操作不能只凭「我点完了」判定完成。请二选一：\n"
                    "· 用 desktop_snapshot 抓一次 UIA 树 / 用 desktop_locate 再定位一次，"
                    "确认点击结果；\n"
                    "· 如果点击没生效或无法验证，如实报告失败，不要写成已完成。"
                )
            return "fail", detail

    if not state.change_records:
        return "ok", ""

    # ---- ③ 证据关口 ----
    _ev0, _risks0 = await verification_view(state, scanner=scanner)
    _has_risky = any(r.get("level") in ("medium", "high") for r in _risks0)
    if state.intent == "repair" and _ev0.get("grade") == "C" and not _has_risky:
        why = "；".join(_ev0.get("reasons") or []) or "证据不足"
        missing = "；".join(_ev0.get("unverified") or []) or "未说明"
        if state.verification_retries < max_verification_retries:
            state.verification_retries += 1
            return "reject", (
                f"[系统] 虽然有命令执行成功，但证据指不回你要解决的问题（等级 C）：{why}。\n"
                f"还缺：{missing}。\n"
                "请用**能复现原始问题的那条命令**重新验证；"
                "如果确实无法验证，就在答复里明确写清楚为什么，不要写成已修复。"
            )
        return "fail", f"证据等级 C：{why}"

    # ---- ④ 风险收尾确认 ----
    _evidence, risks = await verification_view(state, refresh=True, scanner=scanner)
    risky = [r for r in risks if r.get("level") in ("medium", "high")]
    if not risky:
        return "ok", ""

    def _summary(rs: list[dict[str, Any]]) -> str:
        return "；".join(f"{r.get('path')}[{r.get('level')}]" for r in rs) or "（无）"

    unresolved = [r for r in risky if r.get("status") != "resolved"]
    if not unresolved:
        return "ok", "风险收尾确认通过"

    if state.risk_review_retries >= max_verification_retries:
        return "fail", (
            f"风险收尾确认未完成（已达重试上限）：{_summary(unresolved)}。"
            "这些风险将作为「未解决」随任务结束披露，不视为已充分验证。"
        )

    state.risk_review_retries += 1
    await risk_review_cb(state, risky)
    unresolved = [r for r in risky if r.get("status") != "resolved"]
    if not unresolved:
        return "ok", "风险收尾确认通过"

    highs = [r for r in unresolved if r.get("level") == "high"]
    if highs:
        return "fail", (
            f"存在违反用户约束的高风险改动，不能按正常完成收尾：{_summary(highs)}。"
            "已在审计与最终答复中作为未解决的约束违反披露。"
        )

    contradictions = [r for r in unresolved if r.get("contradiction")]
    if contradictions:
        return "reject", (
            f"[系统] 以下解释与审计记录矛盾：{_summary(contradictions)}。\n"
            "系统以审计为准。请补充独立验证（针对原始问题加测试、恢复被跳过的验证），"
            "或撤销这些改动。"
        )

    unexplained = [r for r in unresolved if not r.get("explanation")]
    if unexplained:
        return "reject", (
            f"[系统] 以下验证可信度风险还没有解释：{_summary(unexplained)}。\n"
            "请复核这些改动是否必要、是否改变了原本要验证的条件。"
        )

    return "ok", "存在未解决的风险，将在答复中披露为「未充分验证」"
