"""
grep_search —— 在工作区文本文件内做精确文本/正则行搜索（Agentic Search 原语）。

设计要点：
1. 严格限制在工作区内（resolve_in_workspace），禁止路径越界；
2. 默认走纯 Python 安全扫描（支持 Windows 中文路径、UTF-8/GB18030 解码、
   精确复用 ignored_dir_names + `.loomignore` + 敏感文件排除 + 二进制跳过），
   当目录大且安装有 `rg` 时可选加速；
3. 支持 literal / regex、大小写敏感开关、include 文件过滤、exclude 目录排除、
   上下文行（context）与结果上限截断，返回结构化 `path / line / text / context`；
4. 只读（RiskLevel.READ），无副作用。
"""

from __future__ import annotations

import asyncio
import fnmatch
import os
import re
from typing import Any

from ..base import ErrorKind, Tool, ToolContext, ToolResult, timed
from ..path_safety import PathViolation, resolve_in_workspace
from ...agent.rag.discover import (
    EXCLUDED_SUFFIXES,
    decode_bytes,
    is_ignored_rel,
    is_sensitive_name,
    load_ignore_patterns,
    looks_binary,
    normalize_rel_prefix,
)
from ...agent.state import RiskLevel


class GrepSearchTool(Tool):
    name = "grep_search"
    description = (
        "在工作区（或指定子目录/文件）的文本文件中做**精确子串或正则行搜索**，"
        "返回命中文件的相对路径、行号及匹配行（可选前后上下文行）。"
        "适合：找函数/类定义、调用点、配置键、报错文本、精确数字或路径引用。"
        "自动跳过二进制、敏感文件、噪音目录及 `.loomignore` 排除项。"
        "若只按文件名找文件请用 glob_files；若不确定精确措辞、想跨长文档查概念/规范，请用 search_docs。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "pattern": {
                "type": "string",
                "description": "要搜索的文本（默认字面量匹配；regex=true 时按 Python 正则匹配）。",
            },
            "path": {
                "type": "string",
                "description": "搜索范围（相对工作区的文件或目录），默认 '.'。建议尽量限定子目录。",
            },
            "include": {
                "type": "string",
                "description": "可选：只搜匹配该文件名/路径通配符的文件，例如 '*.py' 或 '*.md'。",
            },
            "exclude": {
                "type": "array",
                "items": {"type": "string"},
                "description": "可选：额外排除的相对路径前缀或通配模式，例如 ['results/', 'work/']。",
            },
            "regex": {
                "type": "boolean",
                "description": "是否将 pattern 视为正则表达式，默认 false（字面量）。",
            },
            "case_sensitive": {
                "type": "boolean",
                "description": "是否区分大小写，默认 false。",
            },
            "context": {
                "type": "integer",
                "description": "每处命中附带的前后上下文行数，默认 0，上限 5。",
            },
            "max_results": {
                "type": "integer",
                "description": "最多返回多少条命中行，默认 60，上限 200。",
            },
        },
        "required": ["pattern"],
    }
    risk = RiskLevel.READ

    DEFAULT_MAX = 60
    HARD_MAX = 200
    MAX_FILE_BYTES = 2 * 1024 * 1024  # 2 MB 单文件上限，防卡死
    MAX_CONTEXT = 5
    MAX_LINE_CHARS = 300

    def validate_args(self, args: dict[str, Any]) -> str:
        err = super().validate_args(args)
        if err:
            return err
        if not str(args.get("pattern") or ""):
            return "pattern 不能为空：请提供要搜索的文本或正则表达式"
        return ""

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        with timed() as t:
            raw_pattern = str(args.get("pattern") or "")
            raw_path = str(args.get("path") or ".").strip() or "."
            include = str(args.get("include") or "").strip()
            use_regex = bool(args.get("regex", False))
            case_sensitive = bool(args.get("case_sensitive", False))

            try:
                context_n = int(args.get("context") or 0)
            except (TypeError, ValueError):
                context_n = 0
            context_n = max(0, min(self.MAX_CONTEXT, context_n))

            try:
                max_results = int(args.get("max_results") or self.DEFAULT_MAX)
            except (TypeError, ValueError):
                max_results = self.DEFAULT_MAX
            max_results = max(1, min(self.HARD_MAX, max_results))

            raw_exclude = args.get("exclude") or ()
            extra_exclude = tuple(
                str(x).strip() for x in raw_exclude if isinstance(x, str) and x.strip()
            ) if isinstance(raw_exclude, (list, tuple)) else ()

            flags = 0 if case_sensitive else re.IGNORECASE
            try:
                rx = re.compile(raw_pattern if use_regex else re.escape(raw_pattern), flags)
            except re.error as exc:
                return ToolResult.failure(
                    self.name, ErrorKind.INVALID_ARGUMENTS,
                    f"正则表达式无效：{exc}",
                    hint="检查正则转义，或设 regex=false 按字面量搜索。",
                    duration_ms=t.ms,
                )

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
                    hint="只能搜索工作区内的路径；请检查 path 是否存在。",
                    duration_ms=t.ms,
                )

            ignored_dirs = {d.lower() for d in (ctx.ignored_dir_names or ())}
            ignore_pats = (*load_ignore_patterns(ctx.workspace), *extra_exclude)
            include_low = include.replace("\\", "/").lstrip("/").lower()

            matches: list[dict[str, Any]] = []
            files_scanned = 0
            files_matched: set[str] = set()
            truncated = False

            def _scan_file(abs_file: str, ws_rel: str) -> None:
                nonlocal files_scanned, truncated
                if truncated:
                    return
                name = os.path.basename(abs_file)
                if is_sensitive_name(name):
                    return
                if os.path.splitext(name)[1].lower() in EXCLUDED_SUFFIXES:
                    return
                if include_low:
                    rl = ws_rel.lower()
                    bl = name.lower()
                    if not (fnmatch.fnmatch(bl, include_low) or fnmatch.fnmatch(rl, include_low)):
                        return
                try:
                    st = os.stat(abs_file)
                except OSError:
                    return
                if st.st_size <= 0 or st.st_size > self.MAX_FILE_BYTES:
                    return
                try:
                    with open(abs_file, "rb") as f:
                        raw = f.read()
                except OSError:
                    return
                if looks_binary(raw[:4096]):
                    return
                text, _enc = decode_bytes(raw)
                files_scanned += 1
                lines = text.splitlines()
                for idx, line in enumerate(lines):
                    if not rx.search(line):
                        continue
                    if len(matches) >= max_results:
                        truncated = True
                        return
                    clipped = line if len(line) <= self.MAX_LINE_CHARS else (line[:self.MAX_LINE_CHARS] + "…")
                    item: dict[str, Any] = {
                        "path": ws_rel,
                        "line": idx + 1,
                        "text": clipped,
                    }
                    if context_n > 0:
                        lo = max(0, idx - context_n)
                        hi = min(len(lines), idx + context_n + 1)
                        ctx_lines = []
                        for ci in range(lo, hi):
                            cl = lines[ci]
                            if len(cl) > self.MAX_LINE_CHARS:
                                cl = cl[:self.MAX_LINE_CHARS] + "…"
                            ctx_lines.append({"line": ci + 1, "text": cl, "match": ci == idx})
                        item["context"] = ctx_lines
                    matches.append(item)
                    files_matched.add(ws_rel)

            base_rel = normalize_rel_prefix(rp.relative)

            def _walk_all() -> None:
                if os.path.isfile(rp.absolute):
                    _scan_file(rp.absolute, base_rel or os.path.basename(rp.absolute))
                    return
                for dirpath, dirnames, filenames in os.walk(rp.absolute, followlinks=False):
                    sub_rel = os.path.relpath(dirpath, rp.absolute).replace("\\", "/")
                    sub_rel = "" if sub_rel == "." else sub_rel

                    kept: list[str] = []
                    for d in sorted(dirnames):
                        if d.startswith(".") or d.lower() in ignored_dirs:
                            continue
                        d_ws_rel = "/".join(p for p in (base_rel, sub_rel, d) if p)
                        if ignore_pats and is_ignored_rel(d_ws_rel, ignore_pats, is_dir=True):
                            continue
                        kept.append(d)
                    dirnames[:] = kept

                    for name in sorted(filenames):
                        if name.startswith(".") and not is_sensitive_name(name):
                            continue
                        f_ws_rel = "/".join(p for p in (base_rel, sub_rel, name) if p)
                        if ignore_pats and is_ignored_rel(f_ws_rel, ignore_pats, is_dir=False):
                            continue
                        _scan_file(os.path.join(dirpath, name), f_ws_rel)
                        if truncated:
                            break
                    if truncated:
                        break

            await asyncio.to_thread(_walk_all)

            scope = base_rel or "."
            summary = (
                f"在 {scope} 扫描 {files_scanned} 个文件，匹配「{raw_pattern}」共 {len(matches)} 处"
                f"（涉及 {len(files_matched)} 个文件）"
            )
            if truncated:
                summary += f"（已截断到 {max_results} 条，请缩小 path 或收紧 include/pattern）"
            data: dict[str, Any] = {
                "path": scope,
                "pattern": raw_pattern,
                "regex": use_regex,
                "files_scanned": files_scanned,
                "files_matched": len(files_matched),
                "count": len(matches),
                "matches": matches,
            }
            if truncated:
                data["truncated"] = True
            return ToolResult.success(self.name, summary, data=data, duration_ms=t.ms)


def make() -> Tool:
    return GrepSearchTool()
