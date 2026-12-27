"""
分层项目记忆与指令发现（AGENTS.md / LOOM.md / CLAUDE.md · Wave 2）

对齐 Claude Code (`CLAUDE.md` / `CLAUDE.local.md`) 与 OpenAI Codex CLI (`AGENTS.md` / `AGENTS.override.md`)：
  1. **分层发现（由低优先级到高优先级，确定性排序以保 KV Prompt Cache 前缀稳定）**：
     - 全局用户层（可选，默认 `~/.loom/` 或 `LOOM_USER_MEMORY_DIR`）：`AGENTS.md` → `LOOM.md`
     - 仓库祖先层（若工作区位于 Git 仓库子目录内，从仓库根逐级向下至工作区根）
     - 工作区根层（含 `.loom/` 隐藏配置目录）：
       `AGENTS.md` → `CLAUDE.md` → `LOOM.md` → `AGENTS.override.md` → `CLAUDE.local.md` → `LOOM.local.md`
     - 作用域子目录层（当 `allowed_paths` 限定了具体子目录时，自动检查对应子目录的指令文件）
  2. **硬上限与安全边界**：
     - 严格校验工作区内路径不经符号链接逃逸，跳过二进制与空文件；
     - 单文件与总量均有界截断（默认单文件 6,000 字符、总量 12,000 字符，环境变量可调）；
     - 仅作为项目规范与偏好注入系统提示词静态区，**绝不放宽会话权限模式、沙箱或禁止路径**。
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from ..tools.path_safety import PathViolation, resolve_in_workspace

log = logging.getLogger("loom.agent.project_memory")

DEFAULT_MAX_FILE_CHARS = 6_000
DEFAULT_MAX_TOTAL_CHARS = 12_000
MAX_READ_BYTES = 256 * 1024  # 超过 256 KB 的异常大文件只读前段，防内存抖动

# 按优先级从低到高排列：靠后的更具体（如 local / override 覆盖通用规范）
GLOBAL_FILENAMES: tuple[str, ...] = ("AGENTS.md", "LOOM.md")
WORKSPACE_FILENAMES: tuple[str, ...] = (
    "AGENTS.md",
    "CLAUDE.md",
    "LOOM.md",
    "AGENTS.override.md",
    "CLAUDE.local.md",
    "LOOM.local.md",
)
DOT_LOOM_FILENAMES: tuple[str, ...] = ("AGENTS.md", "LOOM.md", "LOOM.local.md")


@dataclass(frozen=True)
class MemoryFile:
    """单份已加载的分层项目记忆文件。"""

    scope: str          # global | ancestor | workspace | subdir
    label: str          # 展示路径（工作区内相对路径，全局用 ~/.loom/...）
    abs_path: str
    content: str
    truncated: bool = False


def _env_enabled() -> bool:
    raw = os.environ.get("LOOM_PROJECT_MEMORY", "1").strip().lower()
    return raw not in ("0", "false", "off", "no")


def _env_int(name: str, default: int) -> int:
    try:
        v = int(os.environ.get(name, str(default)).strip())
        return v if v > 0 else default
    except (TypeError, ValueError):
        return default


def _find_git_root(workspace: Path) -> Path | None:
    """向上查找最近的 .git 目录/文件（最多 10 层），仅用于识别 monorepo 根。"""
    cur = workspace.resolve()
    for _ in range(10):
        if (cur / ".git").exists():
            return cur
        if cur.parent == cur:
            break
        cur = cur.parent
    return None


def _ancestor_chain(workspace: Path) -> list[Path]:
    """返回从 Git 仓库根（不含 workspace 自身）向下到 workspace 父目录的有序目录列表。"""
    ws = workspace.resolve()
    git_root = _find_git_root(ws)
    if git_root is None or git_root == ws:
        return []
    chain: list[Path] = []
    cur = ws.parent
    while True:
        chain.append(cur)
        if cur == git_root or cur.parent == cur:
            break
        cur = cur.parent
    chain.reverse()
    return chain


def _read_bounded_text(path: Path, max_chars: int) -> tuple[str, bool] | None:
    """安全读取 UTF-8/GBK 文本，跳过二进制或空文件，超出 max_chars 做有界截断。"""
    try:
        if not path.is_file():
            return None
        with open(path, "rb") as f:
            raw = f.read(MAX_READ_BYTES + 1)
    except OSError as exc:
        log.debug("读取项目记忆失败 %s：%s", path, exc)
        return None
    if not raw or b"\x00" in raw[:4096]:
        return None
    byte_clipped = len(raw) > MAX_READ_BYTES
    if byte_clipped:
        raw = raw[:MAX_READ_BYTES]
    text = ""
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        text = raw.decode("utf-8", errors="replace")
    text = text.replace("\r\n", "\n").strip()
    if not text:
        return None
    truncated = byte_clipped
    if len(text) > max_chars:
        text = text[:max_chars].rstrip() + "\n…（单文件超出预算，后续已截断）"
        truncated = True
    return text, truncated


def _default_global_dirs() -> list[Path]:
    override = os.environ.get("LOOM_USER_MEMORY_DIR", "").strip()
    if override:
        return [Path(override).expanduser()]
    return [Path.home() / ".loom"]


def discover_project_memory(
    workspace: str,
    *,
    allowed_paths: Iterable[str] | None = None,
    global_dirs: Iterable[str | Path] | None = None,
    include_global: bool = True,
    enabled: bool | None = None,
    max_file_chars: int | None = None,
    max_total_chars: int | None = None,
) -> list[MemoryFile]:
    """按优先级与预算发现并读取分层项目记忆文件（低优先级 → 高优先级）。"""
    if enabled is None:
        enabled = _env_enabled()
    if not enabled or not workspace:
        return []

    ws_path = Path(workspace)
    if not ws_path.is_dir():
        return []
    ws_resolved = ws_path.resolve()

    per_file = max_file_chars or _env_int("LOOM_MEMORY_FILE_CHARS", DEFAULT_MAX_FILE_CHARS)
    total_cap = max_total_chars or _env_int("LOOM_MEMORY_MAX_CHARS", DEFAULT_MAX_TOTAL_CHARS)

    candidates: list[tuple[str, str, Path, bool]] = []  # (scope, label, path, check_ws_escape)

    # 1. 全局用户层
    if include_global:
        gdirs = [Path(d) for d in global_dirs] if global_dirs is not None else _default_global_dirs()
        for gdir in gdirs:
            if not gdir.is_dir():
                continue
            for fname in GLOBAL_FILENAMES:
                p = gdir / fname
                if p.is_file():
                    candidates.append(("global", f"~/.loom/{fname}" if global_dirs is None else f"global/{fname}", p, False))

    # 2. Git 仓库祖先层（若 workspace 在子目录内）
    for anc in _ancestor_chain(ws_resolved):
        for fname in WORKSPACE_FILENAMES:
            p = anc / fname
            if p.is_file():
                try:
                    rel = os.path.relpath(p, ws_resolved).replace("\\", "/")
                except ValueError:
                    rel = str(p)
                candidates.append(("ancestor", rel, p, False))

    # 3. 工作区根层 + .loom/
    for fname in WORKSPACE_FILENAMES:
        p = ws_resolved / fname
        if p.is_file():
            candidates.append(("workspace", fname, p, True))
    dot_loom = ws_resolved / ".loom"
    if dot_loom.is_dir():
        for fname in DOT_LOOM_FILENAMES:
            p = dot_loom / fname
            if p.is_file():
                candidates.append(("workspace", f".loom/{fname}", p, True))

    # 4. allowed_paths 指定的子目录层
    seen_subdirs: set[str] = set()
    for raw_sub in (allowed_paths or ()):
        sub = str(raw_sub or "").strip().replace("\\", "/").strip("/")
        if not sub or sub in (".", "./"):
            continue
        if sub.lower() in seen_subdirs:
            continue
        seen_subdirs.add(sub.lower())
        try:
            rp = resolve_in_workspace(str(ws_resolved), sub, must_exist=True)
        except PathViolation:
            continue
        sub_path = Path(rp.absolute)
        sub_dir = sub_path if sub_path.is_dir() else sub_path.parent
        if sub_dir.resolve() == ws_resolved:
            continue
        for fname in WORKSPACE_FILENAMES:
            p = sub_dir / fname
            if p.is_file():
                rel = os.path.relpath(p, ws_resolved).replace("\\", "/")
                candidates.append(("subdir", rel, p, True))

    # 去重 + 安全校验 + 预算装配
    seen_real: set[str] = set()
    loaded: list[MemoryFile] = []
    used_chars = 0

    for scope, label, path, check_escape in candidates:
        if check_escape:
            try:
                rel_check = os.path.relpath(path, ws_resolved)
                resolve_in_workspace(str(ws_resolved), rel_check, must_exist=True)
            except (PathViolation, ValueError):
                continue
        real_key = os.path.normcase(os.path.realpath(str(path)))
        if real_key in seen_real:
            continue
        seen_real.add(real_key)

        remaining = total_cap - used_chars
        if remaining < 80:
            break
        res = _read_bounded_text(path, min(per_file, remaining))
        if res is None:
            continue
        text, truncated = res
        loaded.append(MemoryFile(scope=scope, label=label, abs_path=str(path), content=text, truncated=truncated))
        used_chars += len(text)

    return loaded


def render_project_memory(files: list[MemoryFile]) -> str:
    """将已发现的分层项目记忆渲染为稳定 Markdown 块（空则返回空串）。"""
    if not files:
        return ""
    sections: list[str] = []
    for mf in files:
        sections.append(f"## [{mf.scope}] `{mf.label}`\n{mf.content}")
    return "\n\n".join(sections)


def load_project_memory_block(
    workspace: str,
    *,
    allowed_paths: Iterable[str] | None = None,
    include_global: bool = True,
) -> str:
    """AgentCore 启动时一键加载静态项目记忆文本块（无文件时返回空串）。"""
    return render_project_memory(
        discover_project_memory(workspace, allowed_paths=allowed_paths, include_global=include_global)
    )
