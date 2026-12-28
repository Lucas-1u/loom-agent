"""
CAD 语义级确定性验证器（cad_model_health）。

直接核验 SolidWorks 真实模型语义（支持在线只读 MCP 探测 + 离线 review_report.json 双源）：
1. 量纲与体积防呆（mm ↔ m 1000x 熔断、零/负体积拦截、可选目标质量 ±% 校核）
2. 特征树健康与重建状态（rebuild_ok=False、特征报错/警告定位到具体特征名）
3. 草图约束质量（欠定义/过定义、悬空草图、禁止用 Fix 关系凑数）
4. 装配体干涉检查（interference_count > 0 定位碰撞零件对与干涉体积 mm³）

★ 绝对只读原则：在线探测仅调用 read-only 接口，且绝不自动冷启动未打开的 SolidWorks。
"""

from __future__ import annotations

import json
import math
import time
from pathlib import Path
from typing import Any

from .domain_verifier import VerifierOutcome, VerifierSpec, _match_workspace_files

# SolidWorks swConstrainedStatus_e
SKETCH_FULLY_DEFINED = 3
SKETCH_OVER_DEFINED = 4
SKETCH_NO_SOLUTION = 5
SKETCH_INVALID_SOLUTION = 6

SW_MODELING_WRITE_PREFIXES = (
    "solidworks_sketch",
    "solidworks_extrude",
    "solidworks_revolve",
    "solidworks_fillet",
    "solidworks_chamfer",
    "solidworks_shell",
    "solidworks_pattern",
    "solidworks_mirror",
    "solidworks_create_",
    "solidworks_add_",
    "solidworks_update_dimension",
    "solidworks_delete_feature",
    "solidworks_build_",
    "solidworks_replace_component",
    "design_spec_build",
)


def _as_float(v: Any) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def _extract_size_mm(payload: dict[str, Any]) -> list[float] | None:
    for key in ("size_mm", "bbox_mm", "extents_mm"):
        val = payload.get(key)
        if isinstance(val, (list, tuple)) and len(val) >= 3:
            nums = [_as_float(x) for x in val[:3]]
            if all(n is not None for n in nums):
                return [float(n) for n in nums]  # type: ignore[arg-type]
    # 兼容嵌套 bounding_box / geometry 字段
    for nest in ("bounding_box", "exact_bounding_box", "geometry"):
        sub = payload.get(nest)
        if isinstance(sub, dict):
            found = _extract_size_mm(sub)
            if found is not None:
                return found
    return None


