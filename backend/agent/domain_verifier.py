"""
领域验证器闭环（Domain Verifier Loop · 确定性工程验收引擎）。

支持四类确定性验证器：
1. `tolerance_spec`      : 校验公差/规格 JSON（items[] / checks[]）是否存在 fail 或严格模式下的 warn
2. `stl_mesh_integrity`  : 零外部依赖解析 Binary/ASCII STL 网格（非空、有限顶点、三角形下限、包围盒与尺寸包络）
3. `artifact_exists`     : 校验必选交付物文件/通配是否存在且非空
4. `command`             : 在工作区执行确定性外部验证命令（超时与输出截断受控）

可从 `.loom/verifiers.yaml/.json`、`verifiers.yaml` 或 `capabilities.yaml` 内嵌 `verifiers:` 段自动加载，
并在 Post-Tool（写入/执行后即时反馈）与 Pre-Done（收尾闸门驳回未达标完成并回灌自修）两处闭环生效。
"""

from __future__ import annotations

import asyncio
import fnmatch
import json
import logging
import math
import os
import struct
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..tools.path_safety import PathViolation, resolve_in_workspace
from .capability_guard import CAPABILITY_CANDIDATES, parse_structured_file

log = logging.getLogger("loom.domain_verifier")

VERIFIER_CANDIDATES: tuple[str, ...] = (
    "verifiers.yaml",
    "verifiers.yml",
    ".loom/verifiers.yaml",
    ".loom/verifiers.yml",
    ".loom/verifiers.json",
)

MAX_VERIFIER_OUTPUT_CHARS = 3_000
MAX_SCAN_FILES = 600
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".loom_spill", ".loom_checkpoints", "dist"}


@dataclass
class VerifierSpec:
    id: str
    kind: str  # tolerance_spec | stl_mesh_integrity | artifact_exists | command | cad_model_health
    mode: str = "enforce"  # enforce | advisory
    trigger: str = "both"  # post_tool | stop | both
    description: str = ""
    matcher: str = "*"
    path_glob: str = ""
    paths: list[str] = field(default_factory=list)
    command: str = ""
    timeout_s: float = 30.0
    strict: bool = False
    require_match: bool = True
    min_triangles: int = 4
    min_bytes: int = 1
    max_mm: float = 0.0
    min_mm: float = 0.0
    expected_mass_g: float = 0.0
    mass_tolerance_pct: float = 1.0
    max_interference_mm3: float = 0.0
    allow_in_readonly: bool = False
    counts_as_verification: bool = True
    source: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "mode": self.mode,
            "trigger": self.trigger,
            "description": self.description,
            "matcher": self.matcher,
            "path_glob": self.path_glob,
            "paths": list(self.paths),
            "command": self.command,
            "timeout_s": self.timeout_s,
            "strict": self.strict,
            "require_match": self.require_match,
            "min_triangles": self.min_triangles,
            "max_mm": self.max_mm,
            "source": self.source,
        }


@dataclass
class VerifierOutcome:
    verifier_id: str
    kind: str
    ok: bool
    blocked: bool = False
    skipped: bool = False
    mode: str = "enforce"
    summary: str = ""
    details: list[str] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)
    duration_ms: int = 0
    counts_as_verification: bool = True

    def format_feedback(self) -> str:
        tag = "PASS" if self.ok else ("BLOCKED" if self.blocked else "WARN")
        lines = [f"[verifier:{self.verifier_id} ({self.kind}) {tag}] {self.summary}"]
        for d in self.details[:8]:
            lines.append(f"  - {d}")
        if len(self.details) > 8:
            lines.append(f"  - …其余 {len(self.details) - 8} 条已省略")
        return "\n".join(lines)

    def to_dict(self) -> dict[str, Any]:
        return {
            "verifier_id": self.verifier_id,
            "kind": self.kind,
            "ok": self.ok,
            "blocked": self.blocked,
            "skipped": self.skipped,
            "mode": self.mode,
            "summary": self.summary,
            "details": list(self.details),
            "metrics": dict(self.metrics),
            "duration_ms": self.duration_ms,
        }


