"""
能力分级门禁（Capability Guard · 对齐垂直领域 capabilities.yaml 四级分类）。

设计要点
--------
1. 四档标准能力分级：
   - `verified`        : 经验证稳定能力 → 自动放行
   - `pilot`           : 试点/实验能力 → 挂起请求人工审批（可配置 `require_approval: false` 仅审计）
   - `reference_only`  : 仅参考能力，禁止无人值守执行 → 强制挂起人工审批（无审批通道则阻断）
   - `not_implemented` : 未实现/禁止能力 → 执行前硬阻断，返回替代建议
2. 配置发现（严格约束在工作区边界内，拒绝软链逃逸）：
   - 全局可选：`~/.loom/capabilities.yaml` / `.yml` / `.json`
   - 工作区级：`.loom/capabilities.yaml` / `.yml` / `.json` 与根目录 `capabilities.yaml` / `.yml`
   - 同时兼容列表式 `capabilities: [...]` 与映射式 `capabilities: {cap_id: {...}}`
3. 复用 `ApprovalManager` 的真实 `asyncio.Future` 挂起-恢复与 `args_fingerprint` 防篡改复检。
"""

from __future__ import annotations

import fnmatch
import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..tools.path_safety import PathViolation, resolve_in_workspace
from .solidworks_cap_map import CAPABILITY_ID_TOOL_HINTS, find_installed_skill_capabilities

log = logging.getLogger("loom.capability_guard")

TIER_VERIFIED = "verified"
TIER_PILOT = "pilot"
TIER_REFERENCE_ONLY = "reference_only"
TIER_NOT_IMPLEMENTED = "not_implemented"

TIER_SEVERITY: dict[str, int] = {
    TIER_VERIFIED: 0,
    TIER_PILOT: 1,
    TIER_REFERENCE_ONLY: 2,
    TIER_NOT_IMPLEMENTED: 3,
}

TIER_ALIASES: dict[str, str] = {
    "verified": TIER_VERIFIED,
    "stable": TIER_VERIFIED,
    "allow": TIER_VERIFIED,
    "pilot": TIER_PILOT,
    "experimental": TIER_PILOT,
    "beta": TIER_PILOT,
    "preview": TIER_PILOT,
    "reference_only": TIER_REFERENCE_ONLY,
    "reference": TIER_REFERENCE_ONLY,
    "manual": TIER_REFERENCE_ONLY,
    "review_only": TIER_REFERENCE_ONLY,
    "not_implemented": TIER_NOT_IMPLEMENTED,
    "unimplemented": TIER_NOT_IMPLEMENTED,
    "blocked": TIER_NOT_IMPLEMENTED,
    "forbidden": TIER_NOT_IMPLEMENTED,
    "disabled": TIER_NOT_IMPLEMENTED,
    "unsupported": TIER_NOT_IMPLEMENTED,
}

CAPABILITY_CANDIDATES: tuple[str, ...] = (
    "capabilities.yaml",
    "capabilities.yml",
    ".loom/capabilities.yaml",
    ".loom/capabilities.yml",
    ".loom/capabilities.json",
)


def normalize_tier(raw: Any, default: str = TIER_VERIFIED) -> str:
    key = str(raw or "").strip().lower().replace("-", "_").replace(" ", "_")
    return TIER_ALIASES.get(key, default)


def parse_structured_file(path: Path) -> Any:
    """加载 JSON 或 YAML 配置文件（无 PyYAML 时优雅降级为仅支持 JSON）。"""
    text = path.read_text(encoding="utf-8-sig")
    if path.suffix.lower() == ".json":
        return json.loads(text)
    try:
        import yaml  # type: ignore

        return yaml.safe_load(text)
    except ImportError:
        return json.loads(text)


def _match_pattern(pattern: str, value: str) -> bool:
    pat = (pattern or "").strip()
    if not pat or pat == "*":
        return True
    if pat.startswith("re:"):
        try:
            return bool(re.search(pat[3:], value))
        except re.error:
            return False
    return fnmatch.fnmatch(value, pat)


def _extract_target_path(args: dict[str, Any] | None) -> str:
    if not isinstance(args, dict):
        return ""
    for k in ("path", "file_path", "target", "output_path", "dest", "filename"):
        v = args.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip().replace("\\", "/")
    return ""