def evaluate_cad_snapshot(
    snapshot: dict[str, Any],
    *,
    spec: VerifierSpec,
    source_label: str = "cad_model",
) -> tuple[bool, list[str], list[str], dict[str, Any]]:
    """
    对单个 CAD 模型体检快照（来自在线 MCP 或 review_report.json）做确定性 4 维裁决。
    返回 (ok, failures, warnings, metrics)。
    """
    failures: list[str] = []
    warnings: list[str] = []
    metrics: dict[str, Any] = {"source": source_label}

    # ---- 维度 1：重建状态与特征树报错 ----
    if snapshot.get("rebuild_ok") is False:
        failures.append(f"[{source_label}] ForceRebuild3 重建失败，模型存在未解算特征")
    eval_block = snapshot.get("evaluation") if isinstance(snapshot.get("evaluation"), dict) else {}
    if str(eval_block.get("status") or "").lower() == "fail":
        reasons = eval_block.get("reasons") or eval_block.get("errors") or []
        msg = "；".join(str(x) for x in reasons[:4]) if isinstance(reasons, list) and reasons else "自审查评估状态为 fail"
        failures.append(f"[{source_label}] 模型自审查未通过：{msg}")

    summary = snapshot.get("summary") if isinstance(snapshot.get("summary"), dict) else {}
    feat_errors = (
        snapshot.get("feature_errors")
        or summary.get("feature_errors")
        or snapshot.get("failed_features")
        or []
    )
    if isinstance(feat_errors, list) and feat_errors:
        names: list[str] = []
        for fe in feat_errors[:6]:
            if isinstance(fe, dict):
                fname = str(fe.get("name") or fe.get("feature") or "?")
                ferr = str(fe.get("error") or fe.get("message") or fe.get("status") or "error")
                names.append(f"{fname}({ferr})")
            else:
                names.append(str(fe))
        failures.append(f"[{source_label}] 特征树存在 {len(feat_errors)} 处报错特征：{', '.join(names)}")
        metrics["feature_error_count"] = len(feat_errors)
    else:
        metrics["feature_error_count"] = 0

    # ---- 维度 2：量纲防呆（mm ↔ m 1000x）+ 体积 + 可选目标质量 ----
    size_mm = _extract_size_mm(snapshot)
    if size_mm is not None:
        metrics["bbox_mm"] = [round(x, 3) for x in size_mm]
        max_dim = max(size_mm)
        if max_dim <= 0.0:
            failures.append(f"[{source_label}] 包围盒退化为零尺寸（{size_mm} mm），模型为空实体")
        else:
            max_limit = spec.max_mm if spec.max_mm > 0 else 5000.0
            if max_dim > max_limit:
                hint_unit = "（疑似将 mm 误传为 m 导致放大 1000 倍）" if max_dim >= max_limit * 5 else ""
                failures.append(
                    f"[{source_label}] 外包络最大边 {max_dim:.2f} mm 超出上限 {max_limit:.1f} mm{hint_unit}"
                )
            if spec.min_mm > 0 and max_dim < spec.min_mm:
                failures.append(
                    f"[{source_label}] 外包络最大边 {max_dim:.3f} mm 低于下限 {spec.min_mm:.1f} mm（疑似单位缩小 1000 倍）"
                )

    mass_block = snapshot.get("mass_properties") if isinstance(snapshot.get("mass_properties"), dict) else snapshot
    vol = _as_float(mass_block.get("volume_mm3"))
    if vol is not None:
        metrics["volume_mm3"] = round(vol, 3)
        if vol <= 0.0:
            failures.append(f"[{source_label}] 实体体积无效（{vol} mm³），请检查草图是否闭合或拉伸方向错误")

    mass_g = _as_float(mass_block.get("mass_g"))
    if mass_g is not None:
        metrics["mass_g"] = round(mass_g, 3)
        if mass_block.get("material_assigned") is False:
            warnings.append(f"[{source_label}] 文档未分配材料，当前质量 {mass_g:.2f}g 按默认水密度 1000 kg/m³ 计算")
        expected_mass = getattr(spec, "expected_mass_g", 0.0) or 0.0
        tol_pct = getattr(spec, "mass_tolerance_pct", 1.0) or 1.0
        if expected_mass > 0:
            err_pct = abs(mass_g - expected_mass) / expected_mass * 100.0
            metrics["mass_error_pct"] = round(err_pct, 3)
            if err_pct > tol_pct:
                failures.append(
                    f"[{source_label}] 质量核验超差：实测 {mass_g:.2f}g vs 目标 {expected_mass:.2f}g（偏差 {err_pct:.2f}% > ±{tol_pct:.2f}%）"
                )

    # ---- 维度 3：草图约束质量（欠定义 / 过定义 / 悬空 / 滥用 Fix）----
    sq = snapshot.get("sketch_quality")
    if isinstance(sq, dict) and isinstance(sq.get("sketches"), list):
        sketches = [s for s in sq["sketches"] if isinstance(s, dict)]
        metrics["sketches_total"] = len(sketches)
        fully = 0
        for sk in sketches:
            sname = str(sk.get("name") or "Sketch")
            cstat = sk.get("constrained_status")
            fix_cnt = int(sk.get("fix_count") or 0)
            if sk.get("dangling") is True:
                failures.append(f"[{source_label}] 草图 `{sname}` 处于悬空状态（未被任何特征消费）")
            if cstat in (SKETCH_OVER_DEFINED, SKETCH_NO_SOLUTION, SKETCH_INVALID_SOLUTION):
                failures.append(f"[{source_label}] 草图 `{sname}` 过定义或求解失败（status={cstat}）")
            elif cstat == SKETCH_FULLY_DEFINED:
                fully += 1
            elif cstat is not None:
                msg = f"[{source_label}] 草图 `{sname}` 欠定义（status={cstat}），修改参数可能失真"
                if spec.strict:
                    failures.append(msg)
                else:
                    warnings.append(msg)
            if fix_cnt > 0:
                msg = f"[{source_label}] 草图 `{sname}` 含 {fix_cnt} 处固定关系 (Fix)，应改用驱动尺寸约束"
                if spec.strict:
                    failures.append(msg)
                else:
                    warnings.append(msg)
        metrics["sketches_fully_defined"] = fully

    # ---- 维度 4：装配体零干涉检查 ----
    interf = snapshot.get("interference")
    if isinstance(interf, dict):
        cnt = interf.get("interference_count")
        items = interf.get("items") if isinstance(interf.get("items"), list) else []
        if cnt is None and items:
            cnt = len(items)
        if isinstance(cnt, (int, float)) and cnt > 0:
            metrics["interference_count"] = int(cnt)
            max_allowed = getattr(spec, "max_interference_mm3", 0.0) or 0.0
            bad_items: list[str] = []
            for it in items[:5]:
                if not isinstance(it, dict):
                    continue
                iv = _as_float(it.get("volume_mm3")) or 0.0
                if iv > max_allowed or max_allowed == 0.0:
                    comps = it.get("components") or it.get("parts") or []
                    pair = " × ".join(str(c) for c in comps[:2]) if isinstance(comps, list) and comps else "未知零件对"
                    bad_items.append(f"{pair} ({iv:.2f} mm³)")
            if bad_items or max_allowed == 0.0:
                detail = "；".join(bad_items) if bad_items else f"共 {int(cnt)} 处干涉"
                failures.append(f"[{source_label}] 装配体检测到 {int(cnt)} 处干涉碰撞：{detail}")
        elif cnt == 0:
            metrics["interference_count"] = 0

    return len(failures) == 0, failures, warnings, metrics