def _iter_workspace_files(workspace: str) -> list[tuple[str, Path]]:
    root = Path(workspace).resolve()
    if not root.is_dir():
        return []
    found: list[tuple[str, Path]] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in sorted(dirnames) if d not in SKIP_DIRS]
        for fname in sorted(filenames):
            p = Path(dirpath) / fname
            try:
                rel = p.relative_to(root).as_posix()
            except ValueError:
                continue
            found.append((rel, p))
            if len(found) >= MAX_SCAN_FILES:
                return found
    return found


def _match_workspace_files(workspace: str, path_glob: str, explicit_paths: list[str]) -> list[tuple[str, Path]]:
    out: list[tuple[str, Path]] = []
    seen: set[str] = set()
    for rel in explicit_paths:
        clean = str(rel).strip().replace("\\", "/")
        if not clean:
            continue
        try:
            abs_p = Path(resolve_in_workspace(workspace, clean, must_exist=True).absolute)
            if abs_p.is_file() and clean not in seen:
                seen.add(clean)
                out.append((clean, abs_p))
        except PathViolation:
            continue
    if path_glob:
        pat = path_glob.strip().replace("\\", "/")
        for rel, abs_p in _iter_workspace_files(workspace):
            if rel in seen:
                continue
            if fnmatch.fnmatch(rel, pat) or fnmatch.fnmatch(abs_p.name, pat):
                seen.add(rel)
                out.append((rel, abs_p))
    return out


# --------------------------------------------------------------------------- #
# 1) tolerance_spec：公差 / 规格表 JSON 验收器
# --------------------------------------------------------------------------- #
def _run_tolerance_spec(spec: VerifierSpec, workspace: str) -> VerifierOutcome:
    t0 = time.perf_counter()
    glob_pat = spec.path_glob or "*tolerance*.json"
    matched = _match_workspace_files(workspace, glob_pat, spec.paths)
    if not matched:
        ok = not spec.require_match
        return VerifierOutcome(
            verifier_id=spec.id, kind=spec.kind, ok=ok,
            blocked=(not ok and spec.mode == "enforce"), mode=spec.mode,
            summary="未找到匹配的公差规格表文件" if not ok else "无匹配公差表（已放行）",
            details=[f"匹配模式：{glob_pat}"],
            metrics={"files": 0, "passed": 0, "warn": 0, "failed": 0},
            duration_ms=int((time.perf_counter() - t0) * 1000),
            counts_as_verification=spec.counts_as_verification,
        )

    passed = warn = failed = 0
    details: list[str] = []
    for rel, abs_p in matched:
        try:
            data = json.loads(abs_p.read_text(encoding="utf-8-sig"))
        except Exception as exc:  # noqa: BLE001
            failed += 1
            details.append(f"{rel}: JSON 解析失败 ({exc})")
            continue
        items = (
            data.get("items") or data.get("checks") or data.get("tolerances")
            if isinstance(data, dict) else (data if isinstance(data, list) else [])
        )
        if not isinstance(items, list) or not items:
            failed += 1
            details.append(f"{rel}: 缺少有效的 items/checks 校验项列表")
            continue
        for idx, it in enumerate(items, 1):
            if not isinstance(it, dict):
                continue
            status = str(it.get("status") or "").strip().lower()
            name = str(it.get("name") or it.get("label") or it.get("id") or f"item#{idx}")
            actual = it.get("actual", it.get("measured", ""))
            nominal = it.get("nominal", it.get("target", ""))
            tol = it.get("tolerance", "")
            unit = str(it.get("unit") or "")
            if status in ("pass", "ok", "passed"):
                passed += 1
            elif status in ("warn", "warning"):
                warn += 1
                if spec.strict:
                    details.append(f"[WARN→STRICT FAIL] {rel} · {name}: 实测={actual}{unit} 目标={nominal} {tol}".strip())
                else:
                    details.append(f"[WARN] {rel} · {name}: 实测={actual}{unit} 目标={nominal} {tol}".strip())
            else:
                failed += 1
                note = str(it.get("note") or it.get("reason") or "")
                details.append(
                    f"[FAIL] {rel} · {name}: 实测={actual}{unit} 目标={nominal} {tol}"
                    + (f" ({note})" if note else "")
                )

    ok = failed == 0 and (not spec.strict or warn == 0)
    summary = f"公差核验：通过 {passed} · 告警 {warn} · 失败 {failed}（共 {len(matched)} 份）"
    return VerifierOutcome(
        verifier_id=spec.id, kind=spec.kind, ok=ok,
        blocked=(not ok and spec.mode == "enforce"), mode=spec.mode,
        summary=summary, details=details,
        metrics={"files": len(matched), "passed": passed, "warn": warn, "failed": failed},
        duration_ms=int((time.perf_counter() - t0) * 1000),
        counts_as_verification=spec.counts_as_verification,
    )