@dataclass
class CapabilityRule:
    id: str
    tier: str
    matchers: list[str] = field(default_factory=list)
    path_glob: str = ""
    arg_pattern: str = ""
    description: str = ""
    reason: str = ""
    fallback: str = ""
    require_approval: bool | None = None
    source: str = ""

    def matches(self, tool_name: str, args: dict[str, Any] | None = None) -> bool:
        if self.matchers:
            if not any(_match_pattern(m, tool_name) for m in self.matchers):
                return False
        if self.path_glob:
            rel = _extract_target_path(args)
            if not rel or not _match_pattern(self.path_glob, rel):
                return False
        if self.arg_pattern:
            try:
                blob = json.dumps(args or {}, ensure_ascii=False, sort_keys=True, default=str)
            except Exception:  # noqa: BLE001
                blob = str(args or "")
            try:
                if not re.search(self.arg_pattern, blob):
                    return False
            except re.error:
                return False
        return True

    def effective_action(self) -> str:
        if self.tier == TIER_NOT_IMPLEMENTED:
            return "block"
        if self.tier == TIER_REFERENCE_ONLY:
            return "require_approval"
        if self.tier == TIER_PILOT:
            if self.require_approval is False:
                return "allow"
            return "require_approval"
        return "allow"

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "tier": self.tier,
            "matchers": list(self.matchers),
            "path_glob": self.path_glob,
            "arg_pattern": self.arg_pattern,
            "description": self.description,
            "reason": self.reason,
            "fallback": self.fallback,
            "action": self.effective_action(),
            "source": self.source,
        }


def resolve_effective_tool_call(
    tool_name: str,
    args: dict[str, Any] | None,
    tool_obj: Any = None,
) -> tuple[str, dict[str, Any], str]:
    """
    网关工具解包：若当前调用经由 MCP 网关（如 mcp__solidworks__sw_call_tool），
    提取内部真实目标工具名与真实参数用于能力分级匹配。
    返回 (effective_tool, effective_args, via_gateway)。
    """
    raw_args = args if isinstance(args, dict) else {}
    target_arg = str(getattr(tool_obj, "gateway_target_arg", "") or "").strip()
    if not target_arg and (tool_name == "sw_call_tool" or tool_name.endswith("__sw_call_tool")):
        target_arg = "name"
    if target_arg:
        inner = raw_args.get(target_arg)
        if isinstance(inner, str) and inner.strip():
            nested = raw_args.get("arguments")
            eff_args = nested if isinstance(nested, dict) else raw_args
            return inner.strip(), eff_args, tool_name
    return tool_name, raw_args, ""


@dataclass
class CapabilityDecision:
    allowed: bool
    action: str  # allow | require_approval | block
    tier: str
    rule_id: str = ""
    reason: str = ""
    fallback: str = ""
    description: str = ""
    effective_tool: str = ""
    via_gateway: str = ""
    bypassed_by_mode: str = ""


def _parse_capability_entry(raw: Any, fallback_id: str, source: str) -> CapabilityRule | None:
    if not isinstance(raw, dict):
        return None
    tier_raw = raw.get("tier") or raw.get("level") or raw.get("status")
    if not tier_raw:
        return None
    tier = normalize_tier(tier_raw)
    cid = str(raw.get("id") or raw.get("name") or fallback_id).strip() or fallback_id

    matchers: list[str] = []
    for key in ("matcher", "tool", "pattern"):
        v = raw.get(key)
        if isinstance(v, str) and v.strip():
            matchers.append(v.strip())
    for key in ("matchers", "tools", "mcp_tools"):
        vals = raw.get(key)
        if isinstance(vals, list):
            for x in vals:
                if isinstance(x, str) and x.strip() and x.strip() not in matchers:
                    matchers.append(x.strip())
    if not matchers:
        hints = CAPABILITY_ID_TOOL_HINTS.get(cid)
        matchers = list(hints) if hints else [cid]

    desc = str(raw.get("description") or raw.get("label") or "").strip()
    reason = str(raw.get("reason") or raw.get("note") or "").strip()
    if not reason and isinstance(raw.get("limitations"), list):
        lims = [str(x).strip() for x in raw["limitations"] if str(x).strip()]
        if lims:
            reason = "；".join(lims[:2])[:260]

    req_appr = raw.get("require_approval")
    return CapabilityRule(
        id=cid,
        tier=tier,
        matchers=matchers,
        path_glob=str(raw.get("path_glob") or "").strip(),
        arg_pattern=str(raw.get("arg_pattern") or "").strip(),
        description=desc,
        reason=reason,
        fallback=str(raw.get("fallback") or raw.get("hint") or "").strip(),
        require_approval=bool(req_appr) if isinstance(req_appr, bool) else None,
        source=source,
    )