def task_used_solidworks_modeling(state: Any) -> bool:
    """判断本任务是否实际执行过 SolidWorks 建模写操作（避免干扰普通编码任务）。"""
    history = getattr(state, "tool_events", None) or getattr(state, "tool_history", None) or []
    for ev in history:
        if not getattr(ev, "ok", False):
            continue
        tname = str(getattr(ev, "tool", "") or "")
        args = getattr(ev, "args", None) or {}
        eff = tname
        if (tname == "sw_call_tool" or tname.endswith("__sw_call_tool")) and isinstance(args, dict):
            eff = str(args.get("name") or tname)
        if any(eff.startswith(p) for p in SW_MODELING_WRITE_PREFIXES):
            return True
    return False


def _parse_tool_json(res: Any) -> dict[str, Any] | None:
    if res is None or not getattr(res, "ok", False):
        return None
    data = getattr(res, "data", None)
    if isinstance(data, dict):
        if any(k in data for k in ("size_mm", "mass_g", "volume_mm3", "interference_count", "active_document", "solidworks_detected")):
            return data
        text = data.get("text") or data.get("output") or ""
        if isinstance(text, str) and text.strip().startswith("{"):
            try:
                parsed = json.loads(text)
                if isinstance(parsed, dict):
                    return parsed
            except ValueError:
                pass
    summary = str(getattr(res, "summary", "") or "").strip()
    if summary.startswith("{"):
        try:
            parsed = json.loads(summary)
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            pass
    return None


async def _call_sw_readonly(registry: Any, inner_name: str, inner_args: dict[str, Any], workspace: str) -> dict[str, Any] | None:
    if registry is None:
        return None
    from ..tools.base import ToolContext
    from ..tools.registry import execute

    ctx = ToolContext(workspace=workspace, session_mode="read-only")
    gw = registry.get("mcp__solidworks__sw_call_tool")
    if gw is not None:
        res = await execute(
            registry,
            "mcp__solidworks__sw_call_tool",
            {"name": inner_name, "arguments": inner_args},
            ctx,
        )
        return _parse_tool_json(res)
    direct = registry.get(f"mcp__solidworks__{inner_name}") or registry.get(inner_name)
    if direct is not None:
        res = await execute(registry, direct.name, inner_args, ctx)
        return _parse_tool_json(res)
    return None


async def probe_live_solidworks_mcp(registry: Any, workspace: str) -> dict[str, Any] | None:
    """只读探测当前运行中的 SolidWorks 活动文档（若未打开 SolidWorks 则静默跳过，绝不冷启动）。"""
    if registry is None:
        return None
    if not (
        registry.get("mcp__solidworks__sw_call_tool")
        or registry.get("mcp__solidworks__solidworks_bounding_box")
    ):
        return None

    health = await _call_sw_readonly(
        registry, "solidworks_health_check", {"start_solidworks": False}, workspace,
    )
    if not isinstance(health, dict):
        return None
    active_doc = health.get("active_document")
    if not isinstance(active_doc, dict) or not active_doc:
        return None

    snapshot: dict[str, Any] = {"document": active_doc, "summary": active_doc}
    bbox = await _call_sw_readonly(registry, "solidworks_bounding_box", {}, workspace)
    if isinstance(bbox, dict):
        snapshot["bounding_box"] = bbox
    mass = await _call_sw_readonly(registry, "solidworks_mass_properties", {}, workspace)
    if isinstance(mass, dict):
        snapshot["mass_properties"] = mass

    doc_type = active_doc.get("type")
    doc_path = str(active_doc.get("path") or active_doc.get("title") or "").lower()
    if doc_type == 2 or doc_path.endswith(".sldasm"):
        interf = await _call_sw_readonly(registry, "solidworks_interference_check", {}, workspace)
        if isinstance(interf, dict):
            snapshot["interference"] = interf
    return snapshot