# --------------------------------------------------------------------------- #
# 2) stl_mesh_integrity：零依赖 Binary / ASCII STL 几何完整性校验器
# --------------------------------------------------------------------------- #
def inspect_stl_file(path: Path) -> dict[str, Any]:
    raw = path.read_bytes()
    size = len(raw)
    if size == 0:
        return {"ok": False, "format": "empty", "triangles": 0, "bbox_mm": [0.0, 0.0, 0.0], "issues": ["STL 文件为空 (0 bytes)"]}

    is_binary = False
    tri_count = 0
    if size >= 84:
        tri_count = struct.unpack_from("<I", raw, 80)[0]
        if 84 + tri_count * 50 == size:
            is_binary = True

    mins = [math.inf, math.inf, math.inf]
    maxs = [-math.inf, -math.inf, -math.inf]
    issues: list[str] = []

    if is_binary:
        fmt = "binary"
        offset = 84
        for i in range(tri_count):
            vals = struct.unpack_from("<12fH", raw, offset)
            offset += 50
            verts = vals[3:12]
            if not all(math.isfinite(v) for v in verts):
                issues.append(f"第 {i + 1} 个三角形含非有限坐标 (NaN/Inf)")
                break
            for k in range(3):
                for axis in range(3):
                    c = verts[k * 3 + axis]
                    if c < mins[axis]:
                        mins[axis] = c
                    if c > maxs[axis]:
                        maxs[axis] = c
    else:
        fmt = "ascii"
        try:
            text = raw.decode("utf-8", errors="strict")
        except UnicodeDecodeError:
            return {"ok": False, "format": "corrupt", "triangles": 0, "bbox_mm": [0.0, 0.0, 0.0], "issues": ["既非合法 Binary STL 长度，也非有效 ASCII 文本"]}
        vert_count = 0
        for line in text.splitlines():
            s = line.strip()
            if s.lower().startswith("vertex "):
                parts = s.split()
                if len(parts) < 4:
                    issues.append(f"ASCII vertex 格式损坏：{s[:48]}")
                    break
                try:
                    coords = [float(parts[1]), float(parts[2]), float(parts[3])]
                except ValueError:
                    issues.append(f"ASCII vertex 数值无效：{s[:48]}")
                    break
                if not all(math.isfinite(c) for c in coords):
                    issues.append("ASCII STL 含 NaN/Inf 顶点")
                    break
                for axis in range(3):
                    if coords[axis] < mins[axis]:
                        mins[axis] = coords[axis]
                    if coords[axis] > maxs[axis]:
                        maxs[axis] = coords[axis]
                vert_count += 1
        if vert_count % 3 != 0:
            issues.append(f"顶点总数 {vert_count} 不是 3 的倍数")
        tri_count = vert_count // 3

    if tri_count <= 0:
        issues.append("网格三角形数量为 0")
        bbox = [0.0, 0.0, 0.0]
    else:
        bbox = [round(maxs[i] - mins[i], 3) for i in range(3)]
        if max(bbox) <= 0.0:
            issues.append("网格退化为零尺寸包围盒")

    return {"ok": len(issues) == 0, "format": fmt, "triangles": tri_count, "bbox_mm": bbox, "issues": issues}