def load_capability_rules_from_file(path: Path, source_label: str = "") -> tuple[list[CapabilityRule], str | None]:
    if not path.is_file():
        return [], None
    try:
        data = parse_structured_file(path)
    except Exception as exc:  # noqa: BLE001
        log.warning("解析能力分级配置失败 %s：%s", path, exc)
        return [], None

    label = source_label or path.name
    default_tier: str | None = None
    raw_caps: Any = data
    if isinstance(data, dict):
        if data.get("default_tier"):
            default_tier = normalize_tier(data.get("default_tier"))
        raw_caps = data.get("capabilities")
        if raw_caps is None and any(k in data for k in ("rules", "items")):
            raw_caps = data.get("rules") or data.get("items")

    out: list[CapabilityRule] = []
    if isinstance(raw_caps, list):
        for i, item in enumerate(raw_caps, 1):
            r = _parse_capability_entry(item, f"cap_{i}", label)
            if r is not None:
                out.append(r)
    elif isinstance(raw_caps, dict):
        for k, val in raw_caps.items():
            if isinstance(val, str):
                r = _parse_capability_entry({"id": k, "tier": val, "matcher": str(k)}, str(k), label)
            else:
                r = _parse_capability_entry(val, str(k), label)
            if r is not None:
                out.append(r)
    return out, default_tier


class CapabilityGuard:
    """工作区能力分级门禁：根据 capabilities.yaml 裁决工具调用放行、人工审批或硬阻断。"""

    def __init__(
        self,
        rules: list[CapabilityRule] | None = None,
        *,
        default_tier: str = TIER_VERIFIED,
        sources: list[str] | None = None,
        enabled: bool = True,
    ) -> None:
        self.rules: list[CapabilityRule] = list(rules or [])
        self.default_tier: str = normalize_tier(default_tier, TIER_VERIFIED)
        self.sources: list[str] = list(sources or [])
        self.enabled: bool = bool(enabled)

    @property
    def active(self) -> bool:
        return self.enabled and (bool(self.rules) or self.default_tier != TIER_VERIFIED)

    def evaluate(
        self,
        tool_name: str,
        args: dict[str, Any] | None = None,
        *,
        tool_obj: Any = None,
        session_mode: str = "",
    ) -> CapabilityDecision:
        eff_tool, eff_args, via_gw = resolve_effective_tool_call(tool_name, args, tool_obj=tool_obj)
        if not self.active:
            return CapabilityDecision(
                allowed=True, action="allow", tier=TIER_VERIFIED,
                effective_tool=eff_tool, via_gateway=via_gw,
            )

        mode_norm = (session_mode or "").strip().lower()
        matched = [r for r in self.rules if r.matches(eff_tool, eff_args)]
        if via_gw:
            seen_ids = {id(r) for r in matched}
            for r in self.rules:
                if id(r) not in seen_ids and r.matches(tool_name, args):
                    matched.append(r)

        if matched:
            winner = max(matched, key=lambda r: TIER_SEVERITY.get(r.tier, 0))
            action = winner.effective_action()
            bypassed = ""
            if action == "require_approval" and mode_norm == "full-access":
                action = "allow"
                bypassed = "full-access"
            return CapabilityDecision(
                allowed=(action == "allow"),
                action=action,
                tier=winner.tier,
                rule_id=winner.id,
                reason=winner.reason or winner.description,
                fallback=winner.fallback,
                description=winner.description,
                effective_tool=eff_tool,
                via_gateway=via_gw,
                bypassed_by_mode=bypassed,
            )

        if self.default_tier == TIER_NOT_IMPLEMENTED:
            return CapabilityDecision(
                allowed=False, action="block", tier=TIER_NOT_IMPLEMENTED,
                rule_id="default_tier",
                reason="工作区默认能力分级为 not_implemented，未登记工具禁止执行",
                effective_tool=eff_tool, via_gateway=via_gw,
            )
        if self.default_tier in (TIER_PILOT, TIER_REFERENCE_ONLY):
            if mode_norm == "full-access":
                return CapabilityDecision(
                    allowed=True, action="allow", tier=self.default_tier,
                    rule_id="default_tier", effective_tool=eff_tool,
                    via_gateway=via_gw, bypassed_by_mode="full-access",
                )
            return CapabilityDecision(
                allowed=False, action="require_approval", tier=self.default_tier,
                rule_id="default_tier",
                reason=f"工具 `{eff_tool}` 未在 capabilities.yaml 中登记为 verified，按默认分级 `{self.default_tier}` 需人工确认",
                effective_tool=eff_tool, via_gateway=via_gw,
            )
        return CapabilityDecision(
            allowed=True, action="allow", tier=TIER_VERIFIED,
            effective_tool=eff_tool, via_gateway=via_gw,
        )

    def summary_dict(self) -> dict[str, Any]:
        counts = {
            TIER_VERIFIED: 0,
            TIER_PILOT: 0,
            TIER_REFERENCE_ONLY: 0,
            TIER_NOT_IMPLEMENTED: 0,
        }
        for r in self.rules:
            counts[r.tier] = counts.get(r.tier, 0) + 1
        return {
            "enabled": self.active,
            "default_tier": self.default_tier,
            "sources": list(self.sources),
            "counts": counts,
            "rules": [r.to_dict() for r in self.rules],
        }


