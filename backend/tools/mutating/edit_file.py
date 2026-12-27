"""
edit_file —— 在工作区内对文件做**局部修改**：把 old_string 替换成 new_string。

★ v0.1b 的第一个工具。它是 write_file 的精细化替代：
  write_file 只能"整篇覆盖"，改一行也得重写整个文件 —— 既危险（
  一次全量覆盖容易丢掉别处的改动），又浪费（模型要重新吐一遍全文）。
  edit_file 只动需要动的地方。

────────────────────────────────────────────────────────────────
它比 write_file 难在哪？（难点不在写，在**定位**）
────────────────────────────────────────────────────────────────
write_file 的语义是确定的："把这段内容写进这个文件"。没有歧义。

edit_file 引入了一个新问题：**模型给的 old_string，在文件里对不上怎么办？**

现实里这件事**经常发生**，原因有六七种：

    ① 缩进差一个空格        —— 最常见
    ② 行尾多了空白
    ③ 换行符不同（\n vs \r\n）—— Windows 上高发
    ④ 模型记错了内容（凭印象写的）
    ⑤ 文件在模型读取之后被改过（stale）
    ⑥ 模型想改的片段出现了多次，它没意识到
    ⑦ 模型只给了片段的一部分（想改三行只抄了两行）

这些**都不会崩**，只会静默地改错地方或改不动。所以本工具的重点全在
「定位」和「定位失败时怎么告诉模型」。

★ 三条核心规则

  1. **必须唯一匹配**（除非显式 replace_all=true）
     出现多次 = 无法确定要改哪一处 → 拒绝，而不是随便挑一个。
     这是最容易被忽略、后果最严重的一条：改错地方可能破坏无关代码。

  2. **换行符归一化后再匹配**
     模型输出的换行永远是 `\n`，而 Windows 文件的换行常常是 `\r\n`。
     直接匹配永远失败，而报错只会说"没找到" —— 模型根本猜不到是换行符的锅。
     所以：**内部统一按 `\n` 匹配，写回时按原文件的风格还原**。

  3. **失败时给出「能直接用来修正」的信息**
     光说"old_string 未找到"没用。要告诉它：
       · 文件里第几行有相近内容
       · 是不是缩进/空格不一致
       · 还是文件已经变了（配合 expect_hash）
     —— 一条 hint 能让模型一次改对，还是让它瞎试三轮，差别就在这里。

────────────────────────────────────────────────────────────────
安全设计（和 write_file 同一套）
────────────────────────────────────────────────────────────────
① 无授权闸门（步骤 5：审批已移除，安全边界由沙箱承担）
② 写前备份原文件到 .loom_backup/<时间戳>/，备份失败则拒绝执行
③ 内容上限，防止把磁盘塞满
④ 敏感文件额外警示
"""

from __future__ import annotations

import os
from typing import Any

from ..base import ErrorKind, Tool, ToolContext, ToolResult, timed
from ..path_safety import (
    PathViolation,
    display_path,
    human_size,
    is_sensitive,
    resolve_in_workspace,
)
from ...agent.scope import norm_rel as _norm_rel
from ...agent.state import ChangeRecord, RiskLevel
from ._shared import make_backup, read_text_file, sha256_file, sha256_text


MAX_NEW_STRING_CHARS = 200_000    # 单次新增内容上限（字符）
MAX_EDITS_PER_CALL = 30           # 单次原子多段编辑最多几段
PREVIEW_LINES = 20                # 审批时 diff 每侧最多显示几行
HINT_SNIPPET_CHARS = 100          # 定位线索里每行的截断长度


