"""
Domain Artifact Discovery & Safe Streaming (领域工件可视化验收 · 后端契约).

安全红线：
  1. 严格限制在会话绑定的 `workspace` 根目录内（`realpath` 校验，防 `../` 与符号链接逃逸）。
  2. 显式屏蔽敏感密钥/环境文件（`.env*`, `*.key`, `*.pem`, `id_rsa*`, `credentials*`）。
  3. 仅做只读枚举与按需流式读取，单文件流式上限 32 MiB，不修改磁盘任何内容。
"""

from __future__ import annotations

import mimetypes
import os
from typing import Any

MAX_SCAN_DEPTH = 3
MAX_WORKSPACE_ITEMS = 120
MAX_RAW_BYTES = 32 * 1024 * 1024

SKIP_DIRS = {
    ".git",
    "node_modules",
    "dist",
    "build",
    "target",
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".loom_backup",
    ".loom_checkpoints",
    ".loom_spill",
    ".tmp",
}

SECRET_SUFFIXES = (".key", ".pem", ".pfx", ".p12", ".jks")
SECRET_EXACT = {".env", ".env.local", ".env.production", "id_rsa", "id_ed25519", "secrets.json"}

EXT_KIND_MAP: dict[str, tuple[str, str, bool]] = {
    ".stl": ("mesh3d", "model/stl", True),
    ".obj": ("mesh3d", "model/obj", True),
    ".png": ("image", "image/png", True),
    ".jpg": ("image", "image/jpeg", True),
    ".jpeg": ("image", "image/jpeg", True),
    ".webp": ("image", "image/webp", True),
    ".gif": ("image", "image/gif", True),
    ".bmp": ("image", "image/bmp", True),
    ".svg": ("svg", "image/svg+xml", True),
    ".pdf": ("pdf", "application/pdf", True),
    ".csv": ("spec_table", "text/csv; charset=utf-8", True),
    ".tsv": ("spec_table", "text/tab-separated-values; charset=utf-8", True),
    ".json": ("spec_table", "application/json; charset=utf-8", True),
    ".sldprt": ("cad_binary", "application/octet-stream", False),
    ".sldasm": ("cad_binary", "application/octet-stream", False),
    ".slddrw": ("cad_binary", "application/octet-stream", False),
    ".step": ("cad_binary", "model/step", False),
    ".stp": ("cad_binary", "model/step", False),
    ".iges": ("cad_binary", "model/iges", False),
    ".igs": ("cad_binary", "model/iges", False),
    ".dxf": ("cad_binary", "image/vnd.dxf", False),
    ".md": ("document", "text/markdown; charset=utf-8", True),
    ".html": ("document", "text/html; charset=utf-8", True),
    ".yaml": ("document", "text/yaml; charset=utf-8", True),
    ".yml": ("document", "text/yaml; charset=utf-8", True),
    ".txt": ("document", "text/plain; charset=utf-8", True),
}

DOMAIN_SCAN_EXTS = set(EXT_KIND_MAP.keys()) - {".json", ".txt", ".yaml", ".yml"}
SPEC_JSON_HINTS = ("spec", "tolerance", "check", "verify", "audit", "bom", "report", "metric", "dim", "inspect")


def is_secret_path(rel_path: str) -> bool:
    parts = rel_path.replace("\\", "/").split("/")
    for part in parts:
        low = part.lower()
        if low in SECRET_EXACT or low.startswith(".env.") or low.endswith(SECRET_SUFFIXES):
            return True
    return False


def resolve_session_file(workspace: str, rel_path: str) -> tuple[str, str]:
    """
    解析并校验工作区内文件绝对路径。
    返回 `(abs_path, normalized_rel_path)`；非法越界/敏感文件抛 PermissionError，缺失抛 FileNotFoundError。
    """
    if not workspace or not os.path.isdir(workspace):
        raise FileNotFoundError("工作区目录不存在")
    raw = (rel_path or "").strip()
    if not raw or os.path.isabs(raw) or raw.startswith(("~", "\\\\", "//")):
        raise PermissionError("禁止访问工作区外绝对路径")
    if is_secret_path(raw):
        raise PermissionError("拒绝访问敏感密钥或环境配置文件")

    ws_real = os.path.realpath(workspace)
    candidate = os.path.realpath(os.path.join(ws_real, raw))
    ws_norm = os.path.normcase(ws_real)
    cand_norm = os.path.normcase(candidate)
    if cand_norm != ws_norm and not cand_norm.startswith(ws_norm + os.sep):
        raise PermissionError("路径越界：目标不在会话工作区内")
    if not os.path.isfile(candidate):
        raise FileNotFoundError(f"工件不存在：{raw}")

    rel_norm = os.path.relpath(candidate, ws_real).replace("\\", "/")
    if is_secret_path(rel_norm):
        raise PermissionError("拒绝访问敏感密钥或环境配置文件")
    return candidate, rel_norm