def _run_stl_mesh_integrity(spec: VerifierSpec, workspace: str) -> VerifierOutcome:
    t0 = time.perf_counter()
    glob_pat = spec.path_glob or "*.stl"
    matched = _match_workspace_files(workspace, glob_pat, spec.paths)
    if not matched:
        ok = not spec.require_match
        return VerifierOutcome(
            verifier_id=spec.id, kind=spec.kind, ok=ok,
            blocked=(not ok and spec.mode == "enforce"), mode=spec.mode,
            summary="未找到匹配的 STL 网格文件" if not ok else "无匹配 STL 文件（已放行）",
            details=[f"匹配模式：{glob_pat}"],
            metrics={"files": 0, "valid": 0, "invalid": 0, "triangles_total": 0},
            duration_ms=int((time.perf_counter() - t0) * 1000),
            counts_as_verification=spec.counts_as_verification,
        )

    valid = invalid = total_tris = 0
    details: list[str] = []
    file_metrics: list[dict[str, Any]] = []
    for rel, abs_p in matched:
        rep = inspect_stl_file(abs_p)
        issues = list(rep["issues"])
        tris = int(rep["triangles"])
        bbox = list(rep["bbox_mm"])
        total_tris += tris
        if tris < spec.min_triangles:
            issues.append(f"三角形数量 {tris} 低于下限 {spec.min_triangles}")
        if spec.max_mm > 0 and max(bbox) > spec.max_mm:
            issues.append(f"包围盒最大边 {max(bbox)}mm 超出上限 {spec.max_mm}mm")
        if spec.min_mm > 0 and max(bbox) < spec.min_mm:
            issues.append(f"包围盒最大边 {max(bbox)}mm 低于下限 {spec.min_mm}mm")
        file_ok = len(issues) == 0
        file_metrics.append({"path": rel, "format": rep["format"], "triangles": tris, "bbox_mm": bbox, "ok": file_ok})
        if file_ok:
            valid += 1
            details.append(f"[PASS] {rel} ({rep['format']}, {tris} tris, {bbox[0]}×{bbox[1]}×{bbox[2]} mm)")
        else:
            invalid += 1
            details.append(f"[FAIL] {rel}: " + "；".join(issues))

    ok = invalid == 0
    summary = f"STL 网格校验：合格 {valid}/{len(matched)}（总计 {total_tris} 三角面）"
    return VerifierOutcome(
        verifier_id=spec.id, kind=spec.kind, ok=ok,
        blocked=(not ok and spec.mode == "enforce"), mode=spec.mode,
        summary=summary, details=details,
        metrics={"files": len(matched), "valid": valid, "invalid": invalid, "triangles_total": total_tris, "items": file_metrics},
        duration_ms=int((time.perf_counter() - t0) * 1000),
        counts_as_verification=spec.counts_as_verification,
    )


# --------------------------------------------------------------------------- #
# 3) artifact_exists：交付物存在性与非空校验器
# --------------------------------------------------------------------------- #
def _run_artifact_exists(spec: VerifierSpec, workspace: str) -> VerifierOutcome:
    t0 = time.perf_counter()
    targets = list(spec.paths)
    details: list[str] = []
    present = missing = 0

    for rel in targets:
        clean = str(rel).strip().replace("\\", "/")
        if not clean:
            continue
        try:
            abs_p = Path(resolve_in_workspace(workspace, clean, must_exist=True).absolute)
            size = abs_p.stat().st_size if abs_p.is_file() else -1
            if size >= spec.min_bytes:
                present += 1
                details.append(f"[PASS] {clean} ({size} bytes)")
            else:
                missing += 1
                details.append(f"[FAIL] {clean} 体积过小（{size} < {spec.min_bytes} bytes）")
        except (PathViolation, OSError):
            missing += 1
            details.append(f"[FAIL] 缺失必需交付物：{clean}")

    if spec.path_glob:
        glob_hits = _match_workspace_files(workspace, spec.path_glob, [])
        valid_hits = [(r, p.stat().st_size) for r, p in glob_hits if p.stat().st_size >= spec.min_bytes]
        if valid_hits:
            present += len(valid_hits)
            details.append(f"[PASS] 模式 `{spec.path_glob}` 命中 {len(valid_hits)} 份非空文件")
        else:
            missing += 1
            details.append(f"[FAIL] 模式 `{spec.path_glob}` 未命中任何满足体积要求的交付物")

    ok = missing == 0 and (present > 0 or not spec.require_match)
    summary = f"交付物校验：就绪 {present} · 缺失/异常 {missing}"
    return VerifierOutcome(
        verifier_id=spec.id, kind=spec.kind, ok=ok,
        blocked=(not ok and spec.mode == "enforce"), mode=spec.mode,
        summary=summary, details=details,
        metrics={"present": present, "missing": missing},
        duration_ms=int((time.perf_counter() - t0) * 1000),
        counts_as_verification=spec.counts_as_verification,
    )