def load_capability_guard(
    workspace: str,
    *,
    extra_rules: list[CapabilityRule] | None = None,
    include_user_global: bool = True,
    include_skill_capabilities: bool = True,
) -> CapabilityGuard:
    """按 全局(~/.loom/) + 工作区(capabilities.*) 加载能力门禁；无本地配置时自动桥接已安装的技能能力清单。"""
    rules: list[CapabilityRule] = []
    sources: list[str] = []
    default_tier = TIER_VERIFIED
    has_workspace_file = False

    if include_user_global:
        home_dir = Path.home() / ".loom"
        for name in ("capabilities.yaml", "capabilities.yml", "capabilities.json"):
            p = home_dir / name
            if p.is_file():
                loaded, dt = load_capability_rules_from_file(p, source_label=f"~/.loom/{name}")
                if loaded or dt:
                    rules.extend(loaded)
                    sources.append(f"~/.loom/{name}")
                    if dt:
                        default_tier = dt

    if workspace:
        ws_root = Path(workspace)
        for rel in CAPABILITY_CANDIDATES:
            candidate = ws_root / rel
            if not candidate.is_file():
                continue
            try:
                resolve_in_workspace(workspace, rel, must_exist=True)
            except PathViolation:
                log.warning("跳过逃逸工作区的 capabilities 配置：%s", candidate)
                continue
            loaded, dt = load_capability_rules_from_file(candidate, source_label=rel)
            if loaded or dt:
                has_workspace_file = True
                rules.extend(loaded)
                sources.append(rel)
                if dt:
                    default_tier = dt

    if include_skill_capabilities and not has_workspace_file:
        for skill_path, label in find_installed_skill_capabilities():
            loaded, _ = load_capability_rules_from_file(skill_path, source_label=label)
            if loaded:
                rules.extend(loaded)
                sources.append(label)

    if extra_rules:
        rules.extend(extra_rules)
        sources.append("runtime_override")

    return CapabilityGuard(rules, default_tier=default_tier, sources=sources, enabled=True)