# --------------------------------------------------------------------------- #
# 定位辅助：匹配失败时，给模型一条「能直接用来修正」的线索
# --------------------------------------------------------------------------- #
def locate_hint(content: str, old_string: str) -> str:
    """
    精确匹配失败后，努力找出「为什么没匹配上」，并给一条可操作的线索。

    ★ 这一段是整个工具里对模型最友好的部分。
      没有它，模型只会收到"未找到"，然后很可能**原样再试一次**（浪费一个轮次），
      或者凭猜测乱改一通。有了它，模型通常一次就能改对。

    搜索顺序（从强到弱）：
      ① 首行精确出现 → 直接指出行号
      ② 去掉所有空格后出现 → 提示"缩进/空格可能不一致"
      ③ 都找不到 → 给出文件概况，让它 read_file 重看
    """
    lines = content.splitlines()
    probe = [ln for ln in old_string.splitlines() if ln.strip()]
    if not lines:
        return "文件当前是空的。"
    if not probe:
        return ""

    key = probe[0].strip()

    # ---- ① 首行（去空白后）在文件里出现 --------------------------------
    for idx, line in enumerate(lines, 1):
        if key and key in line:
            return (
                f"文件中第 {idx} 行含相近内容：{line.strip()[:HINT_SNIPPET_CHARS]!r}。"
                "请以实际内容（含缩进）为准重新组织 old_string。"
            )

    # ---- ② 抹掉所有空格后出现 → 典型是缩进不一致 ------------------------
    squeezed = key.replace(" ", "").replace("\t", "")
    if squeezed:
        for idx, line in enumerate(lines, 1):
            if squeezed in line.replace(" ", "").replace("\t", ""):
                return (
                    f"第 {idx} 行看起来就是你要找的，但**缩进或空格不一致**："
                    f"{line.rstrip()[:HINT_SNIPPET_CHARS]!r}。"
                    "建议先用 read_file 原样复制这段内容再改。"
                )

    # ---- ③ 放弃定位，给文件概况 ----------------------------------------
    head = "\n".join(f"    {i}| {ln}" for i, ln in enumerate(lines[:5], 1))
    return (
        f"文件共 {len(lines)} 行，开头几行是：\n{head}\n"
        "old_string 与当前内容对不上。请先 read_file 查看实际内容，"
        "再原样复制要修改的部分。"
    )


def _count_occurrences(content: str, needle: str) -> int:
    """数 needle 在 content 里出现了几次（不重叠）。"""
    return content.count(needle)


def _find_occurrence_at_line(content: str, old_string: str, target_line: int) -> int | None:
    """
    找到 old_string 在 target_line 处的字节偏移量。

    用于多匹配时的行号锚定（对齐 DSH dsh-tool-str-replace-editor）：
    当 old_string 出现多次时，用行号确定要改哪一处，而不是随便挑一个。
    """
    start = 0
    while True:
        idx = content.find(old_string, start)
        if idx < 0:
            return None
        line = content.count("\n", 0, idx) + 1
        if line == target_line:
            return idx
        start = idx + len(old_string)


def _fuzzy_match_at_line(content: str, old_string: str, target_line: int) -> str | None:
    """
    在 target_line 处尝试模糊匹配 old_string。

    归一化空白后比较：如果 target_line 处的文本块与 old_string
    仅在缩进/空格上有差异，返回实际内容。

    这解决了模型凭印象给出缩进（差一个空格）时编辑失败的问题 ——
    模型记得行号但记不准缩进时，仍能成功编辑。
    """
    lines = content.splitlines(keepends=True)
    if target_line < 1 or target_line > len(lines):
        return None

    old_lines = old_string.splitlines()
    if not old_lines:
        return None

    start_idx = target_line - 1
    n = min(len(old_lines), len(lines) - start_idx)
    actual_block = "".join(lines[start_idx:start_idx + n])

    # 归一化空白：去掉所有空格和制表符，统一换行符
    def _norm(s: str) -> str:
        return "".join(ch for ch in s if ch not in " \t\r").strip()

    if _norm(actual_block) == _norm(old_string):
        return actual_block.rstrip("\r\n")
    return None


def _parse_line_arg(raw: Any) -> int | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw
    try:
        return int(raw)
    except (ValueError, TypeError):
        return None


def _lookup_cached_hash(ctx: ToolContext, rel_path: str) -> tuple[str, str]:
    """从当前任务状态中检索该文件最近一次已知 hash（先看 read_cache，再看最近变更）。"""
    st = getattr(ctx, "task_state", None)
    if st is None:
        return "", ""
    key = _norm_rel(rel_path)
    rc = getattr(st, "read_cache", None) or {}
    if isinstance(rc, dict) and key in rc:
        info = rc.get(key) or {}
        h = str(info.get("hash") or "").strip()
        if h:
            turn = info.get("turn")
            src = f"第 {turn} 轮 read_file" if turn else "先前 read_file"
            return h, src
    records = getattr(st, "change_records", None) or []
    for cr in reversed(records):
        cr_path = getattr(cr, "path", "")
        cr_hash = str(getattr(cr, "after_hash", "") or "").strip()
        if cr_path and cr_hash and _norm_rel(cr_path) == key:
            turn = getattr(cr, "turn", 0)
            act = getattr(cr, "action", "edit")
            src = f"第 {turn} 轮 {act}" if turn else f"先前 {act}"
            return cr_hash, src
    return "", ""