# --------------------------------------------------------------------------- #
# 4) command：确定性外部验证命令
# --------------------------------------------------------------------------- #
def _run_command_verifier(spec: VerifierSpec, workspace: str, session_mode: str) -> VerifierOutcome:
    t0 = time.perf_counter()
    if session_mode == "read-only" and not spec.allow_in_readonly:
        return VerifierOutcome(
            verifier_id=spec.id, kind=spec.kind, ok=True, skipped=True, mode=spec.mode,
            summary="read-only 模式跳过命令验证器",
            duration_ms=int((time.perf_counter() - t0) * 1000),
            counts_as_verification=False,
        )
    if not spec.command.strip():
        return VerifierOutcome(
            verifier_id=spec.id, kind=spec.kind, ok=True, skipped=True, mode=spec.mode,
            summary="未配置验证命令",
            duration_ms=0,
            counts_as_verification=False,
        )
    try:
        proc = subprocess.run(
            spec.command,
            shell=True,
            cwd=workspace,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=spec.timeout_s,
        )
        merged = ((proc.stdout or "").strip() + "\n" + (proc.stderr or "").strip()).strip()
        if len(merged) > MAX_VERIFIER_OUTPUT_CHARS:
            merged = merged[:MAX_VERIFIER_OUTPUT_CHARS] + "\n…（输出已截断）"
        ok = proc.returncode == 0
        lines = [ln for ln in merged.splitlines() if ln.strip()][:8]
        return VerifierOutcome(
            verifier_id=spec.id, kind=spec.kind, ok=ok,
            blocked=(not ok and spec.mode == "enforce"), mode=spec.mode,
            summary=f"命令验证 {'通过' if ok else f'失败 (exit={proc.returncode})'}：{spec.command[:80]}",
            details=lines,
            metrics={"exit_code": int(proc.returncode)},
            duration_ms=int((time.perf_counter() - t0) * 1000),
            counts_as_verification=spec.counts_as_verification,
        )
    except subprocess.TimeoutExpired:
        return VerifierOutcome(
            verifier_id=spec.id, kind=spec.kind, ok=False,
            blocked=(spec.mode == "enforce"), mode=spec.mode,
            summary=f"命令验证超时（>{spec.timeout_s:.0f}s）：{spec.command[:80]}",
            metrics={"exit_code": -1, "timeout": True},
            duration_ms=int((time.perf_counter() - t0) * 1000),
            counts_as_verification=spec.counts_as_verification,
        )
    except OSError as exc:
        return VerifierOutcome(
            verifier_id=spec.id, kind=spec.kind, ok=False,
            blocked=(spec.mode == "enforce"), mode=spec.mode,
            summary=f"命令验证启动失败：{exc}",
            metrics={"exit_code": -1},
            duration_ms=int((time.perf_counter() - t0) * 1000),
            counts_as_verification=spec.counts_as_verification,
        )


