"""
glob_files —— 按通配符在工作区内递归查找文件路径（Agentic Search 原语）。

设计要点：
1. 严格限制在工作区内（resolve_in_workspace），禁止路径越界；
2. 复用 ignored_dir_names 与 `.loomignore` 规则在 os.walk 阶段直接剪枝；
3. 输出稳定排序、带上限截断与明确提示，避免大目录撑爆上下文；
4. 只读（RiskLevel.READ），无副作用。
"""

from __future__ import annotations

import asyncio
import fnmatch
import os
from typing import Any

from ..base import ErrorKind, Tool, ToolContext, ToolResult, timed
from ..path_safety import PathViolation, resolve_in_workspace
from ...agent.rag.discover import is_ignored_rel, load_ignore_patterns, normalize_rel_prefix
from ...agent.state import RiskLevel


def _match_glob(rel_from_base: str, pattern: str) -> bool:
    """匹配相对 `base` 的路径（统一 `/`，大小写不敏感，兼容 `*.py` 与 `**/*.py`）。"""
    rel_low = rel_from_base.replace("\\", "/").lstrip("/").lower()
    pat = (pattern or "").replace("\\", "/").strip()
    while pat.startswith("./"):
        pat = pat[2:]
    pat_low = pat.lstrip("/").lower()
    if not pat_low:
        return False
    base = rel_low.rsplit("/", 1)[-1]
    if "/" not in pat_low:
        return fnmatch.fnmatch(base, pat_low)
    if fnmatch.fnmatch(rel_low, pat_low):
        return True
    # 兼容 `**/*.py` 命中根目录下的 `main.py`
    if pat_low.startswith("**/") and fnmatch.fnmatch(rel_low, pat_low[3:]):
        return True
    return False


class GlobFilesTool(Tool):
    name = "glob_files"
    description = (
        "在工作区（或指定子目录）内按文件名/路径通配符递归查找文件，返回按路径排序的相对路径列表。"
        "适合：按扩展名或命名模式定位文件（例如 '*.step'、'**/*.py'、'102/*.png'）。"
        "自动跳过噪音目录与 `.loomignore` 排除项。若只需看某一层的目录结构，请用 list_files；"
        "若要搜索文件内容，请用 grep_search。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "pattern": {
                "type": "string",
                "description": "通配模式，例如 '*.py'、'**/*.md'、'src/**/*.ts'、'generation/102/*'。",
            },
            "path": {
                "type": "string",
                "description": "搜索起始目录（相对工作区根目录），默认 '.'。建议尽可能传入子目录缩小范围。",
            },
            "exclude": {
                "type": "array",
                "items": {"type": "string"},
                "description": "可选：额外排除的相对路径前缀或通配模式，例如 ['results/', 'work/']。",
            },
            "show_hidden": {
                "type": "boolean",
                "description": "是否包含以点开头的隐藏文件/目录，默认 false。",
            },
            "max_results": {
                "type": "integer",
                "description": "最多返回多少条文件路径，默认 200，上限 500。",
            },
        },
        "required": ["pattern"],
    }
    risk = RiskLevel.READ

    DEFAULT_MAX = 200
    HARD_MAX = 500

    def validate_args(self, args: dict[str, Any]) -> str:
        err = super().validate_args(args)
        if err:
            return err
        if not str(args.get("pattern") or "").strip():
            return "pattern 不能为空：请提供文件名或路径通配模式"
        return ""

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        with timed() as t:
            pattern = str(args.get("pattern") or "").strip()
            raw_path = str(args.get("path") or ".").strip() or "."
            show_hidden = bool(args.get("show_hidden", False))
            try:
                max_results = int(args.get("max_results") or self.DEFAULT_MAX)
            except (TypeError, ValueError):
                max_results = self.DEFAULT_MAX
            max_results = max(1, min(self.HARD_MAX, max_results))

            raw_exclude = args.get("exclude") or ()
            extra_exclude = tuple(
                str(x).strip() for x in raw_exclude if isinstance(x, str) and x.strip()
            ) if isinstance(raw_exclude, (list, tuple)) else ()

            try:
                rp = resolve_in_workspace(ctx.workspace, raw_path, must_exist=True)
            except PathViolation as exc:
                kind = (
                    ErrorKind.PATH_OUTSIDE_WORKSPACE
                    if "越出工作区" in str(exc)
                    else ErrorKind.NOT_FOUND
                )
                return ToolResult.failure(
                    self.name, kind, str(exc),
                    hint="只能访问工作区内的路径；请检查 path 是否存在。",
                    duration_ms=t.ms,
                )

            if not os.path.isdir(rp.absolute):
                return ToolResult.failure(
                    self.name, ErrorKind.NOT_A_DIR,
                    f"不是一个目录：{rp.relative or '.'}",
                    hint="path 应指向目录；若已知文件路径请直接 read_file。",
                    duration_ms=t.ms,
                )

            ignored_dirs = {d.lower() for d in (ctx.ignored_dir_names or ())}
            ignore_pats = (*load_ignore_patterns(ctx.workspace), *extra_exclude)
            base_rel = normalize_rel_prefix(rp.relative)
            matches: list[str] = []
            truncated = False

            def _walk_glob() -> None:
                nonlocal truncated
                for dirpath, dirnames, filenames in os.walk(rp.absolute, followlinks=False):
                    sub_rel = os.path.relpath(dirpath, rp.absolute).replace("\\", "/")
                    sub_rel = "" if sub_rel == "." else sub_rel

                    kept: list[str] = []
                    for d in sorted(dirnames):
                        if not show_hidden and d.startswith("."):
                            continue
                        if d.lower() in ignored_dirs:
                            continue
                        d_ws_rel = "/".join(p for p in (base_rel, sub_rel, d) if p)
                        if ignore_pats and is_ignored_rel(d_ws_rel, ignore_pats, is_dir=True):
                            continue
                        kept.append(d)
                    dirnames[:] = kept

                    for name in sorted(filenames):
                        if not show_hidden and name.startswith("."):
                            continue
                        f_sub_rel = f"{sub_rel}/{name}" if sub_rel else name
                        f_ws_rel = "/".join(p for p in (base_rel, f_sub_rel) if p)
                        if ignore_pats and is_ignored_rel(f_ws_rel, ignore_pats, is_dir=False):
                            continue
                        if _match_glob(f_sub_rel, pattern) or _match_glob(f_ws_rel, pattern):
                            if len(matches) >= max_results:
                                truncated = True
                                break
                            matches.append(f_ws_rel)
                    if truncated:
                        break

            await asyncio.to_thread(_walk_glob)

            scope = base_rel or "."
            summary = f"在 {scope} 下匹配「{pattern}」找到 {len(matches)} 个文件"
            if truncated:
                summary += f"（已截断到 {max_results} 个，请缩小 path 或收紧 pattern）"
            data: dict[str, Any] = {
                "path": scope,
                "pattern": pattern,
                "count": len(matches),
                "files": matches,
            }
            if truncated:
                data["truncated"] = True
            return ToolResult.success(self.name, summary, data=data, duration_ms=t.ms)


def make() -> Tool:
    return GlobFilesTool()