def default_cad_health_spec() -> VerifierSpec:
    """面向 SolidWorks 建模任务的默认零配置 CAD 语义体检验证器。"""
    return VerifierSpec(
        id="sw_cad_semantic_health",
        kind="cad_model_health",
        mode="enforce",
        trigger="stop",
        description="SolidWorks 语义级模型体检：量纲(mm↔m)与体积防呆、特征树零报错、草图约束率与装配零干涉",
        path_glob="*review_report*.json",
        require_match=False,
        max_mm=5000.0,
        source="builtin:solidworks-semantic-guard",
    )


async def run_cad_model_health(
    spec: VerifierSpec,
    workspace: str,
    *,
    registry: Any = None,
) -> VerifierOutcome:
    t0 = time.perf_counter()
    all_failures: list[str] = []
    all_warnings: list[str] = []
    sources_checked: list[dict[str, Any]] = []

    # 1) 在线 SolidWorks MCP 活动文档只读探测
    live_snap = await probe_live_solidworks_mcp(registry, workspace)
    if live_snap is not None:
        doc_title = str((live_snap.get("document") or {}).get("title") or "active_solidworks_doc")
        _ok, fails, warns, met = evaluate_cad_snapshot(live_snap, spec=spec, source_label=f"live:{doc_title}")
        all_failures.extend(fails)
        all_warnings.extend(warns)
        sources_checked.append(met)

    # 2) 工作区离线审查报告（*review_report*.json / 显式 paths）
    glob_pat = spec.path_glob or "*review_report*.json"
    matched_files = _match_workspace_files(workspace, glob_pat, spec.paths)
    for rel, abs_p in matched_files:
        try:
            payload = json.loads(abs_p.read_text(encoding="utf-8-sig"))
        except Exception as exc:  # noqa: BLE001
            all_failures.append(f"[{rel}] JSON 解析失败：{exc}")
            continue
        if not isinstance(payload, dict):
            continue
        _ok, fails, warns, met = evaluate_cad_snapshot(payload, spec=spec, source_label=rel)
        all_failures.extend(fails)
        all_warnings.extend(warns)
        sources_checked.append(met)

    dur = int((time.perf_counter() - t0) * 1000)
    if not sources_checked:
        if spec.require_match:
            return VerifierOutcome(
                verifier_id=spec.id, kind=spec.kind, ok=False,
                blocked=(spec.mode == "enforce"), mode=spec.mode,
                summary="未检测到 SolidWorks 活动模型或审查报告（*review_report*.json）",
                details=[f"匹配模式：{glob_pat}；请先打开活动文档或运行 solidworks_review_active 产出报告"],
                metrics={"sources_checked": 0},
                duration_ms=dur,
                counts_as_verification=spec.counts_as_verification,
            )
        return VerifierOutcome(
            verifier_id=spec.id, kind=spec.kind, ok=True, skipped=True, mode=spec.mode,
            summary="未检测到活动 SolidWorks 文档或离线审查报告，已跳过 CAD 语义体检",
            metrics={"sources_checked": 0},
            duration_ms=dur,
            counts_as_verification=False,
        )

    ok = len(all_failures) == 0
    details: list[str] = [f"[FAIL] {f}" for f in all_failures] + [f"[WARN] {w}" for w in all_warnings]
    if ok:
        for m in sources_checked:
            parts = [str(m.get("source") or "cad")]
            if m.get("bbox_mm"):
                b = m["bbox_mm"]
                parts.append(f"包络 {b[0]}×{b[1]}×{b[2]}mm")
            if m.get("mass_g") is not None:
                parts.append(f"质量 {m['mass_g']}g")
            if m.get("sketches_total") is not None:
                parts.append(f"草图完全定义 {m.get('sketches_fully_defined', 0)}/{m['sketches_total']}")
            if m.get("interference_count") is not None:
                parts.append(f"干涉 {m['interference_count']} 处")
            details.insert(0, "[PASS] " + " · ".join(parts))

    summary = (
        f"CAD 语义体检通过（检查 {len(sources_checked)} 份模型证据"
        + (f"，含 {len(all_warnings)} 条工程提示" if all_warnings else "")
        + "）"
        if ok
        else f"CAD 语义体检未通过：发现 {len(all_failures)} 处模型硬伤"
    )
    return VerifierOutcome(
        verifier_id=spec.id, kind=spec.kind, ok=ok,
        blocked=(not ok and spec.mode == "enforce"), mode=spec.mode,
        summary=summary, details=details,
        metrics={"sources_checked": len(sources_checked), "failures": len(all_failures), "warnings": len(all_warnings), "items": sources_checked},
        duration_ms=dur,
        counts_as_verification=spec.counts_as_verification,
    )