def _parse_verifier_spec(raw: Any, idx: int, source: str) -> VerifierSpec | None:
    if not isinstance(raw, dict):
        return None
    kind = str(raw.get("kind") or raw.get("type") or "").strip().lower()
    if kind not in ("tolerance_spec", "stl_mesh_integrity", "artifact_exists", "command", "cad_model_health"):
        return None
    vid = str(raw.get("id") or raw.get("name") or f"verifier_{idx}").strip() or f"verifier_{idx}"
    mode = str(raw.get("mode") or "enforce").strip().lower()
    if mode not in ("enforce", "advisory"):
        mode = "enforce"
    default_trig = "stop" if kind in ("command", "cad_model_health") else "both"
    trigger = str(raw.get("trigger") or default_trig).strip().lower()
    if trigger not in ("post_tool", "stop", "both"):
        trigger = "both"
    paths_raw = raw.get("paths")
    paths = [str(x).strip() for x in paths_raw if str(x).strip()] if isinstance(paths_raw, list) else []
    if isinstance(raw.get("path"), str) and raw["path"].strip():
        paths.append(raw["path"].strip())
    default_max_mm = 5000.0 if kind == "cad_model_health" else 0.0
    return VerifierSpec(
        id=vid,
        kind=kind,
        mode=mode,
        trigger=trigger,
        description=str(raw.get("description") or "").strip(),
        matcher=str(raw.get("matcher") or "*").strip() or "*",
        path_glob=str(raw.get("path_glob") or "").strip(),
        paths=paths,
        command=str(raw.get("command") or "").strip(),
        timeout_s=max(1.0, min(300.0, float(raw.get("timeout_s") or 30.0))),
        strict=bool(raw.get("strict", False)),
        require_match=bool(raw.get("require_match", kind != "cad_model_health")),
        min_triangles=max(1, int(raw.get("min_triangles") or 4)),
        min_bytes=max(0, int(raw.get("min_bytes") if raw.get("min_bytes") is not None else 1)),
        max_mm=max(0.0, float(raw.get("max_mm") if raw.get("max_mm") is not None else default_max_mm)),
        min_mm=max(0.0, float(raw.get("min_mm") or 0.0)),
        expected_mass_g=max(0.0, float(raw.get("expected_mass_g") or 0.0)),
        mass_tolerance_pct=max(0.01, float(raw.get("mass_tolerance_pct") or 1.0)),
        max_interference_mm3=max(0.0, float(raw.get("max_interference_mm3") or 0.0)),
        allow_in_readonly=bool(raw.get("allow_in_readonly", False)),
        counts_as_verification=bool(raw.get("counts_as_verification", True)),
        source=source,
    )


def _extract_verifiers_from_file(path: Path, source_label: str) -> list[VerifierSpec]:
    if not path.is_file():
        return []
    try:
        data = parse_structured_file(path)
    except Exception as exc:  # noqa: BLE001
        log.warning("解析领域验证器配置失败 %s：%s", path, exc)
        return []
    raw_list: Any = []
    if isinstance(data, dict):
        raw_list = data.get("verifiers") or []
    elif isinstance(data, list):
        raw_list = data
    if not isinstance(raw_list, list):
        return []
    out: list[VerifierSpec] = []
    for i, item in enumerate(raw_list, 1):
        spec = _parse_verifier_spec(item, i, source_label)
        if spec is not None:
            out.append(spec)
    return out