def classify_artifact(rel_path: str) -> tuple[str, str, bool]:
    ext = os.path.splitext(rel_path)[1].lower()
    if ext in EXT_KIND_MAP:
        return EXT_KIND_MAP[ext]
    guessed, _ = mimetypes.guess_type(rel_path)
    return ("document", guessed or "application/octet-stream", bool(guessed and guessed.startswith("text/")))


def _make_item(
    abs_path: str,
    rel_path: str,
    *,
    source: str,
    action: str = "",
    task_id: str = "",
) -> dict[str, Any] | None:
    try:
        st = os.stat(abs_path)
    except OSError:
        return None
    kind, mime, previewable = classify_artifact(rel_path)
    ext = os.path.splitext(rel_path)[1].lower()
    return {
        "id": rel_path,
        "path": rel_path,
        "name": os.path.basename(rel_path),
        "ext": ext,
        "kind": kind,
        "mime": mime,
        "previewable": previewable and st.st_size <= MAX_RAW_BYTES,
        "source": source,
        "action": action or None,
        "task_id": task_id or None,
        "bytes": int(st.st_size),
        "mtime": float(st.st_mtime),
    }


def list_session_artifacts(store: Any, session_id: str) -> dict[str, Any] | None:
    sess = store.get_session_sync(session_id)
    if not sess:
        return None
    workspace = str(sess.get("workspace") or "")
    by_rel: dict[str, dict[str, Any]] = {}

    if workspace and os.path.isdir(workspace):
        tasks = store.list_tasks_sync(session_id)
        for t in tasks:
            full = store.get_task_sync(t["task_id"], with_state=True)
            st = full.get("state") if full else None
            if not isinstance(st, dict):
                continue
            for rec in st.get("change_records") or []:
                raw_path = str(rec.get("path") or "").strip()
                action = str(rec.get("action") or "")
                if not raw_path or action == "delete":
                    continue
                try:
                    abs_p, rel_norm = resolve_session_file(workspace, raw_path)
                except (PermissionError, FileNotFoundError):
                    continue
                item = _make_item(abs_p, rel_norm, source="session", action=action, task_id=t["task_id"])
                if item:
                    by_rel[os.path.normcase(rel_norm)] = item

        ws_real = os.path.realpath(workspace)
        scanned = 0
        for root, dirs, files in os.walk(ws_real):
            rel_dir = os.path.relpath(root, ws_real)
            depth = 0 if rel_dir == "." else rel_dir.count(os.sep) + 1
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")]
            if depth >= MAX_SCAN_DEPTH:
                dirs[:] = []
            for fname in files:
                if scanned >= MAX_WORKSPACE_ITEMS:
                    break
                ext = os.path.splitext(fname)[1].lower()
                low = fname.lower()
                is_spec_json = ext == ".json" and any(h in low for h in SPEC_JSON_HINTS)
                if ext not in DOMAIN_SCAN_EXTS and not is_spec_json:
                    continue
                abs_p = os.path.join(root, fname)
                rel_norm = os.path.relpath(abs_p, ws_real).replace("\\", "/")
                if is_secret_path(rel_norm):
                    continue
                key = os.path.normcase(rel_norm)
                if key in by_rel:
                    continue
                item = _make_item(abs_p, rel_norm, source="workspace")
                if item:
                    by_rel[key] = item
                    scanned += 1
            if scanned >= MAX_WORKSPACE_ITEMS:
                break

    items = sorted(
        by_rel.values(),
        key=lambda x: (0 if x["source"] == "session" else 1, -float(x["mtime"])),
    )
    counts: dict[str, int] = {"total": len(items)}
    for it in items:
        counts[it["kind"]] = counts.get(it["kind"], 0) + 1

    return {
        "ok": True,
        "session_id": session_id,
        "workspace": workspace,
        "artifacts": items,
        "counts": counts,
    }