async def enforce_capability_guard(
    guard: CapabilityGuard | None,
    approvals: Any,
    state: Any,
    tc: Any,
    bus: Any,
    *,
    tool_obj: Any = None,
) -> Any:
    """
    工具执行前执行能力分级门禁：
      - allow            → 返回 None，允许继续执行
      - block            → 直接阻断，写入留痕与 tool.result，返回失败 ToolResult
      - require_approval → 经 ApprovalManager 真实挂起，广播 approval.request，
                           待用户批准后复检 args_fingerprint；拒绝/超时/篡改均阻断。
    """
    if guard is None or not guard.active:
        return None
    session_mode = str(getattr(state, "session_mode", "") or "")
    decision = guard.evaluate(tc.name, tc.arguments, tool_obj=tool_obj, session_mode=session_mode)
    eff_name = decision.effective_tool or tc.name
    if decision.action == "allow":
        if decision.bypassed_by_mode:
            log.info(
                "能力分级门禁：%s 模式免审批放行 %s（规则 %s / 档位 %s%s）",
                decision.bypassed_by_mode,
                eff_name,
                decision.rule_id,
                decision.tier,
                f" via {decision.via_gateway}" if decision.via_gateway else "",
            )
        return None

    from ..tools.base import ErrorKind, ToolResult
    from .approval import args_fingerprint, build_pending, make_record
    from .state import ApprovalStatus, RiskLevel

    display_tool = f"{eff_name} (via {decision.via_gateway})" if decision.via_gateway else eff_name

    def _deny(summary: str, *, error_kind: str, hint: str = "") -> ToolResult:
        res = ToolResult.failure(
            tc.name,
            ErrorKind.PERMISSION_DENIED,
            summary,
            hint=hint or decision.fallback or "请改用已验证能力（verified），或先由工程师人工复核。",
            data={
                "capability_tier": decision.tier,
                "capability_rule": decision.rule_id,
                "effective_tool": eff_name,
                "via_gateway": decision.via_gateway,
                "action": decision.action,
            },
        )
        state.record_tool_call(
            tc.id, tc.name, tc.arguments,
            ok=False, summary=res.summary, error_kind=error_kind,
        )
        bus.tool_result(
            tc.id, tc.name, False, res.summary, error=res.error, turn=state.turn,
        )
        return res

    if decision.action == "block":
        msg = f"[能力门禁阻断 · {decision.tier}] 规则 `{decision.rule_id}` 禁止执行 `{display_tool}`"
        if decision.reason:
            msg += f"：{decision.reason}"
        return _deny(msg, error_kind="capability_blocked")

    # ---- require_approval（pilot / reference_only；非 full-access 模式）----
    if approvals is None:
        msg = (
            f"[能力门禁需人工审批 · {decision.tier}] `{display_tool}` 命中规则 `{decision.rule_id}`，"
            "但当前运行环境未启用交互审批通道，已保守拦截。"
        )
        return _deny(msg, error_kind="capability_approval_unavailable")

    _, eff_args, _ = resolve_effective_tool_call(tc.name, tc.arguments, tool_obj=tool_obj)
    target = _extract_target_path(eff_args) or _extract_target_path(tc.arguments) or display_tool
    risk = getattr(tool_obj, "risk", None)
    if not isinstance(risk, RiskLevel):
        risk = RiskLevel.EXEC if decision.tier == TIER_REFERENCE_ONLY else RiskLevel.WRITE

    impact_parts = [f"能力分级：{decision.tier}（规则 {decision.rule_id}）"]
    if decision.via_gateway:
        impact_parts.append(f"经由网关：{decision.via_gateway} → {eff_name}")
    if decision.reason:
        impact_parts.append(decision.reason)
    if decision.fallback:
        impact_parts.append(f"建议替代：{decision.fallback}")
    try:
        preview = json.dumps(eff_args or tc.arguments or {}, ensure_ascii=False, indent=2, default=str)[:800]
    except Exception:  # noqa: BLE001
        preview = str(eff_args or tc.arguments or "")[:800]

    pending = build_pending(
        tool=eff_name,
        args=dict(tc.arguments or {}),
        risk=risk,
        action=f"能力分级门禁 · {decision.tier}",
        target=target,
        impact="；".join(impact_parts),
        preview=preview,
        turn=state.turn,
    )
    # args_hash 绑定外层完整调用，防止审批期间篡改网关目标或参数
    pending.args_hash = args_fingerprint(tc.name, dict(tc.arguments or {}))
    state.pending_approval = pending
    bus.approval_request(
        {
            **pending.to_dict(),
            "capability_tier": decision.tier,
            "capability_rule": decision.rule_id,
            "effective_tool": eff_name,
            "via_gateway": decision.via_gateway,
        },
        turn=state.turn,
    )
    try:
        verdict = await approvals.request(pending)
    finally:
        if getattr(state, "pending_approval", None) is pending:
            state.pending_approval = None

    state.approval_history.append(make_record(pending, verdict))
    if verdict.status == ApprovalStatus.EXPIRED:
        bus.approval_expired(verdict.to_dict(), turn=state.turn)
    bus.approval_decision(verdict.to_dict(), turn=state.turn)

    if not verdict.approved:
        tag = "审批超时" if verdict.status == ApprovalStatus.EXPIRED else "用户拒绝审批"
        detail = f"[能力门禁 · {tag}] `{display_tool}`（{decision.tier} / {decision.rule_id}）未获批准"
        if verdict.reason:
            detail += f"：{verdict.reason}"
        err_kind = (
            "capability_approval_expired"
            if verdict.status == ApprovalStatus.EXPIRED
            else "capability_approval_denied"
        )
        return _deny(detail, error_kind=err_kind)

    # 防篡改复检：批准前后参数指纹必须完全一致
    current_hash = args_fingerprint(tc.name, dict(tc.arguments or {}))
    if current_hash != pending.args_hash:
        return _deny(
            f"[能力门禁 · 指纹校验失败] `{tc.name}` 参数在审批期间发生变化，已拒绝执行",
            error_kind="capability_fingerprint_mismatch",
        )
    return None