class DomainVerifierRunner:
    """领域验证器闭环执行器（支持 Post-Tool 即时核验、Pre-Done 强拦截与按需全量核验）。"""

    def __init__(
        self,
        specs: list[VerifierSpec] | None = None,
        *,
        sources: list[str] | None = None,
        enabled: bool = True,
    ) -> None:
        self.specs: list[VerifierSpec] = list(specs or [])
        self.sources: list[str] = list(sources or [])
        self.enabled: bool = bool(enabled)

    def has_verifiers(self, trigger: str = "") -> bool:
        if not self.enabled or not self.specs:
            return False
        if not trigger:
            return True
        return any(s.trigger in (trigger, "both") for s in self.specs)

    def _run_sync(self, spec: VerifierSpec, workspace: str, session_mode: str) -> VerifierOutcome:
        if spec.kind == "tolerance_spec":
            return _run_tolerance_spec(spec, workspace)
        if spec.kind == "stl_mesh_integrity":
            return _run_stl_mesh_integrity(spec, workspace)
        if spec.kind == "artifact_exists":
            return _run_artifact_exists(spec, workspace)
        return _run_command_verifier(spec, workspace, session_mode)

    async def run_one(
        self,
        spec: VerifierSpec,
        workspace: str,
        *,
        session_mode: str = "workspace-write",
        registry: Any = None,
    ) -> VerifierOutcome:
        if spec.kind == "cad_model_health":
            from .cad_verifier import run_cad_model_health

            return await run_cad_model_health(spec, workspace, registry=registry)
        return await asyncio.to_thread(self._run_sync, spec, workspace, session_mode)

    async def run_all(
        self,
        workspace: str,
        *,
        session_mode: str = "workspace-write",
        registry: Any = None,
    ) -> list[VerifierOutcome]:
        if not self.enabled or not self.specs:
            return []
        return [
            await self.run_one(spec, workspace, session_mode=session_mode, registry=registry)
            for spec in self.specs
        ]

    async def run_post_tool(
        self,
        tool_name: str,
        args: dict[str, Any] | None,
        *,
        workspace: str,
        session_mode: str = "workspace-write",
        registry: Any = None,
    ) -> list[VerifierOutcome]:
        if not self.has_verifiers("post_tool"):
            return []
        rel_path = ""
        if isinstance(args, dict):
            for k in ("path", "file_path", "target", "output_path"):
                v = args.get(k)
                if isinstance(v, str) and v.strip():
                    rel_path = v.strip().replace("\\", "/")
                    break
        outcomes: list[VerifierOutcome] = []
        for spec in self.specs:
            if spec.trigger not in ("post_tool", "both"):
                continue
            tool_ok = spec.matcher == "*" or fnmatch.fnmatch(tool_name, spec.matcher)
            if not tool_ok:
                continue
            if spec.path_glob and rel_path:
                if not (fnmatch.fnmatch(rel_path, spec.path_glob) or fnmatch.fnmatch(Path(rel_path).name, spec.path_glob)):
                    continue
            elif spec.path_glob and not rel_path and spec.kind != "command":
                if tool_name in ("read_file", "list_dir", "search_text", "search_docs", "update_todo"):
                    continue
            elif tool_name in ("read_file", "list_dir", "search_text", "search_docs", "update_todo"):
                continue
            outcomes.append(
                await self.run_one(spec, workspace, session_mode=session_mode, registry=registry)
            )
        return outcomes

    async def run_stop(
        self,
        *,
        workspace: str,
        session_mode: str = "workspace-write",
        registry: Any = None,
    ) -> list[VerifierOutcome]:
        if not self.has_verifiers("stop"):
            return []
        outcomes: list[VerifierOutcome] = []
        for spec in self.specs:
            if spec.trigger in ("stop", "both"):
                outcomes.append(
                    await self.run_one(spec, workspace, session_mode=session_mode, registry=registry)
                )
        return outcomes

    def summary_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled and bool(self.specs),
            "sources": list(self.sources),
            "count": len(self.specs),
            "verifiers": [s.to_dict() for s in self.specs],
        }


def load_domain_verifiers(
    workspace: str,
    *,
    extra_specs: list[VerifierSpec] | None = None,
    include_builtin_cad: bool = False,
) -> DomainVerifierRunner:
    """加载工作区 verifiers.yaml/.json 与 capabilities.yaml 内嵌 verifiers 段。"""
    specs: list[VerifierSpec] = []
    sources: list[str] = []
    seen_ids: set[str] = set()

    if workspace:
        ws_root = Path(workspace)
        for rel in (*CAPABILITY_CANDIDATES, *VERIFIER_CANDIDATES):
            candidate = ws_root / rel
            if not candidate.is_file():
                continue
            try:
                resolve_in_workspace(workspace, rel, must_exist=True)
            except PathViolation:
                log.warning("跳过逃逸工作区的验证器配置：%s", candidate)
                continue
            loaded = _extract_verifiers_from_file(candidate, rel)
            if loaded:
                added = False
                for s in loaded:
                    if s.id not in seen_ids:
                        seen_ids.add(s.id)
                        specs.append(s)
                        added = True
                if added and rel not in sources:
                    sources.append(rel)

    if include_builtin_cad and not specs:
        from .cad_verifier import default_cad_health_spec

        cad_spec = default_cad_health_spec()
        specs.append(cad_spec)
        sources.append(cad_spec.source)

    if extra_specs:
        for s in extra_specs:
            specs.append(s)
        sources.append("runtime_override")

    return DomainVerifierRunner(specs, sources=sources, enabled=True)