def _apply_single_hunk(
    content: str,
    *,
    old_string: str,
    new_string: str,
    replace_all: bool,
    target_line: int | None,
    rel_path: str,
    current_hash: str,
) -> tuple[str | None, dict[str, Any]]:
    """在内存文本上执行单段替换；成功返回 (new_content, meta)，失败返回 (None, err_dict)。"""
    count = _count_occurrences(content, old_string)
    effective_old = old_string
    replace_at_idx: int | None = None

    if count == 0 and target_line:
        fuzzy = _fuzzy_match_at_line(content, old_string, target_line)
        if fuzzy:
            effective_old = fuzzy
            replace_at_idx = _find_occurrence_at_line(content, effective_old, target_line)
            if replace_at_idx is None:
                replace_at_idx = content.find(effective_old)
            count = 1

    if count == 0:
        hint = locate_hint(content, old_string)
        return None, {
            "kind": ErrorKind.PATCH_CONFLICT,
            "message": f"old_string 在 {rel_path} 中未找到（文件共 {len(content.splitlines())} 行）",
            "hint": hint or "请先 read_file 查看当前内容，再原样复制要修改的部分。",
            "data": {"path": rel_path, "occurrences": 0, "current_hash": current_hash},
        }

    if count > 1 and not replace_all:
        if target_line:
            idx = _find_occurrence_at_line(content, effective_old, target_line)
            if idx is not None:
                replace_at_idx = idx
                count = 1
                effective_old = content[idx:idx + len(old_string)]
            else:
                fuzzy = _fuzzy_match_at_line(content, old_string, target_line)
                if fuzzy:
                    replace_at_idx = _find_occurrence_at_line(content, fuzzy, target_line)
                    if replace_at_idx is None:
                        replace_at_idx = content.find(fuzzy)
                    count = 1
                    effective_old = fuzzy
                else:
                    positions = _first_positions(content, old_string, limit=5)
                    return None, {
                        "kind": ErrorKind.PATCH_CONFLICT,
                        "message": f"old_string 在 {rel_path} 中出现了 {count} 次，指定的行号 {target_line} 处未找到匹配",
                        "hint": (
                            f"匹配位置的行号：{positions}。请选择其一：\n"
                            "  · 在 old_string 里**多带上几行上下文**（比如包含上一行或下一行），让它变得唯一；\n"
                            f"  · 或者，如果确实要把这 {count} 处全部改掉，把 replace_all 设为 true。"
                        ),
                        "data": {"path": rel_path, "occurrences": count, "lines": positions, "current_hash": current_hash},
                    }
        else:
            positions = _first_positions(content, old_string, limit=5)
            return None, {
                "kind": ErrorKind.PATCH_CONFLICT,
                "message": f"old_string 在 {rel_path} 中出现了 {count} 次，无法确定要修改哪一处",
                "hint": (
                    f"匹配位置的行号：{positions}。请选择其一：\n"
                    "  · 在 old_string 里**多带上几行上下文**（比如包含上一行或下一行），让它变得唯一；\n"
                    f"  · 或者，如果确实要把这 {count} 处全部改掉，把 replace_all 设为 true。\n"
                    "  · 或者，用 line 参数指定要修改的那一处的行号（1-based）。"
                ),
                "data": {"path": rel_path, "occurrences": count, "lines": positions, "current_hash": current_hash},
            }

    if replace_all:
        new_content = content.replace(old_string, new_string)
        replaced = _count_occurrences(content, old_string)
        first_line = (_first_positions(content, old_string, 1) or [0])[0]
    elif replace_at_idx is not None:
        new_content = content[:replace_at_idx] + new_string + content[replace_at_idx + len(effective_old):]
        replaced = 1
        first_line = content.count("\n", 0, replace_at_idx) + 1
    else:
        first_line = (_first_positions(content, effective_old, 1) or [0])[0]
        new_content = content.replace(old_string, new_string, 1)
        replaced = 1

    if new_content == content:
        return None, {
            "kind": ErrorKind.INVALID_ARGUMENTS,
            "message": "替换后内容没有变化",
            "hint": "请检查 old_string / new_string 是否写反了。",
            "data": None,
        }

    old_lines = old_string.count("\n") + 1
    new_lines = new_string.count("\n") + 1 if new_string else 0
    return new_content, {
        "replaced": replaced,
        "removed": old_lines * replaced,
        "added": new_lines * replaced,
        "delta": (new_lines - old_lines) * replaced,
        "first_line": first_line,
    }