async def apply_post_tool_verifiers(
    runner: DomainVerifierRunner | None,
    state: Any,
    tc: Any,
    res: Any,
    *,
    registry: Any = None,
) -> list[VerifierOutcome]:
    """Post-Tool 领域核验：附着反馈到 ToolResult，并在需要时写入 command_history。"""
    if runner is None or res is None or not res.ok or not runner.has_verifiers("post_tool"):
        return []
    outcomes = await runner.run_post_tool(
        tc.name, tc.arguments, workspace=state.workspace, session_mode=state.session_mode, registry=registry,
    )
    notes: list[str] = []
    for out in outcomes:
        if out.skipped:
            continue
        if out.counts_as_verification and hasattr(state, "note_command"):
            state.note_command(
                f"[verifier:{out.verifier_id}] {out.kind}",
                0 if out.ok else 1,
                out.ok,
                turn=state.turn,
                stderr_tail=out.format_feedback()[-400:],
            )
        notes.append(out.format_feedback())
    if notes:
        prev = str(getattr(res, "_verifier_feedback", "") or "")
        joined = "\n".join(notes)
        setattr(res, "_verifier_feedback", f"{prev}\n{joined}".strip() if prev else joined)
    return outcomes


async def run_stop_verifiers_gate(
    runner: DomainVerifierRunner | None,
    state: Any,
    *,
    max_retries: int = 2,
    registry: Any = None,
) -> tuple[str, str, list[VerifierOutcome]]:
    """Pre-Done 领域验证器闭环闸门：enforce 失败且尚余重试预算时驳回并触发自修。"""
    from .cad_verifier import default_cad_health_spec, run_cad_model_health, task_used_solidworks_modeling

    outcomes: list[VerifierOutcome] = []
    has_explicit_cad = bool(
        runner is not None and any(s.kind == "cad_model_health" for s in runner.specs)
    )
    if runner is not None and runner.has_verifiers("stop"):
        outcomes.extend(
            await runner.run_stop(
                workspace=state.workspace, session_mode=state.session_mode, registry=registry,
            )
        )
    # 零配置兜底：若本任务执行过 SolidWorks 建模写操作且未显式声明 cad_model_health，自动做语义体检
    if not has_explicit_cad and task_used_solidworks_modeling(state):
        outcomes.append(
            await run_cad_model_health(
                default_cad_health_spec(), state.workspace, registry=registry,
            )
        )
    if not outcomes:
        return "ok", "", []
    for out in outcomes:
        if not out.skipped and out.counts_as_verification and hasattr(state, "note_command"):
            state.note_command(
                f"[verifier:{out.verifier_id}] {out.kind}",
                0 if out.ok else 1,
                out.ok,
                turn=state.turn,
                stderr_tail=out.format_feedback()[-400:],
            )
    blocked = [o for o in outcomes if o.blocked]
    if not blocked:
        return "ok", "", outcomes

    detail = "\n".join(o.format_feedback() for o in blocked)
    retries = int(getattr(state, "_verifier_stop_retries", 0) or 0)
    if retries < max(0, int(max_retries)):
        setattr(state, "_verifier_stop_retries", retries + 1)
        return "reject", (
            f"[系统 · 领域验证器核验未通过（第 {retries + 1}/{max_retries} 次）]\n"
            f"{detail}\n"
            "请先依据上述确定性工程校验报告修复工件/模型缺陷，核验通过后再给出最终结论。"
        ), outcomes
    return "fail", f"领域验证器核验未通过：\n{detail}", outcomes