# --------------------------------------------------------------------------- #
# 工具
# --------------------------------------------------------------------------- #
class EditFileTool(Tool):
    name = "edit_file"
    description = (
        "对工作区内一个已存在的文本文件做**局部修改**：既支持单处替换（old_string + new_string），"
        "也支持通过 edits 数组在同一次调用中**原子应用多处修改**（任意一处匹配失败则整次中止、文件保持原样）。"
        "old_string 必须在文件中唯一出现（除非设 replace_all=true 或传 line 锚定）。"
        "修改前会自动校验文件是否自上次读取后被外部改动（stale 防护）并备份原文件到 .loom_backup/；"
        "调用后会直接落盘执行（无人工审批弹窗）。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "相对于工作区根目录的文件路径。文件必须已存在。",
            },
            "old_string": {
                "type": "string",
                "description": (
                    "单处编辑时必填：要被替换掉的原文本，与文件中实际内容逐字符一致（含缩进）且唯一。"
                    "与 edits 互斥。"
                ),
            },
            "new_string": {
                "type": "string",
                "description": "单处编辑时必填：替换成的新文本。留空字符串表示删除 old_string 那一段。与 edits 互斥。",
            },
            "edits": {
                "type": "array",
                "description": (
                    "可选，多处原子编辑列表（与 old_string/new_string 互斥）。"
                    "按顺序在内存中依次应用每一项；任一项匹配失败则全部回滚、不改动文件。"
                ),
                "items": {
                    "type": "object",
                    "properties": {
                        "old_string": {"type": "string"},
                        "new_string": {"type": "string"},
                        "replace_all": {"type": "boolean"},
                        "line": {"type": "integer"},
                    },
                    "required": ["old_string", "new_string"],
                },
            },
            "replace_all": {
                "type": "boolean",
                "description": "单处编辑时是否替换文件中所有匹配位置，默认 false。",
            },
            "expect_hash": {
                "type": "string",
                "description": (
                    "可选。read_file 返回的文件 hash；即便不填，系统也会自动用本任务近期 read_file 缓存的 hash 做 stale 校验。"
                ),
            },
            "line": {
                "type": "integer",
                "description": "可选，单处编辑时用于多匹配消歧或缩进模糊容错的 1-based 行号。",
            },
        },
        "required": ["path"],
    }
    risk = RiskLevel.WRITE

    # ===================================================================== #
    # 执行
    # ===================================================================== #
    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        with timed() as t:
            # ---- 0. 参数校验与模式归一化（单处 vs edits[] 原子多段）------
            raw_path = args.get("path", "")
            expect_hash = str(args.get("expect_hash", "") or "").strip()
            raw_edits = args.get("edits")
            has_single = ("old_string" in args) or ("new_string" in args)

            if not raw_path:
                return ToolResult.failure(
                    self.name, ErrorKind.INVALID_ARGUMENTS, "缺少必填参数 'path'", duration_ms=t.ms
                )
            if raw_edits is not None and has_single:
                return ToolResult.failure(
                    self.name,
                    ErrorKind.INVALID_ARGUMENTS,
                    "edits 与 old_string/new_string 不能同时传入",
                    hint="单处修改请用 old_string + new_string；多处原子修改请只传 edits 数组。",
                    duration_ms=t.ms,
                )

            hunks: list[dict[str, Any]] = []
            is_multi = raw_edits is not None
            if is_multi:
                if not isinstance(raw_edits, list) or not raw_edits:
                    return ToolResult.failure(
                        self.name,
                        ErrorKind.INVALID_ARGUMENTS,
                        "edits 必须是非空数组",
                        hint="示例：edits=[{\"old_string\": \"a\", \"new_string\": \"b\"}]。",
                        duration_ms=t.ms,
                    )
                if len(raw_edits) > MAX_EDITS_PER_CALL:
                    return ToolResult.failure(
                        self.name,
                        ErrorKind.TOO_LARGE,
                        f"edits 数量超出上限（{len(raw_edits)} > {MAX_EDITS_PER_CALL}）",
                        hint="改动过多时请拆成多次调用，或改用 write_file 整篇重写。",
                        duration_ms=t.ms,
                    )
                total_new_chars = 0
                for idx, item in enumerate(raw_edits, 1):
                    if not isinstance(item, dict):
                        return ToolResult.failure(
                            self.name, ErrorKind.INVALID_ARGUMENTS,
                            f"edits 第 {idx} 项必须是对象", duration_ms=t.ms,
                        )
                    os_i = item.get("old_string")
                    ns_i = item.get("new_string")
                    if not isinstance(os_i, str) or os_i == "":
                        return ToolResult.failure(
                            self.name, ErrorKind.INVALID_ARGUMENTS,
                            f"edits 第 {idx} 项的 old_string 不能为空", duration_ms=t.ms,
                        )
                    if not isinstance(ns_i, str):
                        return ToolResult.failure(
                            self.name, ErrorKind.INVALID_ARGUMENTS,
                            f"edits 第 {idx} 项的 new_string 必须是字符串", duration_ms=t.ms,
                        )
                    if os_i == ns_i:
                        return ToolResult.failure(
                            self.name, ErrorKind.INVALID_ARGUMENTS,
                            f"edits 第 {idx} 项的 old_string 与 new_string 完全相同", duration_ms=t.ms,
                        )
                    total_new_chars += len(ns_i)
                    hunks.append({
                        "old_string": os_i,
                        "new_string": ns_i,
                        "replace_all": bool(item.get("replace_all", False)),
                        "line": _parse_line_arg(item.get("line")),
                    })
                if total_new_chars > MAX_NEW_STRING_CHARS:
                    return ToolResult.failure(
                        self.name, ErrorKind.TOO_LARGE,
                        f"edits 新增内容总长超限（{total_new_chars} 字符 > 上限 {MAX_NEW_STRING_CHARS}）",
                        hint="改动太大时请改用 write_file 整篇重写，或拆成多次编辑。",
                        duration_ms=t.ms,
                    )
            else:
                old_string = args.get("old_string")
                new_string = args.get("new_string")
                if not isinstance(old_string, str) or old_string == "":
                    return ToolResult.failure(
                        self.name,
                        ErrorKind.INVALID_ARGUMENTS,
                        "old_string 不能为空",
                        hint=(
                            "old_string 是要被替换掉的原文本，必须给出具体内容。"
                            "如果想新建文件或整篇重写，请改用 write_file。"
                        ),
                        duration_ms=t.ms,
                    )
                if not isinstance(new_string, str):
                    return ToolResult.failure(
                        self.name,
                        ErrorKind.INVALID_ARGUMENTS,
                        f"new_string 必须是字符串，收到 {type(new_string).__name__}",
                        hint="如果想删除这段内容，把 new_string 设为空字符串。",
                        duration_ms=t.ms,
                    )
                if old_string == new_string:
                    return ToolResult.failure(
                        self.name,
                        ErrorKind.INVALID_ARGUMENTS,
                        "old_string 与 new_string 完全相同，这次编辑不会产生任何变化",
                        hint="请给出真正要改成的内容，或不要调用本工具。",
                        duration_ms=t.ms,
                    )
                if len(new_string) > MAX_NEW_STRING_CHARS:
                    return ToolResult.failure(
                        self.name,
                        ErrorKind.TOO_LARGE,
                        f"new_string 过长（{len(new_string)} 字符 > 上限 {MAX_NEW_STRING_CHARS}）",
                        hint="改动太大时请改用 write_file 整篇重写，或拆成多次编辑。",
                        duration_ms=t.ms,
                    )
                hunks.append({
                    "old_string": old_string,
                    "new_string": new_string,
                    "replace_all": bool(args.get("replace_all", False)),
                    "line": _parse_line_arg(args.get("line")),
                })

            # ---- 2. 路径校验 -----------------------------------------------
            try:
                rp = resolve_in_workspace(ctx.workspace, raw_path, must_exist=False)
            except PathViolation as exc:
                outside = "越出工作区" in str(exc)
                return ToolResult.failure(
                    self.name,
                    ErrorKind.PATH_OUTSIDE_WORKSPACE if outside else ErrorKind.INVALID_ARGUMENTS,
                    str(exc),
                    hint="只能修改工作区内的路径。" if outside else "请检查路径写法。",
                    duration_ms=t.ms,
                )

            if os.path.isdir(rp.absolute):
                return ToolResult.failure(
                    self.name,
                    ErrorKind.NOT_A_FILE,
                    f"目标是目录，不是文件：{rp.relative}",
                    hint="edit_file 只能改文件。请给出具体文件名。",
                    duration_ms=t.ms,
                )
            if not os.path.isfile(rp.absolute):
                return ToolResult.failure(
                    self.name,
                    ErrorKind.NOT_FOUND,
                    f"文件不存在：{rp.relative}",
                    hint=(
                        "edit_file 只能修改已存在的文件。"
                        "如果这是新文件，请改用 write_file；"
                        "如果路径写错了，可以先用 list_files 确认。"
                    ),
                    duration_ms=t.ms,
                )

            # ---- 3. 读入当前内容 -------------------------------------------
            tf, kind, msg = read_text_file(rp.absolute)
            if tf is None:
                return ToolResult.failure(
                    self.name, ErrorKind(kind), msg,
                    hint="请确认文件是文本文件，且路径正确。", duration_ms=t.ms,
                )

            content = tf.text          # 已归一化为 \n
            current_hash = sha256_file(rp.absolute)

            # ---- 4. ★ stale_content 检测（显式 expect_hash + read_cache 自动兜底）----
            auto_stale = False
            stale_src = ""
            effective_expected = expect_hash
            if not effective_expected:
                effective_expected, stale_src = _lookup_cached_hash(ctx, rp.relative)
                auto_stale = bool(effective_expected)

            if effective_expected and effective_expected != current_hash:
                if auto_stale:
                    stale_msg = (
                        f"文件在{stale_src}之后已在磁盘上被修改"
                        f"（缓存 hash={effective_expected}，当前 hash={current_hash}），"
                        "自动 stale 防护已中止本次编辑"
                    )
                else:
                    stale_msg = (
                        f"文件在读取之后已被改动（你持有的 hash={effective_expected}，"
                        f"当前 hash={current_hash}），本次编辑已中止"
                    )
                return ToolResult.failure(
                    self.name,
                    ErrorKind.STALE_CONTENT,
                    stale_msg,
                    hint=(
                        "请重新 read_file 获取最新内容与 hash，再基于新内容组织 old_string。"
                        "不要沿用旧内容，否则会覆盖掉别人的修改。"
                    ),
                    data={
                        "expected": effective_expected,
                        "actual": current_hash,
                        "path": rp.relative,
                        "auto_stale": auto_stale,
                    },
                    duration_ms=t.ms,
                )

            # ---- 5 & 6. 原子内存应用全部编辑段（任一段失败则整次中止、零写入）----
            working = content
            total_replaced = 0
            total_removed = 0
            total_added = 0
            total_delta = 0
            first_line_hit = 0

            for idx, hk in enumerate(hunks, 1):
                next_text, meta = _apply_single_hunk(
                    working,
                    old_string=hk["old_string"],
                    new_string=hk["new_string"],
                    replace_all=hk["replace_all"],
                    target_line=hk["line"],
                    rel_path=rp.relative,
                    current_hash=current_hash,
                )
                if next_text is None:
                    err_msg = meta["message"]
                    err_data = dict(meta["data"]) if isinstance(meta.get("data"), dict) else {}
                    if is_multi:
                        err_msg = f"edits 第 {idx}/{len(hunks)} 处失败（已原子回滚，文件未改动）：{err_msg}"
                        err_data["failed_edit_index"] = idx
                        err_data["total_edits"] = len(hunks)
                    return ToolResult.failure(
                        self.name,
                        meta["kind"],
                        err_msg,
                        hint=meta.get("hint", ""),
                        data=err_data or None,
                        duration_ms=t.ms,
                    )
                working = next_text
                total_replaced += meta["replaced"]
                total_removed += meta["removed"]
                total_added += meta["added"]
                total_delta += meta["delta"]
                if not first_line_hit and meta.get("first_line"):
                    first_line_hit = int(meta["first_line"])

            if working == content:
                return ToolResult.failure(
                    self.name,
                    ErrorKind.INVALID_ARGUMENTS,
                    "替换后内容没有变化",
                    hint="请检查 old_string / new_string 是否写反了。",
                    duration_ms=t.ms,
                )

            # ---- 7. 备份（★ 一定在写之前）----------------------------------
            backup_path, err = make_backup(rp.absolute, ctx)
            if err:
                return ToolResult.failure(
                    self.name, ErrorKind.EXECUTION_ERROR, err, duration_ms=t.ms
                )

            # ---- 8. 写回（按原文件的换行风格还原）--------------------------
            write_text = working.replace("\n", "\r\n") if tf.had_crlf else working
            write_enc = "utf-8-sig" if tf.had_bom else tf.encoding
            try:
                with open(rp.absolute, "w", encoding=write_enc,
                          errors="replace", newline="") as f:
                    f.write(write_text)
            except PermissionError:
                return ToolResult.failure(
                    self.name, ErrorKind.PERMISSION_DENIED,
                    f"系统拒绝写入：{rp.relative}", duration_ms=t.ms,
                )
            except OSError as exc:
                return ToolResult.failure(
                    self.name, ErrorKind.EXECUTION_ERROR, f"写入失败：{exc}",
                    hint="原文件已备份，可在 .loom_backup/ 下找回。", duration_ms=t.ms,
                )

            # ---- 9. 结果与变更记录 -----------------------------------------
            after_hash = sha256_file(rp.absolute)
            change = ChangeRecord(
                path=rp.relative,
                action="edit",
                before_hash=current_hash,
                after_hash=after_hash,
                removed=total_removed,
                added=total_added,
                approval_id="",
                backup_path=display_path(ctx.workspace, backup_path),
            )

            delta_txt = f"{total_delta:+d} 行" if total_delta else "行数不变"
            if is_multi:
                where = f"原子应用 {len(hunks)} 组编辑（共 {total_replaced} 处）"
            elif total_replaced > 1:
                where = f"{total_replaced} 处"
            elif first_line_hit > 0:
                where = f"第 {first_line_hit} 行"
            else:
                where = "1 处"
            summary = (
                f"修改 {rp.relative}（{where}，{delta_txt}，"
                f"{human_size(len(write_text.encode('utf-8')))}）；"
                f"原内容已备份到 {change.backup_path}"
            )

            return ToolResult.success(
                self.name,
                summary,
                data={
                    "path": rp.relative,
                    "action": "edit",
                    "replaced": total_replaced,
                    "edits_applied": len(hunks),
                    "removed_lines": change.removed,
                    "added_lines": change.added,
                    "before_hash": current_hash,
                    "after_hash": after_hash,
                    "change": change.to_dict(),
                },
                side_effects=[
                    {
                        "kind": "file_write",
                        "path": rp.relative,
                        "action": "edit",
                        "backup": change.backup_path,
                    }
                ],
                duration_ms=t.ms,
            )

    # ===================================================================== #
    # 审批展示（C4 三要素）—— 这里展示的是 diff，不是整个文件
    # ===================================================================== #
    def describe_action(self, args: dict[str, Any], ctx: ToolContext) -> dict[str, str]:
        """
        生成审批界面要展示的信息。

        ★ 与 write_file 的区别：这里展示 **old → new 的差异**，而不是新内容全文。
          理由：用户要判断的是「这次改动对不对」，看 diff 比看全文快得多 ——
          尤其文件有几百行、只改三行的时候。
          这也正是 edit_file 相对 write_file 在**审批体验**上的优势。
        """
        raw_path = str(args.get("path", ""))
        raw_edits = args.get("edits")
        if isinstance(raw_edits, list) and raw_edits:
            previews = [
                f"[#{i}] " + self._render_diff(str(it.get("old_string", "")), str(it.get("new_string", "")))
                for i, it in enumerate(raw_edits[:5], 1) if isinstance(it, dict)
            ]
            return {
                "action": "修改文件（多段原子）",
                "target": raw_path,
                "impact": f"将按顺序原子应用 {len(raw_edits)} 组局部编辑；任一组失败则整次中止不改文件。",
                "preview": "\n".join(previews),
            }
        old_string = args.get("old_string", "")
        new_string = args.get("new_string", "")
        replace_all = bool(args.get("replace_all", False))
        if not isinstance(old_string, str):
            old_string = str(old_string)
        if not isinstance(new_string, str):
            new_string = str(new_string)

        # ---- 路径解析（失败也不抛，用原文展示让用户自己判断）-------------
        abs_path = ""
        rel = raw_path
        try:
            rp = resolve_in_workspace(ctx.workspace, raw_path, must_exist=False)
            abs_path, rel = rp.absolute, rp.relative
        except PathViolation:
            pass

        exists = bool(abs_path) and os.path.isfile(abs_path)

        # ---- 影响说明 --------------------------------------------------
        old_lines = old_string.count("\n") + 1
        new_lines = new_string.count("\n") + 1 if new_string else 0
        delta = new_lines - old_lines

        if not exists:
            impact = f"⚠ **文件不存在**：{rel}。edit_file 只能改已存在的文件，这次调用会失败。"
        else:
            occurrences = 0
            try:
                tf, _, _ = read_text_file(abs_path)
                if tf is not None:
                    occurrences = _count_occurrences(tf.text, old_string)
            except Exception:  # noqa: BLE001 —— 审批展示不该崩
                pass

            if occurrences == 0:
                impact = (
                    f"⚠ **old_string 在当前文件中找不到**，这次调用会失败。"
                    f"（文件 {rel} 存在，共 {os.path.getsize(abs_path)} 字节）"
                )
            elif occurrences > 1 and not replace_all:
                impact = (
                    f"⚠ **old_string 出现了 {occurrences} 次**，无法确定改哪一处，"
                    f"这次调用会失败。需要带上更多上下文，或设 replace_all=true。"
                )
            else:
                times = f"{occurrences} 处" if occurrences > 1 else "1 处"
                impact = (
                    f"将修改 **{times}**：{old_lines} 行 → {new_lines} 行"
                    f"（{delta:+d} 行）。原内容会先备份到 {ctx.backup_dir_name}/，可手工还原。"
                )

        # ---- 敏感文件警示 ----------------------------------------------
        if abs_path:
            sensitive, why = is_sensitive(
                abs_path,
                rel,
                sensitive_names=ctx.sensitive_names or set(),
                sensitive_dir_parts=ctx.sensitive_dir_parts or set(),
            )
            if sensitive:
                impact += f"\n⚠ **敏感文件**：{why}。请确认这确实是你要 Agent 修改的内容。"

        # ---- diff 预览 --------------------------------------------------
        preview = self._render_diff(old_string, new_string)

        return {
            "action": "修改文件",
            "target": rel,
            "impact": impact,
            "preview": preview,
        }

    @staticmethod
    def _render_diff(old_string: str, new_string: str) -> str:
        """
        把 old → new 渲染成一段尽量小的 diff。

        只标出「被替换的那段」：`-` 行是删掉的，`+` 行是加上的。
        超过 PREVIEW_LINES 的部分截断并注明 —— 审批界面不该被几百行淹没。
        """
        out: list[str] = []
        old_lines = old_string.splitlines() or [""]
        new_lines = new_string.splitlines() if new_string else []

        for ln in old_lines[:PREVIEW_LINES]:
            out.append(f"- {ln}")
        if len(old_lines) > PREVIEW_LINES:
            out.append(f"- …（原内容还有 {len(old_lines) - PREVIEW_LINES} 行）")

        for ln in new_lines[:PREVIEW_LINES]:
            out.append(f"+ {ln}")
        if len(new_lines) > PREVIEW_LINES:
            out.append(f"+ …（新内容还有 {len(new_lines) - PREVIEW_LINES} 行）")

        if not new_lines:
            out.append("+ （删除这段内容）")

        return "\n".join(out)


# --------------------------------------------------------------------------- #
# 内部小工具
# --------------------------------------------------------------------------- #
def _first_positions(content: str, needle: str, limit: int = 3) -> list[int]:
    """返回前 limit 个匹配位置的行号（1-based）。给模型定位用。"""
    positions: list[int] = []
    start = 0
    while len(positions) < limit:
        idx = content.find(needle, start)
        if idx < 0:
            break
        positions.append(content.count("\n", 0, idx) + 1)
        start = idx + max(len(needle), 1)
    return positions


def make() -> Tool:
    return EditFileTool()
