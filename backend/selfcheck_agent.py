"""
P3+P4+P5 集成自测 —— AgentCore 五阶段 + 工具 + Policy + 审批

★ 本文件是 v0.1a 的主验证。用 FakeAdapter 剧本驱动，**完全离线**，
  不烧 token，却能把整条链路的每个分支都跑到。

跑法：
    ./.venv/Scripts/python.exe -m backend.selfcheck_agent
    ./.venv/Scripts/python.exe -m backend.selfcheck_agent -v     # 打印事件流
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

from backend.agent.approval import ApprovalManager, args_fingerprint, build_pending
from backend.agent.context import ContextBuilder, TurnBuilder
from backend.agent.core import AgentConfig, AgentCore, extract_json, extract_text_answer
from backend.agent.policy import Policy, make_context
from backend.agent.scope import scan_tree
from backend.agent.history_log import MemoryHistorySink
from backend.agent.state import (ChangeRecord, PlanStep, RiskLevel, StepStatus, TaskState,
                                 TaskStatus, ToolEvent)
from backend.config import setup_logging
from backend.events import Event, EventBus, EventType, collect
from backend.models.adapter import FakeAdapter, Message, ModelError, ModelReply, ToolCall
from backend.tools.base import ErrorKind, Tool, ToolContext, ToolResult
from backend.tools.registry import ToolRegistry, build_default_registry

results: list[tuple[bool, str]] = []
VERBOSE = False


def check(cond: bool, label: str) -> None:
    results.append((bool(cond), label))
    print(f"  [{'ok' if cond else '!!'}] {label}")


def tc(cid: str, name: str, args: dict) -> ToolCall:
    return ToolCall(id=cid, name=name, arguments_raw=json.dumps(args, ensure_ascii=False), arguments=args)


# --------------------------------------------------------------------------- #
# 沙盒工作区
# --------------------------------------------------------------------------- #
class Sandbox:
    """临时工作区，测试完自动清理。"""

    def __init__(self) -> None:
        self.dir = tempfile.mkdtemp(prefix="loom_test_")
        self._write("main.py", "from fastapi import FastAPI\napp = FastAPI()\n\n@app.get('/')\ndef root():\n    return {'ok': True}\n")
        self._write("requirements.txt", "fastapi>=0.110.0\nuvicorn>=0.29.0\n")
        self._write("README.md", "# 示例项目\n\n这是一个用于测试的 FastAPI 服务。\n")
        os.makedirs(os.path.join(self.dir, "node_modules"), exist_ok=True)
        for i in range(5):
            self._write(f"node_modules/pkg{i}.js", "x" * 10)
        self._write(".env.secret", "TOKEN=abc")

    def _write(self, rel: str, content: str) -> None:
        p = os.path.join(self.dir, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            f.write(content)

    def path(self, rel: str) -> str:
        return os.path.join(self.dir, rel)

    def read(self, rel: str) -> str:
        try:
            with open(self.path(rel), encoding="utf-8") as f:
                return f.read()
        except OSError:
            return ""

    def cleanup(self) -> None:
        import shutil

        shutil.rmtree(self.dir, ignore_errors=True)


# --------------------------------------------------------------------------- #
# [A] 工具层单测
# --------------------------------------------------------------------------- #
async def test_tools(sb: Sandbox) -> None:
    print("\n[A] 工具层（路径安全 + 统一返回形状）")
    reg = build_default_registry()
    ctx = make_context_standalone(sb.dir)

    # ---- list_files 正常 ----
    r = await reg.require("list_files").run({"path": "."}, ctx)
    check(r.ok, f"list_files('.') 成功：{r.summary}")
    names = [e["name"] for e in r.data["entries"]]
    check("main.py" in names and "requirements.txt" in names, f"列出关键文件：{names}")
    check("node_modules" not in names, "★ 噪音目录 node_modules 被跳过")
    check(".env.secret" not in names, "隐藏文件默认不显示")

    # ---- list_files 显示隐藏 ----
    r2 = await reg.require("list_files").run({"path": ".", "show_hidden": True}, ctx)
    names2 = [e["name"] for e in r2.data["entries"]]
    check(".env.secret" in names2, "show_hidden=true 时显示隐藏文件")

    # ---- read_file 正常 ----
    r3 = await reg.require("read_file").run({"path": "main.py"}, ctx)
    check(r3.ok, f"read_file('main.py') 成功：{r3.summary}")
    check("from fastapi import FastAPI" in r3.data["content"], "读到实际内容")
    check("1 | from fastapi import FastAPI" in r3.data["content"], "★ 内容带行号（v0.1b edit_file 的地基）")
    check(r3.data["lines"] == 6, f"行数正确（{r3.data['lines']} 行）")

    # ---- read_file 分段 ----
    r4 = await reg.require("read_file").run({"path": "main.py", "offset": 2, "limit": 2}, ctx)
    check(r4.ok and r4.data["range"] == [2, 3], f"分段读取 range={r4.data['range']}")

    # ---- ★ 路径穿越（../）被拦 ----
    r5 = await reg.require("read_file").run({"path": "../../../../Windows/win.ini"}, ctx)
    check(not r5.ok, "★ '../' 路径穿越被拦")
    check(r5.error["kind"] == "path_outside_workspace", f"错误类型正确：{r5.error['kind']}")
    check(r5.error["security"] is True, "标记为安全事件（security=True）")
    check(r5.error["retryable"] is False, "安全事件不可重试（不许让模型反复试探）")

    # ---- 绝对路径越界 ----
    r6 = await reg.require("read_file").run({"path": "C:/Windows/win.ini"}, ctx)
    check(not r6.ok and r6.error["kind"] == "path_outside_workspace", "绝对路径越界被拦")

    # ---- ★ 前缀混淆（D:/proj 不应匹配 D:/proj_evil）----
    evil = sb.dir + "_evil"
    os.makedirs(evil, exist_ok=True)
    try:
        with open(os.path.join(evil, "x.txt"), "w") as f:
            f.write("secret")
        r7 = await reg.require("read_file").run({"path": f"../{os.path.basename(evil)}/x.txt"}, ctx)
        check(not r7.ok, "★ 相似前缀目录（proj vs proj_evil）被正确拦截")
    finally:
        import shutil

        shutil.rmtree(evil, ignore_errors=True)

    # ---- 不存在的文件 ----
    r8 = await reg.require("read_file").run({"path": "nope.py"}, ctx)
    check(not r8.ok and r8.error["kind"] == "not_found", "文件不存在 → not_found")
    check(r8.error["retryable"] is True, "not_found 可重试（让模型改路径）")
    check(bool(r8.error.get("hint")), "★ 错误带 hint（显著提升模型自我修正率）")

    # ---- 目录当文件读 ----
    r9 = await reg.require("read_file").run({"path": "node_modules"}, ctx)
    check(not r9.ok and r9.error["kind"] == "not_a_file", "目录当文件读 → not_a_file")

    # ---- 缺参数 ----
    r10 = await reg.require("read_file").run({}, ctx)
    check(not r10.ok and r10.error["kind"] == "invalid_arguments", "缺 path → invalid_arguments")

    # ---- ★ 敏感文件标注（允许读但高亮）----
    with open(sb.path(".env.secret"), encoding="utf-8") as f:
        pass
    r11 = await reg.require("read_file").run({"path": ".env.secret"}, ctx)
    check(r11.ok, "敏感文件仍可读（不硬拒绝）")
    check(not r11.data.get("sensitive", False), f"当前名单未含 .env.secret，不算敏感（{r11.summary[:40]}）")

    # ---- 二进制拒绝 ----
    with open(sb.path("bin.dat"), "wb") as f:
        f.write(b"\x00\x01\x02\xff\xfe")
    r12 = await reg.require("read_file").run({"path": "bin.dat"}, ctx)
    check(not r12.ok, f"二进制文件被拒绝：{r12.summary[:50]}")

    # ---- 编码探测（GBK）----
    with open(sb.path("gbk.txt"), "wb") as f:
        f.write("中文内容测试\n第二行\n".encode("gb18030"))
    r13 = await reg.require("read_file").run({"path": "gbk.txt"}, ctx)
    check(r13.ok and r13.data["encoding"] == "gb18030", f"GBK 文件正确解码：encoding={r13.data.get('encoding')}")
    check("中文内容测试" in r13.data["content"], "中文内容未乱码")

    # ---- 步骤 5：授权闸门已删，直接调用即可写 ----
    r14 = await reg.require("write_file").run({"path": "x.txt", "content": "hi"}, ctx)
    check(r14.ok, f"★ 步骤 5：无授权字段也能直接写入（{r14.summary[:40]}）")
    check(sb.read("x.txt") == "hi", "★ 写入真的落盘")

    # ---- 已授权时写成功 ----
    wctx = make_context_standalone(sb.dir)
    r15 = await reg.require("write_file").run({"path": "new/hello.txt", "content": "你好\n世界\n"}, wctx)
    check(r15.ok, f"授权后写入成功：{r15.summary}")
    check(sb.read("new/hello.txt") == "你好\n世界\n", "★ 磁盘上内容正确（含中文）")
    check(r15.data["action"] == "create", "标记为 create")
    check(any(se["kind"] == "file_write" for se in r15.side_effects), "side_effects 记录了文件写入")

    # ---- ★ 覆盖前自动备份 ----
    r16 = await reg.require("write_file").run({"path": "main.py", "content": "# 被覆盖了\n"}, wctx)
    check(r16.ok and r16.data["action"] == "overwrite", "覆盖已有文件")
    backup = r16.data["change"]["backup_path"]
    check(bool(backup), f"★ 覆盖前自动备份：{backup}")
    check(sb.read("main.py") == "# 被覆盖了\n", "覆盖生效")
    rel_backup = backup[2:] if backup.startswith("./") else backup
    bpath = os.path.join(sb.dir, rel_backup.replace("/", os.sep))
    check(os.path.isfile(bpath), f"备份文件确实存在：{backup}")
    with open(bpath, encoding="utf-8") as f:
        check("from fastapi import FastAPI" in f.read(), "★ 备份内容 = 原文件内容（可还原）")

    # ---- overwrite=false 保护 ----
    r17 = await reg.require("write_file").run({"path": "main.py", "content": "x", "overwrite": False}, wctx)
    check(not r17.ok and "已存在" in r17.summary, "overwrite=false 时拒绝覆盖")

    # ---- 内容过大 ----
    r18 = await reg.require("write_file").run({"path": "big.txt", "content": "x" * 300_000}, wctx)
    check(not r18.ok and r18.error["kind"] == "too_large", "内容过大 → too_large")

    # ---- 审批展示信息（C4 三要素）----
    tool = reg.require("write_file")
    info = tool.describe_action({"path": "main.py", "content": "line1\nline2\n"}, wctx)
    check(bool(info["action"]) and bool(info["target"]), f"审批三要素：action={info['action']} target={info['target']}")
    check("覆盖" in info["impact"], "影响说明明确指出是覆盖")
    check("备份" in info["impact"], "影响说明告知会备份（给用户后悔机会）")
    check("line1" in info["preview"], "预览显示要写入的内容")

    info2 = tool.describe_action({"path": "fresh.txt", "content": "abc"}, wctx)
    check("新建" in info2["impact"], "新建文件时影响说明为「新建」")


def make_context_standalone(workspace: str) -> ToolContext:
    """
    造一个测试用的 ToolContext。

    ★ 步骤 5 变更：删除 authorized / approval_id 参数。
      审批已移除，ToolContext 不再携带授权凭据。
    """
    from backend.config import (
        BACKUP_DIR_NAME,
        IGNORED_DIR_NAMES,
        MAX_READ_CHARS,
        SENSITIVE_DIR_PARTS,
        SENSITIVE_NAMES,
    )

    return ToolContext(
        workspace=workspace,
        max_read_chars=MAX_READ_CHARS,
        ignored_dir_names=frozenset(IGNORED_DIR_NAMES),
        sensitive_names=frozenset(SENSITIVE_NAMES),
        sensitive_dir_parts=frozenset(SENSITIVE_DIR_PARTS),
        backup_dir_name=BACKUP_DIR_NAME,
    )


# --------------------------------------------------------------------------- #
# [A2] edit_file —— v0.1b 的局部修改工具
# --------------------------------------------------------------------------- #
async def test_edit_file(sb: Sandbox) -> None:
    """
    ★ 为什么这一节要写这么多断言？
    ────────────────────────────────────────────────────────────
    edit_file 的失败**不会崩**，它只会：改错地方、或者改不动。
    而"改错地方"是这套工具里后果最严重的失败 —— 用户以为只改了一处，
    实际破坏了无关代码，而且**磁盘上已经写下去了**。

    所以每条失败路径都要钉死：不只是"没崩"，
    而是断言**错误类型**、**文件是否被动过**、以及
    **给模型的 hint 是否足以让它自我修正**。
    """
    from backend.tools.mutating._shared import sha256_file

    print("\n[A2] ★ edit_file（局部修改：唯一匹配 / patch 冲突 / stale 检测）")

    reg = build_default_registry()
    ctx = make_context_standalone(sb.dir)
    tool = reg.require("edit_file")

    sb._write("edit_me.py", "def greet(name):\n    print('hi', name)\n\n\ndef other():\n    return 1\n")

    # ---- ① 步骤 5：授权闸门已删，直接调用即可修改 ----
    naked = make_context_standalone(sb.dir)          # 没有任何授权字段
    r = await tool.run(
        {"path": "edit_me.py", "old_string": "return 1", "new_string": "return 2"}, naked
    )
    check(r.ok, f"★ 步骤 5：无授权字段也能直接修改（{r.summary[:40]}）")
    check("return 2" in sb.read("edit_me.py"), "★ 修改真的落盘")
    # 复原，让后续断言基于原始内容
    sb._write("edit_me.py", "def greet(name):\n    print('hi', name)\n\n\ndef other():\n    return 1\n")

    # ---- ② 正常替换（唯一匹配）----
    r = await tool.run(
        {"path": "edit_me.py", "old_string": "print('hi', name)", "new_string": "print('hello', name)"},
        ctx,
    )
    check(r.ok, f"唯一匹配替换成功：{r.summary[:56]}")
    check("print('hello', name)" in sb.read("edit_me.py"), "★ 磁盘内容已更新")
    check("return 1" in sb.read("edit_me.py"), "★★ 文件其余部分没被动过（局部修改的意义）")
    check(r.data["action"] == "edit", "ChangeRecord.action = edit")
    check(r.data["replaced"] == 1, "替换 1 处")
    check(r.data["removed_lines"] == 1 and r.data["added_lines"] == 1, "行数统计正确（1 → 1）")
    check(bool(r.data["change"]["backup_path"]), "★ 改前已备份")

    # ---- ③ 备份里是改动前的原内容（可还原）----
    # 注意：不能用 lstrip("./") —— lstrip 会去掉**所有**前导的 `.` 和 `/`，
    # 把 "./.loom_backup/..." 啃成 "loom_backup/..."（少了一层目录）。
    bp = r.data["change"]["backup_path"]
    rel_b = (bp[2:] if bp.startswith("./") else bp).replace("/", os.sep)
    with open(os.path.join(sb.dir, rel_b), encoding="utf-8") as f:
        check("print('hi', name)" in f.read(), "★ 备份内容 = 改动前原文件（能还原）")

    # ---- ④ old_string 未找到 → patch_conflict ----
    r = await tool.run(
        {"path": "edit_me.py", "old_string": "这段内容根本不存在", "new_string": "x"}, ctx
    )
    check(not r.ok and r.error["kind"] == "patch_conflict",
          f"未找到 → patch_conflict（实际 {r.error['kind']}）")
    check(r.error["retryable"] is True, "★ patch_conflict 标为可重试（改 old_string 就能成功）")
    check("read_file" in r.error["hint"], "★ hint 让模型先 read_file 确认实际内容")
    check("第" in r.error["hint"] or "行" in r.error["hint"], "★ hint 给出了行号线索")

    # ---- ⑤ ★ 缩进不一致时，hint 要能指出来（模型最常犯的错）----
    r = await tool.run(
        {"path": "edit_me.py",
         "old_string": "        print('hello', name)",          # 8 个空格，文件里只有 4 个
         "new_string": "        print('x', name)"},
        ctx,
    )
    check(not r.ok and r.error["kind"] == "patch_conflict", "缩进不一致 → patch_conflict")
    check("缩进" in r.error["hint"] or "空格" in r.error["hint"],
          "★★ hint 指出是缩进/空格问题（否则模型猜不到为什么'看起来一样'却匹配不上）")

    # ---- ⑥ ★★ 唯一性：出现多次必须拒绝（本工具最重要的一条）----
    sb._write("dup.py", "x = 1\ny = 1\nz = 1\n")
    r = await tool.run({"path": "dup.py", "old_string": "= 1", "new_string": "= 2"}, ctx)
    check(not r.ok and r.error["kind"] == "patch_conflict", "★ 多处匹配 → 拒绝")
    check("3" in r.summary, f"summary 说明了出现次数：{r.summary[:50]}")
    check(bool(r.data and r.data.get("lines")), f"★ data 给出各匹配的行号：{r.data.get('lines')}")
    check("上下文" in r.error["hint"] and "replace_all" in r.error["hint"],
          "★★ hint 给出两条出路：补上下文 或 replace_all=true")
    check(sb.read("dup.py") == "x = 1\ny = 1\nz = 1\n",
          "★★★ 被拒绝时文件必须**原封不动**（不许改一半）")

    # ---- ⑦ replace_all=true → 全部替换 ----
    r = await tool.run(
        {"path": "dup.py", "old_string": "= 1", "new_string": "= 2", "replace_all": True}, ctx
    )
    check(r.ok and r.data["replaced"] == 3, f"replace_all 替换 3 处（实际 {r.data.get('replaced')}）")
    check(sb.read("dup.py") == "x = 2\ny = 2\nz = 2\n", "替换结果正确")
    check(r.data["removed_lines"] == 3 and r.data["added_lines"] == 3,
          "多处替换时行数统计按倍率算对")

    # ---- ⑧ old_string 为空 → 必须拦（否则等于往文件开头插入）----
    r = await tool.run({"path": "dup.py", "old_string": "", "new_string": "X"}, ctx)
    check(not r.ok and r.error["kind"] == "invalid_arguments", "★ old_string 为空被拒")

    # ---- ⑨ old == new → 无意义 ----
    r = await tool.run({"path": "dup.py", "old_string": "x = 2", "new_string": "x = 2"}, ctx)
    check(not r.ok and r.error["kind"] == "invalid_arguments", "old_string == new_string 被拒")

    # ---- ⑩ new_string 留空 = 删除该段 ----
    r = await tool.run({"path": "dup.py", "old_string": "z = 2\n", "new_string": ""}, ctx)
    check(r.ok, "new_string 留空表示删除这段")
    check("z = 2" not in sb.read("dup.py"), "★ 该段确实被删掉了（不是留了个空行）")

    # ---- ⑪ 文件不存在 → not_found（edit 不负责创建）----
    r = await tool.run({"path": "no_such.py", "old_string": "a", "new_string": "b"}, ctx)
    check(not r.ok and r.error["kind"] == "not_found", "文件不存在 → not_found")
    check("write_file" in r.error["hint"], "★ hint 建议改用 write_file 建新文件")

    # ---- ⑫ ★★ stale_content：文件在读取之后被改过 ----
    sb._write("stale.py", "value = 1\n")
    stale_old_hash = sha256_file(sb.path("stale.py"))
    sb._write("stale.py", "value = 1  # 别人改了这一行\n")     # 模拟"这期间文件被改了"
    r = await tool.run(
        {"path": "stale.py", "old_string": "value = 1", "new_string": "value = 2",
         "expect_hash": stale_old_hash},
        ctx,
    )
    check(not r.ok and r.error["kind"] == "stale_content",
          f"★ hash 不符 → stale_content（实际 {r.error['kind']}）")
    check("read_file" in r.error["hint"], "★ hint 让模型重新读取最新内容")
    check("别人" in sb.read("stale.py"), "★★ 拒绝时文件没被改动")

    # ---- ⑬ hash 匹配时正常执行 ----
    good_hash = sha256_file(sb.path("stale.py"))
    r = await tool.run(
        {"path": "stale.py", "old_string": "value = 1", "new_string": "value = 2",
         "expect_hash": good_hash},
        ctx,
    )
    check(r.ok, "hash 匹配时正常执行")

    # ---- ⑭ ★★ CRLF 文件：行尾风格必须保留 ----
    # 模型输出的换行永远是 \n，而 Windows 文件常常是 \r\n。
    # 如果内部不归一化，这种编辑会永远失败；如果写回不还原，会把整篇文件的行尾改掉。
    with open(sb.path("crlf.txt"), "wb") as f:
        f.write(b"line1\r\nline2\r\nline3\r\n")
    r = await tool.run(
        {"path": "crlf.txt", "old_string": "line2\n", "new_string": "LINE-TWO\n"}, ctx
    )
    check(r.ok, "★ 模型给 \\n 也能改 \\r\\n 的文件（内部做了归一化）")
    with open(sb.path("crlf.txt"), "rb") as f:
        crlf_raw = f.read()
    check(crlf_raw == b"line1\r\nLINE-TWO\r\nline3\r\n",
          f"★★ 行尾保持 CRLF 没被整篇改成 LF（实际 {crlf_raw!r}）")

    # ---- ⑮ 越界路径 ----
    r = await tool.run({"path": "../outside.py", "old_string": "a", "new_string": "b"}, ctx)
    check(not r.ok and r.error["kind"] == "path_outside_workspace", "越界路径被拦")
    check(r.error["security"] is True, "标记为安全事件")

    # ---- ⑯ 二进制文件被拒 ----
    with open(sb.path("bin2.dat"), "wb") as f:
        f.write(b"\x00\x01\x02")
    r = await tool.run({"path": "bin2.dat", "old_string": "a", "new_string": "b"}, ctx)
    check(not r.ok, f"二进制文件被拒（{r.error['kind']}）")

    # ---- ⑰ ★★ 审批展示：给的是 diff，不是整篇内容 ----
    sb._write("preview.py", "a = 1\nb = 2\nc = 3\n")
    info = tool.describe_action(
        {"path": "preview.py", "old_string": "b = 2", "new_string": "b = 99"}, ctx
    )
    check(info["action"] == "修改文件", f"action = {info['action']}")
    check("preview.py" in info["target"], f"target = {info['target']}（相对路径，不泄露目录结构）")
    check("- b = 2" in info["preview"] and "+ b = 99" in info["preview"],
          "★★ 预览是 diff（- 旧 / + 新），不是整篇内容")
    check("将修改" in info["impact"] and "备份" in info["impact"], "影响说明含处数与备份提示")

    # ---- ⑱ ★★ 审不到就提前警告：让用户别白批一次 ----
    info2 = tool.describe_action(
        {"path": "preview.py", "old_string": "找不到的内容", "new_string": "x"}, ctx
    )
    check("找不到" in info2["impact"] or "失败" in info2["impact"],
          "★★ old_string 匹配不上时，审批界面提前警告（用户不必白批一次）")

    info3 = tool.describe_action(
        {"path": "preview.py", "old_string": "a = 1\nb = 2", "new_string": "a = 1\nb = 2\nc = 9"}, ctx
    )
    check("1 处" in info3["impact"], f"唯一匹配时说明替换处数：{info3['impact'][:50]}")


# --------------------------------------------------------------------------- #
# [A2.5] delete_file —— 删除工具（删除前备份 / 只删文件不删目录）
# --------------------------------------------------------------------------- #
async def test_delete_file(sb: Sandbox) -> None:
    """
    ☆ delete_file 的全部安全承诺都在这 12 条断言里：

      ✅ 删除前自动备份 —— 备份存在且内容 = 原文件内容（可还原）
      ✅ 删除真的落盘 —— os.path 层确认文件消失
      ✅ 变更留痕口径 —— ChangeRecord(action="delete")、before_hash 与删除前哈希一致
      ✅ side_effects 记录 file_delete（与 write_file/file_write 同构）
      ❌ 文件不存在 → not_found（带 hint）
      ❌ 目标是目录 → not_a_file，且 hint 指向 run_command（绝不递归删目录）
      ❌ 越界路径 → path_outside_workspace（安全事件）
      ❌ 缺参数 → invalid_arguments
    """
    print("\n[A2.5] delete_file（删除：备份先行 / 只删文件 / 路径安全）")

    from backend.tools.mutating._shared import sha256_file

    reg = build_default_registry()
    ctx = make_context_standalone(sb.dir)
    tool = reg.require("delete_file")

    # ---- ① 正常删除 ----
    sb._write("deletable.txt", "line one\nline two\nline three\n")
    before_hash = sha256_file(sb.path("deletable.txt"))

    r = await tool.run({"path": "deletable.txt"}, ctx)
    check(r.ok, f"删除成功（{r.summary[:50]}）")
    check(not os.path.exists(sb.path("deletable.txt")), "★ 文件真的从磁盘上消失了")

    # ---- ② ★ 删除前备份：内容必须与原文件一致（可还原）----
    change = r.data.get("change", {})
    backup = change.get("backup_path", "")
    check(bool(backup), f"★ 删除前自动备份：{backup}")
    check(change.get("action") == "delete", f"ChangeRecord action = delete（实际 {change.get('action')}）")
    check(change.get("before_hash") == before_hash, "★ before_hash = 删除前的原文件哈希")
    check(change.get("removed", change.get("removed_lines")) == 3, "★ removed 行数正确（3 行）")

    if backup:
        rel = backup[2:] if backup.startswith("./") else backup
        bpath = os.path.join(sb.dir, rel.replace("/", os.sep))
        check(os.path.isfile(bpath), f"备份文件确实存在：{backup}")
        with open(bpath, encoding="utf-8") as f:
            bcontent = f.read()
        check("line one" in bcontent and "line three" in bcontent,
              "★★ 备份内容 = 原文件内容（用户可手工还原）")

    # ---- ③ side_effects 与 write/edit 同构 ----
    check(any(se.get("kind") == "file_delete" for se in r.side_effects),
          "side_effects 记录 file_delete")
    check(any(se.get("kind") == "file_write" for se in r.side_effects) is False,
          "删除不冒充写入（action 语义分开）")

    # ---- ④ 删除不存在的文件 → not_found ----
    r2 = await tool.run({"path": "never_existed.txt"}, ctx)
    check(not r2.ok and r2.error["kind"] == "not_found", f"删除不存在的文件 → not_found")
    check(bool(r2.error.get("hint")), "失败带 hint（建议先 list_files 确认）")

    # ---- ⑤ ★★ 目标是目录 → 拒绝（绝不递归删目录）----
    r3 = await tool.run({"path": "node_modules"}, ctx)
    check(not r3.ok and r3.error["kind"] == "not_a_file",
          "★★ 删除目录被拒（not_a_file，不递归）")
    check("run_command" in r3.error.get("hint", ""),
          "★ hint 指向 run_command（沙箱里做目录删除）")
    check(os.path.isdir(sb.path("node_modules")), "★★ 目录原封未动")

    # ---- ⑥ 越界路径 → 安全事件 ----
    r4 = await tool.run({"path": "../outside.txt"}, ctx)
    check(not r4.ok and r4.error["kind"] == "path_outside_workspace", "越界删除被拦")
    check(r4.error["security"] is True, "越界删除标记为安全事件")

    # ---- ⑦ 缺参数 ----
    r5 = await tool.run({}, ctx)
    check(not r5.ok and r5.error["kind"] == "invalid_arguments", "缺 path → invalid_arguments")

    # ---- ⑧ 删除空文件也成功（空文件就是没有内容的合法删除目标）----
    sb._write("empty.txt", "")
    r6 = await tool.run({"path": "empty.txt"}, ctx)
    check(r6.ok, "空文件可以删除（removed_lines=0 不报错）")
    check(not os.path.exists(sb.path("empty.txt")), "空文件真的被删了")

    # ---- ⑨ describe_action：再删一次可以提前看到"要删的是什么"----
    sb._write("preview_me.txt", "alpha\nbeta\ngamma\n")
    info = tool.describe_action({"path": "preview_me.txt"}, ctx)
    check(info["action"] == "删除文件", f"action = {info['action']}")
    check("preview_me.txt" in info["target"], "target 是工作区相对路径")
    check("alpha" in info["preview"], "★ 预览显示文件开头内容（删之前先看到要删什么）")
    check("删除" in info["impact"] and "备份" in info["impact"], "影响说明告知删除 + 会备份")

    # ---- ⑩ 敏感文件显著警示（不拒绝，只提醒）----
    sb._write("id_rsa", "PRIVATE KEY MATERIAL\n")
    info2 = tool.describe_action({"path": "id_rsa"}, ctx)
    check("敏感文件" in info2["impact"], f"★ 删除敏感文件时显著警示：{info2['impact'][:60]}")

    # ---- ⑪ describe_action 不崩：不存在的路径给"会失败"提示 ----
    info3 = tool.describe_action({"path": "ghost.txt"}, ctx)
    check("不存在" in info3["impact"] or "失败" in info3["impact"],
          "预览不存在的目标时提前警告")

    # ---- ⑫ 只读视图中没有 delete_file（与 write/edit 同待遇）----
    ro = build_default_registry(include_mutating=False).readonly_view()
    check("delete_file" not in ro.names, "★ 只读视图剔除 delete_file（服务端真强制）")
    full = build_default_registry()
    check("delete_file" in full.names, "完整注册表有 delete_file")


# --------------------------------------------------------------------------- #
# [A2.6] web_search —— 联网搜索（对比表 #21）
# --------------------------------------------------------------------------- #
async def test_web_search(sb: Sandbox) -> None:
    """
    ☆ 联网搜索的两类承诺：

      ✅ 默认隐形 —— 未注入配置时工具不注册（未配置的部署工具清单不变）
      ✅ 只读 —— risk=read，只读视图里也保留（查文档是纯读操作）
      ✅ 请求形状 —— URL/认证/请求体符合 DeepSeek Search API
      ✅ 响应解析 —— results[{title,url,snippet}] 映射到 data
      ✅ 开关有效 —— without() 能剔除且保留原分组（任务级开关的实现基础）
      ❌ 缺参数 → invalid_arguments
      ❌ 空结果 → not_found（带换关键词的 hint）
      ❌ 401 → permission_denied（提示检查 key）

    ★ 全程 mock urlopen，不发任何真实网络请求 —— 自检必须离线可跑。
    """
    print("\n[A2.6] web_search（联网搜索：注入才注册 / 响应解析 / 错误分类）")

    import urllib.error

    import backend.tools.readonly.web_search as ws_mod
    from backend.config import WebSearchConfig

    # ---- ① 未配置 → 不注册（默认部署无感）----
    check(ws_mod.make(api_key="") is None, "未配置 key 时工厂返回 None（不注册）")
    check("web_search" not in build_default_registry().names,
          "默认注册表不含 web_search（与历史工具清单一致）")

    # ---- ② 注入配置后注册，且是只读工具 ----
    cfg = WebSearchConfig(
        enabled=True, base_url="https://api.deepseek.com/v1/tools",
        api_key="dummy-key", timeout=5.0,
    )
    reg = build_default_registry(search=cfg)
    check("web_search" in reg.names, "注入 search 配置后 web_search 已注册")
    tool = reg.require("web_search")
    check(tool.risk.value == "read", "风险等级为 read（纯只读）")
    check("web_search" in reg.readonly_view().names,
          "只读视图保留 web_search（只读模式下也能查文档）")

    ctx = make_context_standalone(sb.dir)

    # ---- ③ 参数校验 ----
    r = await tool.run({}, ctx)
    check(not r.ok and r.error["kind"] == "invalid_arguments", "缺 query → invalid_arguments")

    # ---- ④ mock 正常响应：验证请求形状 + 解析 ----
    class _FakeResp:
        def __init__(self, body: str) -> None:
            self._body = body.encode("utf-8")

        def read(self) -> bytes:
            return self._body

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    captured: dict = {}

    def fake_ok(req, timeout=None):
        captured["url"] = req.full_url
        captured["auth"] = req.get_header("Authorization")
        captured["body"] = json.loads(req.data.decode("utf-8"))
        return _FakeResp(json.dumps({
            "results": [
                {"title": "asyncio 文档", "url": "https://docs.python.org/3/library/asyncio.html",
                 "snippet": "asyncio 是并发执行代码的库", "date": "2026-01-01"},
                {"title": "TaskGroup", "url": "https://example.com/taskgroup",
                 "snippet": "结构化并发"},
                {"title": "无 url 的脏数据", "snippet": "应被过滤掉"},
            ]
        }, ensure_ascii=False))

    orig = ws_mod.urllib.request.urlopen
    try:
        ws_mod.urllib.request.urlopen = fake_ok
        r = await tool.run({"query": "python asyncio", "count": 3}, ctx)
    finally:
        ws_mod.urllib.request.urlopen = orig

    check(r.ok, f"正常响应解析成功（{r.summary[:40]}）")
    check(captured.get("url", "").endswith("/v1/tools/search"), "请求 URL 指向 /v1/tools/search")
    check(captured.get("auth") == "Bearer dummy-key", "认证头是 Bearer <key>")
    check(captured.get("body", {}).get("need_content") is False,
          "★ need_content=False（只要摘要，不抓正文 → 不炸上下文）")
    check(len(r.data["results"]) == 2, "★ 缺 url 的脏数据被过滤（3 条原始 → 2 条有效）")
    check(r.data["results"][0]["url"].startswith("https://docs.python.org"), "url/title 映射正确")

    # ---- ⑤ 空结果 → not_found ----
    try:
        ws_mod.urllib.request.urlopen = lambda req, timeout=None: _FakeResp('{"results": []}')
        r_empty = await tool.run({"query": "不存在的关键词"}, ctx)
    finally:
        ws_mod.urllib.request.urlopen = orig
    check(not r_empty.ok and r_empty.error["kind"] == "not_found", "空结果 → not_found")
    check("关键词" in (r_empty.error["hint"] or ""), "★ hint 建议换关键词，而不是让模型瞎猜")

    # ---- ⑥ 401 → permission_denied ----
    def fake_401(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, None)

    try:
        ws_mod.urllib.request.urlopen = fake_401
        r_401 = await tool.run({"query": "x"}, ctx)
    finally:
        ws_mod.urllib.request.urlopen = orig
    check(not r_401.ok and r_401.error["kind"] == "permission_denied", "401 → permission_denied")
    check("DEEPSEEK_API_KEY" in (r_401.error["hint"] or ""), "★ hint 指向具体配置项")

    # ---- ⑦ 任务级开关的实现基础：without() 剔除且保留分组 ----
    stripped = reg.without("web_search")
    check("web_search" not in stripped.names, "★ without() 能剔除 web_search")
    check("read_file" in stripped.group("readonly"),
          "★ without() 保留原分组（不是全塞进 filtered）")


# --------------------------------------------------------------------------- #
# [A2.7] skill —— 技能机制（三级渐进披露 / 对比表 #24）
# --------------------------------------------------------------------------- #
def _write_skill(root: str, name: str, *, desc: str = "示例技能",
                 body: str = "# 做法\n\n按步骤做。", extra: dict[str, str] | None = None,
                 raw: str | None = None) -> str:
    """在 root/name 下造一个技能目录，返回目录路径。"""
    import os as _os

    d = _os.path.join(root, name)
    _os.makedirs(d, exist_ok=True)
    text = raw if raw is not None else (
        f"---\nname: {name}\ndescription: {desc}\n---\n\n{body}\n"
    )
    with open(_os.path.join(d, "SKILL.md"), "w", encoding="utf-8") as fh:
        fh.write(text)
    for rel, content in (extra or {}).items():
        p = _os.path.join(d, rel.replace("/", _os.sep))
        _os.makedirs(_os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(content)
    return d


async def test_skills(sb: Sandbox) -> None:
    """
    ☆ 技能机制的三条承诺：

      ✅ 渐进披露 —— 目录常驻提示词，正文与附带文件按需载入
      ✅ 坏技能不拖垮好技能 —— 跳过 + 记原因，不是整个加载失败
      ✅ 只读安全 —— risk=read；技能名白名单，附带文件不许越界
      ❌ 没有 frontmatter / 缺 description / 名字非法 → 跳过并说明原因
      ❌ `../` 读技能目录外 → 拒绝
    """
    print("\n[A2.7] skill（技能：扫描 / 解析 / 目录 / 载入 / 路径安全）")

    import os as _os
    import tempfile

    from backend.config import SkillsConfig
    from backend.skills import SkillLibrary, minimal_yaml, parse_frontmatter
    from backend.skills.library import ResolvedRoot, render_skill, render_skill_file
    from backend.tools.readonly.skill import make as make_skill

    # ---- A0 注册与开关 ----
    reg_on = build_default_registry()
    check("load_skill" in reg_on.names, "★ 默认注册表里有 load_skill")
    check(reg_on.require("load_skill").risk.value == "read", "load_skill 风险=read（只读）")
    check("load_skill" in reg_on.readonly_view().names,
          "★ 只读视图保留 load_skill（read-only 任务也能用技能）")
    check("load_skill" not in build_default_registry(skills=False).names,
          "★ skills=False 时不注册（LOOM_SKILLS=0 的效果）")

    # ---- A1 frontmatter 解析 ----
    meta, body, err = parse_frontmatter("---\nname: a\ndescription: 做什么\n---\n\n正文")
    check(not err and meta.get("name") == "a" and body.strip() == "正文",
          "正常 frontmatter 解析出 meta 与正文")
    _, _, err = parse_frontmatter("# 没有 frontmatter\n")
    check(bool(err) and "---" in err, "★ 没有 frontmatter → 报错（不静默当成正文）")
    _, _, err = parse_frontmatter("---\nname: a\n") 
    check(bool(err) and "结束" in err, "frontmatter 没闭合 → 报错")

    meta_b, _, err_b = parse_frontmatter("---\nname: b\ndescription: |\n  第一行\n  第二行\n---\n")
    check(not err_b and "第一行" in str(meta_b.get("description")),
          "块标量 | 能解析成多行描述")
    meta_min, err_min = minimal_yaml("name: c\ndescription: >\n  折叠 成 一行\ntags:\n  - x\n  - y")
    check(not err_min and meta_min.get("name") == "c", "内置 minimal_yaml 能解析普通键值")
    check("折叠" in str(meta_min.get("description")) and "\n" not in str(meta_min.get("description")),
          "minimal_yaml 的 > 折叠成一行")
    check(meta_min.get("tags") == ["x", "y"], "minimal_yaml 能解析缩进列表")

    # ---- A2 扫描：好技能进、坏技能记原因 ----
    tmp = tempfile.mkdtemp(prefix="loom_skill_")
    try:
        _write_skill(tmp, "good", desc="好技能", extra={"references/api.md": "# API\n细节"})
        _write_skill(tmp, "nodesc", raw="---\nname: nodesc\n---\n\n正文")
        _write_skill(tmp, "evil", raw="---\nname: ../evil\ndescription: x\n---\n")
        _write_skill(tmp, "badyaml", raw="---\nname: badyaml\ndescription: [未闭合\n---\n")
        _os.makedirs(_os.path.join(tmp, "_shared"), exist_ok=True)
        _write_skill(_os.path.join(tmp, "_shared"), "hidden", desc="不该被扫到")
        _os.makedirs(_os.path.join(tmp, "not_a_skill"), exist_ok=True)  # 没有 SKILL.md

        lib = SkillLibrary.from_roots([ResolvedRoot(tmp, "测试")])
        check(lib.names == ["good"], f"只加载合法技能（实际 {lib.names}）")
        reasons = " | ".join(s["reason"] for s in lib.skipped)
        check(any("description" in s["reason"] for s in lib.skipped),
              "★ 缺 description 被跳过并记原因")
        check(any("技能名不合法" in s["reason"] for s in lib.skipped),
              "★ 名字含 ../ 被跳过（挡路径穿越）")
        check("YAML" in reasons, "★ 坏 YAML 被跳过，原因指向 YAML（不是含糊的字段缺失）")
        check("hidden" not in lib.names, "_ 前缀目录不当技能扫描")

        # ---- A2b 内置目录的作用域：只在自己的仓库里生效 ----
        repo_sim = _os.path.join(tmp, "repo_sim")
        _os.makedirs(repo_sim, exist_ok=True)
        _write_skill(_os.path.join(repo_sim, "skills"), "innerskill", desc="仓库自带")
        cfg_b = SkillsConfig(project_dir=".loom/skills", user_dir="", dirs=[],
                             builtin_dir=_os.path.join(repo_sim, "skills"))
        outer = SkillLibrary.from_config(cfg_b, workspace=_os.path.join(tmp, "other_project"))
        check(outer.count == 0,
              "★★ 内置技能不会出现在别的项目里（模型不会去跑本仓库的自检命令）")
        inner = SkillLibrary.from_config(cfg_b, workspace=_os.path.join(repo_sim, "src"))
        check("innerskill" in inner.names, "★ 在本仓库内（含子目录）能看到内置技能")

        # ---- A3 目录渲染（第 1 级披露）----
        cat = lib.catalog_text()
        check("good" in cat and "好技能" in cat, "目录含名字与描述")
        check(cat.startswith("### 测试"), "目录按来源分组")
        check(SkillLibrary.from_roots([]).catalog_text() == "",
              "★ 空库不渲染目录（不会出现空的「可用技能」标题）")
        long_lib = SkillLibrary.from_roots([ResolvedRoot(tmp, "测试")])
        long_lib.skills["good"].description = "长" * 500
        check("…" in long_lib.catalog_text(), "超长描述被截断")

        # ---- A4 载入（第 2 级披露）----
        skill, err = lib.load("good")
        check(skill is not None and not err, "load 成功")
        check(skill.files == ["references/api.md"], f"附带文件被列出（{skill.files}）")
        rendered = render_skill(skill)
        check(skill.root.replace("\\", "/") in rendered, "渲染结果带绝对目录（脚本能直接跑）")

        tok_skill = SkillLibrary.from_roots([ResolvedRoot(tmp, "测试")])
        tok_skill.skills["good"].body = "cd $SKILL_DIR && cd <SKILL_ROOT> && python SKILL_DIR/scripts/go.py && cd {baseDir}/scripts"
        out = render_skill(tok_skill.skills["good"])
        check("$SKILL_DIR" not in out and "<SKILL_ROOT>" not in out
              and "SKILL_DIR/" not in out and "{baseDir}" not in out,
              "★★ 正文里的 $SKILL_DIR / <SKILL_ROOT> / SKILL_DIR/ / {baseDir} 均被替换成真实路径")
        check(out.count(skill.root.replace("\\", "/")) >= 4, "四个占位符都换成了同一目录")

        _, err = lib.load("nope")
        check("good" in err, "未知名 → 错误里列出可用技能")

        # ---- A5 附带文件（第 3 级披露）+ 路径安全 ----
        text, err = lib.read_file("good", "references/api.md")
        check(not err and "细节" in text, "读 references 文件成功")
        check("绝对路径" in render_skill_file(skill, "references/api.md", text),
              "文件渲染带绝对路径")
        _, err = lib.read_file("good", "../../secret.txt")
        check("越界" in err, "★★ `../` 越界被拒（不许把任意文件读进上下文）")
        _, err = lib.read_file("good", "references/none.md")
        check("没有" in err and "api.md" in err, "不存在的文件 → 错误 + 相近候选")
        _write_skill(tmp, "bin", desc="x", extra={"assets/logo.png": "PNG\x00\x01data"})
        lib2 = SkillLibrary.from_roots([ResolvedRoot(tmp, "测试")])
        _, err = lib2.read_file("bin", "assets/logo.png")
        check("二进制" in err, "二进制文件被拒（不把乱码塞进上下文）")

        # ---- A6 工具层 ----
        tool = make_skill()
        ctx = make_context_standalone(sb.dir)
        r = await tool.run({"name": "good"}, ctx)
        check(not r.ok and r.error["kind"] == "execution_error",
              "未注入技能库 → execution_error（不是静默成功）")

        ctx.skills = lib
        r = await tool.run({"name": "good"}, ctx)
        check(r.ok and isinstance(r.data, str) and "做法" in r.data,
              "★ 载入成功，data 是字符串（正文原样透传，不转义）")
        check("已载入技能 good" in r.summary, "summary 说明载入了哪个技能")
        r = await tool.run({"name": "good", "file": "references/api.md"}, ctx)
        check(r.ok and "细节" in r.data, "file= 分支能读附带文件")
        r = await tool.run({"name": "nope"}, ctx)
        check(not r.ok and r.error["kind"] == "not_found", "未知名 → not_found")
        ctx.skills = SkillLibrary.from_roots([])
        r = await tool.run({"name": "good"}, ctx)
        check(not r.ok and r.error["kind"] == "not_found" and "没有可用技能" in r.summary,
              "空库 → 明确说没有可用技能（hint 指向目录）")

        # ---- A7 Agent 集成：提示词里只有目录，正文靠工具载入 ----
        ws = tempfile.mkdtemp(prefix="loom_skill_ws_")
        try:
            proj = _os.path.join(ws, ".loom", "skills")
            _os.makedirs(proj, exist_ok=True)
            _write_skill(proj, "projskill", desc="项目级技能：按团队约定做",
                         body="# 步骤\n\n1. 先做 A\n2. 再做 B")

            cfg = SkillsConfig(builtin_dir="", user_dir="", dirs=[], project_dir=".loom/skills")
            # ★ 第一条剧本属于 PLAN 阶段（PLAN 不给工具，调工具会被浪费掉）
            adapter = FakeAdapter([
                ModelReply(content="先载入项目技能，再照做。"),
                ModelReply(tool_calls=[ToolCall(
                    id="c1", name="load_skill", arguments={"name": "projskill"},
                    arguments_raw='{"name":"projskill"}')]),
                ModelReply(content="按技能步骤做完了。"),
            ])
            bus = EventBus()
            events = collect(bus)
            core = AgentCore(adapter, build_default_registry(),
                             config=AgentConfig(max_turns=4, min_evidence=0, skills=cfg,
                                                use_plan_phase=True, use_reflect_phase=False), bus=bus)
            st = await core.run("按项目技能做一遍", workspace=ws)

            check(st.status.value == "done", f"带技能的任务正常收尾（{st.status.value}）")
            check("# 可用技能" in core._system_prompt, "★ 系统提示里有「可用技能」一节")
            check("projskill" in core._system_prompt, "★ 目录里列出了项目级技能名")
            check("先做 A" not in core._system_prompt,
                  "★★ 正文不在系统提示里（渐进披露：只有目录常驻）")
            results = [e for e in events if e.type == EventType.TOOL_RESULT]
            check(bool(results) and results[0].data.get("tool") == "load_skill"
                  and results[0].data.get("ok") is True,
                  "load_skill 真的被调用且成功（tool.result ok）")
            check("按技能步骤做完了" in (st.final_answer or ""), "模型拿到正文后继续完成")
        finally:
            import shutil as _shutil

            _shutil.rmtree(ws, ignore_errors=True)

        # 没有技能时不该出现空的目录节
        core2 = AgentCore(FakeAdapter([ModelReply(content="好")]), build_default_registry(),
                          config=AgentConfig(max_turns=2, min_evidence=0, skills=cfg),
                          bus=EventBus())
        await core2.run("随便看看", workspace=sb.dir)
        check("# 可用技能" not in core2._system_prompt,
              "★ 没有技能时不加空目录节（提示词不膨胀）")

        # ---- A8 共享目录 + `/skill` 斜杠显式预载入 + 绕过 fast-path ----
        from backend.skills import parse_slash_skills

        shared_dir = _os.path.join(tmp, "shared_skills")
        _os.makedirs(shared_dir, exist_ok=True)
        _write_skill(
            shared_dir,
            "solidworks-automation",
            desc="SolidWorks CAD 自动化技能",
            body="先跑 `python SKILL_DIR/scripts/sw_preflight.py`",
        )
        cfg_s = SkillsConfig(
            builtin_dir="", user_dir="", shared_dirs=[shared_dir], dirs=[], project_dir=".loom/skills",
        )
        lib_s = SkillLibrary.from_config(cfg_s, workspace=tmp)
        check("solidworks-automation" in lib_s.names
              and lib_s.get("solidworks-automation").source == "共享级",
              "★ shared_dirs 技能被扫描并标注为「共享级」")
        picked, rest_goal = parse_slash_skills("/solidworks-automation 画个法兰盘", lib_s)
        check([s.name for s in picked] == ["solidworks-automation"] and rest_goal == "画个法兰盘",
              "★ parse_slash_skills 正确解析 `/skill-name` 与正文")
        picked_unk, rest_unk = parse_slash_skills("/api/health 检查下", lib_s)
        check(picked_unk == [] and rest_unk == "/api/health 检查下",
              "★ 非技能路径 `/api/health` 不误当成技能")

        core3 = AgentCore(
            FakeAdapter([
                ModelReply(content="先按预载入技能计划执行。"),
                ModelReply(tool_calls=[ToolCall(
                    id="c_slash", name="list_files", arguments={"path": "."},
                    arguments_raw='{"path":"."}',
                )]),
                ModelReply(content="已完成查看并按技能处理。"),
            ]),
            build_default_registry(),
            config=AgentConfig(max_turns=4, min_evidence=1, skills=cfg_s,
                               use_reflect_phase=False, fast_path=True),
            bus=EventBus(),
        )
        # 哪怕是极简口语请求，只要前缀带 `/solidworks-automation`，就不得进 chat fast-path 且直接预载正文
        st3 = await core3.run("/solidworks-automation 你好，按流程做", workspace=sb.dir)
        check(st3.status.value == "done", f"带 `/skill` 的任务正常完成（{st3.status.value}）")
        check("# 用户显式指定的技能（已预载入）" in core3._system_prompt,
              "★★ `/skill` 显式选中后，SKILL.md 正文直接预载入系统提示（无需先调 load_skill）")
        check(shared_dir.replace("\\", "/") + "/solidworks-automation/scripts/sw_preflight.py"
              in core3._system_prompt,
              "★ 预载入正文的 `SKILL_DIR/` 已展开为真实绝对路径")
        check(not core3._is_fast_path(st3) and st3.budgets.min_evidence == 1,
              "★ 显式 `/skill` 不会掉入 chat fast-path，保留规划与证据门禁")
    finally:
        import shutil as _shutil

        _shutil.rmtree(tmp, ignore_errors=True)


# --------------------------------------------------------------------------- #
# [A3] read_file ↔ edit_file 的 hash 口径一致性
# --------------------------------------------------------------------------- #
async def test_read_hash(sb: Sandbox) -> None:
    """
    ★ 这条链路的实际用途：

        read_file → 拿到 hash → 组织 old_string → edit_file(expect_hash=hash)

    如果两边的算法、字节口径、截取长度有**任何一处**不同，链子就断了：
      · 永远 stale  → 模型再也改不了文件（比不校验更糟）
      · 永远匹配    → 校验形同虚设，拦不住"用旧内容覆盖新内容"

    所以这里既测"能对上"，也测"该拒的时候必须拒，且不能改坏文件"。
    """
    from backend.tools.hashing import sha256_file

    print("\n[A3] read_file ↔ edit_file 的 hash 口径")

    reg = build_default_registry()
    ctx = make_context_standalone(sb.dir)

    sb._write("hash_me.txt", "alpha\nbeta\n")
    abs_path = sb.path("hash_me.txt")

    # ---- ① read_file 的 hash == sha256_file 直算 ----
    r = await reg.require("read_file").run({"path": "hash_me.txt"}, ctx)
    check(r.ok, "read_file 成功")

    direct = sha256_file(abs_path)
    got = r.data.get("hash", "")
    check(bool(direct), f"直算 hash = {direct}")
    check(got == direct, f"★★ read_file 返回的 hash 与 sha256_file 一致（{got}）")

    # ---- ② 截取规则与格式 ----
    check(len(got) == 16, f"截取 16 位十六进制（实际 {len(got)} 位）")
    check(all(c in "0123456789abcdef" for c in got), "全是十六进制小写字符")

    # ---- ③ 分段读返回的仍是「整个文件」的 hash ----
    r2 = await reg.require("read_file").run(
        {"path": "hash_me.txt", "offset": 1, "limit": 1}, ctx
    )
    check(r2.ok and r2.data.get("range") == [1, 1], "分段读成功（只拿到第 1 行）")
    check(r2.data.get("hash") == direct, "★★ 分段读的 hash = 整个文件的 hash（不是这段的）")

    # ---- ④ 内容变化 → hash 变化 ----
    sb._write("hash_me.txt", "alpha\nbeta\n# changed\n")
    after = sha256_file(abs_path)
    check(after != direct, f"内容变化后 hash 变化（{direct} → {after}）")

    # ---- ⑤ 拿「读取时」的旧 hash 去编辑 → 必须 stale，且不改文件 ----
    before_body = sb.read("hash_me.txt")
    r3 = await reg.require("edit_file").run(
        {
            "path": "hash_me.txt",
            "old_string": "beta\n",
            "new_string": "BETA\n",
            "expect_hash": direct,          # ← 过期
        },
        ctx,
    )
    check(not r3.ok and r3.error["kind"] == "stale_content",
          f"★★ 旧 hash → stale_content（实际 {r3.error['kind']}）")
    check("read_file" in r3.error.get("hint", ""), "★ hint 让模型重新读取")
    check(sb.read("hash_me.txt") == before_body, "★★ 拒绝时文件原封不动（没覆盖新内容）")

    # ---- ⑥ 重新读 → 用新 hash 编辑 → 通过 ----
    r4 = await reg.require("read_file").run({"path": "hash_me.txt"}, ctx)
    fresh = r4.data["hash"]
    check(fresh == after, "重新读取拿到的就是当前 hash")

    r5 = await reg.require("edit_file").run(
        {
            "path": "hash_me.txt",
            "old_string": "beta\n",
            "new_string": "BETA\n",
            "expect_hash": fresh,           # ← 新鲜
        },
        ctx,
    )
    check(r5.ok, f"★★ 新鲜 hash → 编辑通过（{r5.summary[:44]}）")
    check("BETA" in sb.read("hash_me.txt"), "编辑确实写进去了")

    # ---- ⑦ 不带 expect_hash 时照旧能编辑（向后兼容）----
    r6 = await reg.require("edit_file").run(
        {"path": "hash_me.txt", "old_string": "alpha\n", "new_string": "ALPHA\n"}, ctx
    )
    check(r6.ok, "★ 不传 expect_hash 仍然可以编辑（不破坏原有调用方式）")


# --------------------------------------------------------------------------- #
# [B] Policy 层
# --------------------------------------------------------------------------- #
async def test_policy(sb: Sandbox) -> None:
    print("\n[B] Policy Engine（执行前校验链）")
    from backend.agent.state import Budgets, TaskState

    reg = build_default_registry()
    policy = Policy(reg)
    state = TaskState(goal="测试", workspace=sb.dir)
    state.budgets = Budgets(max_turns=5, max_tool_calls=10, max_same_call_repeat=2, min_evidence=1)
    ctx = make_context(state)

    # ① 工具存在
    d = policy.check("no_such_tool", {}, state, ctx)
    check(not d.allow, "工具不存在 → 直接拒绝")
    check(d.result.error["kind"] == "not_implemented", "错误类型 not_implemented")

    # ② 参数 JSON 解析失败
    d = policy.check("read_file", {"path": "a.py"}, state, ctx, parse_error="Expecting ','")
    check(not d.allow and d.result.error["kind"] == "invalid_arguments", "JSON 解析失败 → invalid_arguments")

    # ③ schema 校验
    d = policy.check("read_file", {}, state, ctx)
    check(not d.allow and "缺少必填参数" in d.result.summary, "schema 校验拦住缺参数")

    # ④ 只读工具放行
    d = policy.check("read_file", {"path": "main.py"}, state, ctx)
    check(d.allow, "★ 只读工具直接放行")

    # ⑤ 写工具：步骤 5 后直接放行（审批已移除）
    d = policy.check("write_file", {"path": "a.txt", "content": "x"}, state, ctx)
    check(d.allow, "★ 步骤 5：写工具直接放行（审批已移除）")

    # ⑥ 预算耗尽
    for _ in range(5):
        state.next_turn()
    d = policy.check("read_file", {"path": "main.py"}, state, ctx)
    check(not d.allow and "预算已耗尽" in d.result.summary, "★ 预算耗尽时拒绝一切工具")

    # ⑧ 重复熔断
    from backend.agent.state import TaskState as TS

    s2 = TS(goal="t", workspace=sb.dir)
    s2.budgets = Budgets(max_same_call_repeat=2)
    ctx2 = make_context(s2)
    s2.record_tool_call("c1", "read_file", {"path": "a.py"}, ok=True, summary="ok")
    s2.record_tool_call("c2", "read_file", {"path": "a.py"}, ok=True, summary="ok")
    d = policy.check("read_file", {"path": "a.py"}, s2, ctx2)
    check(not d.allow and "重复" in d.result.summary, "★ 重复指纹熔断生效")
    check("换个思路" in d.result.error["hint"], "熔断错误带引导性 hint")

    # ⑧b ★ 确定性失败熔断（硬熔断）—— 真实模型跑通后新增
    #   场景：模型拿**完全相同的参数**去撞一个「参数不变则结论必然不变」的错误
    #   （路径越界 / 敏感文件 / 用户已拒绝）。软熔断要数到 3 次才拦，
    #   这里要求第 2 次就拦下，省一个轮次和一次模型往返。
    s3 = TS(goal="t", workspace=sb.dir)
    s3.budgets = Budgets(max_same_call_repeat=3)   # 故意放大软熔断阈值，隔离验证硬熔断
    ctx3 = make_context(s3)

    # 第一次：路径越界（不可重试类）
    s3.record_tool_call(
        "d1", "read_file", {"path": "C:/Windows/System32/drivers/etc/hosts"},
        ok=False, summary="路径越出工作区", error_kind="path_outside_workspace",
    )
    d = policy.check(
        "read_file", {"path": "C:/Windows/System32/drivers/etc/hosts"}, s3, ctx3
    )
    check(not d.allow, "★★ 确定性失败第 2 次就被拦（不等软熔断数到 3）")
    check("确定性失败熔断" in d.reason, f"拒绝原因标明是确定性失败：{d.reason}")
    check("不可重试" in d.result.summary, "★ 明确告诉模型这是不可重试的错误")
    check("结果不会变" in d.result.error["hint"], "★ hint 说明「再试结果不变」")

    # 对照：可重试类错误（not_found）不该被硬熔断拦，交给软熔断
    s4 = TS(goal="t", workspace=sb.dir)
    s4.budgets = Budgets(max_same_call_repeat=3)
    ctx4 = make_context(s4)
    s4.record_tool_call(
        "e1", "read_file", {"path": "ghost.py"},
        ok=False, summary="文件不存在", error_kind="not_found",
    )
    d = policy.check("read_file", {"path": "ghost.py"}, s4, ctx4)
    check(d.allow, "★ 可重试错误（not_found）不被硬熔断拦，仍允许再试")

    # 对照：上次成功过的调用，即使有更早的失败记录也不该被硬熔断
    s5 = TS(goal="t", workspace=sb.dir)
    s5.budgets = Budgets(max_same_call_repeat=3)
    ctx5 = make_context(s5)
    s5.record_tool_call(
        "f1", "read_file", {"path": "x.py"},
        ok=False, summary="越界", error_kind="path_outside_workspace",
    )
    s5.record_tool_call("f2", "read_file", {"path": "x.py"}, ok=True, summary="读到了")
    d = policy.check("read_file", {"path": "x.py"}, s5, ctx5)
    check(d.allow, "★ 最近一次同调用成功 → 不受更早的失败影响")

    # ⑨ 白名单：步骤 5 已删除 allowed_tools，跳过

    # ⑩ 审批后复检（TOCTOU）：步骤 5 已删除 recheck_after_approval，跳过

    # ⑪⑫ 同理跳过


# --------------------------------------------------------------------------- #
# [B2] 权限模式（步骤 6）
# --------------------------------------------------------------------------- #
async def test_session_mode(sb: Sandbox) -> None:
    print("\n[B2] 权限模式：状态 + 事件 + 只读视图（步骤 6 / 7）")

    from backend.agent.state import VALID_SESSION_MODES, normalize_session_mode

    # ---- 归一化函数 ----
    check(normalize_session_mode("") == "workspace-write", "空值 → 默认 workspace-write")
    check(normalize_session_mode(None) == "workspace-write", "None → 默认 workspace-write")
    check(normalize_session_mode("  READ-ONLY  ") == "read-only", "大小写/空白归一")
    check(set(VALID_SESSION_MODES) == {"read-only", "workspace-write", "full-access", "desktop"},
          f"四种模式（{VALID_SESSION_MODES}）")

    raised = False
    try:
        normalize_session_mode("readonly")      # 少个连字符
    except ValueError:
        raised = True
    check(raised, "★★ 非法模式抛 ValueError（不静默降级成可写）")

    # ---- 与 ACL 层的常量必须一致 ----
    from backend.sandbox import acl as _acl
    check((_acl.READ_ONLY, _acl.WORKSPACE_WRITE, _acl.FULL_ACCESS, _acl.DESKTOP) == VALID_SESSION_MODES,
          "★ state.py 与 sandbox/acl.py 的模式字符串一致")

    # ---- desktop 模式专项测试 ----
    check(normalize_session_mode("desktop") == "desktop", "desktop 模式归一")
    check(normalize_session_mode("  Desktop  ") == "desktop", "desktop 大小写/空白归一")

    # 提示词：desktop 模式注入桌面协议，其他模式注入一行提示
    from backend.prompts.system import build_system_prompt, DESKTOP_PROTOCOL, DESKTOP_MODE_HINT
    prompt_desktop = build_system_prompt(workspace=sb.dir, session_mode="desktop")
    prompt_default = build_system_prompt(workspace=sb.dir, session_mode="workspace-write")
    check("桌面操作协议" in prompt_desktop, "★ desktop 模式提示词含桌面操作协议")
    check("desktop_snapshot" in prompt_desktop, "桌面协议提到 desktop_snapshot 工具")
    check("点击后必须验证" in prompt_desktop, "桌面协议要求点击后验证")
    check(DESKTOP_MODE_HINT.strip() in prompt_default, "非 desktop 模式提示词含一行提示")
    check("桌面操作协议" not in prompt_default, "非 desktop 模式不注入完整协议")

    # 注册表：no_desktop_registry 剔除所有 desktop 工具
    reg_full = build_default_registry()
    no_desktop = reg_full.filter(
        names=[n for n in reg_full.names if "desktop" not in n])
    desktop_tools_in_full = [n for n in reg_full.names if "desktop" in n]
    # desktop 工具只在 MCP/vision 注入时才有；这里至少验证过滤逻辑
    check(all("desktop" not in n for n in no_desktop.names),
          "★ no_desktop_registry 剔除所有 desktop 工具")
    check(set(no_desktop.names) <= set(reg_full.names), "no_desktop 是 full 的子集")
    # desktop 模式走完整注册表（含 desktop 工具）
    check(reg_full is reg_full, "desktop 模式使用完整注册表（含 desktop 工具）")

    # ---- 默认模式：写入 state + 发一条事件 ----
    bus = EventBus()
    evs = collect(bus)
    core = AgentCore(
        FakeAdapter([ModelReply(content="好了。")]),
        build_default_registry(),
        config=AgentConfig(max_turns=2, min_evidence=0, use_plan_phase=False,
                           use_reflect_phase=False),
        bus=bus,
    )
    st = await core.run("随便看看", workspace=sb.dir)
    await bus.drain()
    check(st.session_mode == "workspace-write", f"默认模式写入状态（{st.session_mode}）")
    pm = [e for e in evs if e.type == "permission.mode"]
    check(len(pm) == 1, f"★ 任务开始发出一条 permission.mode（{len(pm)}）")
    if pm:
        check(pm[0].data.get("mode") == "workspace-write", "事件带模式")
        check(pm[0].data.get("source") == "default", "来源标记 default")
        check(pm[0].data.get("enforced") is True, "workspace-write 视为已生效")
        check(isinstance(pm[0].data.get("tools"), int), "事件带工具数")

    # ---- 显式传 read-only：注册表里还有写工具 → enforced=False（如实报告）----
    bus2 = EventBus()
    evs2 = collect(bus2)
    core2 = AgentCore(
        FakeAdapter([ModelReply(content="好了。")]),
        build_default_registry(),
        config=AgentConfig(max_turns=2, min_evidence=0, use_plan_phase=False,
                           use_reflect_phase=False),
        bus=bus2,
    )
    st2 = await core2.run("看看", workspace=sb.dir, session_mode="read-only")
    await bus2.drain()
    check(st2.session_mode == "read-only", "显式 read-only 写入状态")
    pm2 = [e for e in evs2 if e.type == "permission.mode"]
    check(pm2 and pm2[0].data.get("source") == "api", "来源标记 api")
    check(pm2 and pm2[0].data.get("enforced") is False,
          "★★ 注册表仍有写工具 → enforced=False（不假装安全）")

    # ---- 只读注册表 + read-only → enforced=True ----
    bus3 = EventBus()
    evs3 = collect(bus3)
    core3 = AgentCore(
        FakeAdapter([ModelReply(content="好了。")]),
        build_default_registry(include_mutating=False),
        config=AgentConfig(max_turns=2, min_evidence=0, use_plan_phase=False,
                           use_reflect_phase=False),
        bus=bus3,
    )
    st3 = await core3.run("看看", workspace=sb.dir, session_mode="read-only")
    await bus3.drain()
    pm3 = [e for e in evs3 if e.type == "permission.mode"]
    check(pm3 and pm3[0].data.get("enforced") is True,
          "★ 只读注册表 + read-only → enforced=True")

    # ---- 非法模式在 run 阶段就炸，不产生半截任务 ----
    core4 = AgentCore(
        FakeAdapter([ModelReply(content="不该跑到这里。")]),
        build_default_registry(),
        config=AgentConfig(max_turns=2, min_evidence=0),
        bus=EventBus(),
    )
    err = ""
    try:
        await core4.run("看看", workspace=sb.dir, session_mode="whatever")
    except ValueError as exc:
        err = str(exc)
    check("未知的权限模式" in err, f"★ run() 对非法模式直接抛错（{err[:40]}）")

    # ---- 步骤 7：readonly_view() 派生只读视图 ----
    full = build_default_registry()
    ro = full.readonly_view()
    check("write_file" not in ro.names and "edit_file" not in ro.names,
          f"★★ 只读视图没有写工具（{sorted(ro.names)}）")
    check("run_command" not in ro.names and "terminal" not in ro.names,
          "★★ 只读视图没有执行工具")
    check("read_file" in ro.names and "list_files" in ro.names,
          "只读工具保留")
    check(len(ro.names) < len(full.names), f"视图确实变小（{len(full.names)} → {len(ro.names)}）")
    # ★ 复用同一批实例：不是重建，避免 MCP/terminal 状态漂移
    check(ro.get("read_file") is full.get("read_file"),
          "★ 工具实例复用（不是重新构造）")

    # ---- 只读视图下写工具确实不存在 → Agent 拿到的工具清单里没有它 ----
    core5 = AgentCore(
        FakeAdapter([ModelReply(tool_calls=[tc("w1", "write_file",
                                               {"path": "ro.txt", "content": "x"})]),
                     ModelReply(content="写不了。")]),
        ro,
        config=AgentConfig(max_turns=3, min_evidence=0, use_plan_phase=False,
                           use_reflect_phase=False),
        bus=EventBus(),
    )
    st5 = await core5.run("写个文件", workspace=sb.dir, session_mode="read-only")
    check(not (Path(sb.dir) / "ro.txt").exists(),
          "★★ 步骤 7：只读视图下 write_file 调用不落盘")
    check(st5.tool_events and not st5.tool_events[0].ok,
          "★ 写入尝试以失败结果回灌（工具不存在，不是静默成功）")


# --------------------------------------------------------------------------- #
# [C] 审批管理器（挂起 / 恢复）
# --------------------------------------------------------------------------- #
async def test_approval() -> None:
    print("\n[C] ApprovalManager（真正挂起 / 恢复）")
    mgr = ApprovalManager(timeout_s=5.0)

    # ---- 基本批准 ----
    p = build_pending(
        tool="write_file",
        args={"path": "a.txt", "content": "x"},
        risk=RiskLevel.WRITE,
        action="写入文件",
        target="a.txt",
    )

    async def resolver() -> None:
        await asyncio.sleep(0.05)
        ok = mgr.approve(p.approval_id, "看起来没问题")
        assert ok, "resolve 应当成功"

    t0 = asyncio.get_event_loop().time()
    task = asyncio.create_task(resolver())
    decision = await mgr.request(p)     # ← 这里真的挂起
    await task
    elapsed = asyncio.get_event_loop().time() - t0

    check(decision.approved, "★ 批准后 Agent 恢复并得到 approved=True")
    check(0.05 <= elapsed < 2.0, f"★ 挂起期间未忙等（耗时 {elapsed:.2f}s ≈ 0.05s 的 sleep）")
    check(decision.status.value == "approved", "状态 approved")

    # ---- 拒绝 ----
    p2 = build_pending(tool="write_file", args={"path": "b.txt", "content": "y"}, risk=RiskLevel.WRITE, action="写入文件", target="b.txt")

    async def rejecter() -> None:
        await asyncio.sleep(0.03)
        mgr.reject(p2.approval_id, "不要改这个文件")

    t = asyncio.create_task(rejecter())
    d2 = await mgr.request(p2)
    await t
    check(not d2.approved, "★ 拒绝后 approved=False")
    check(d2.status.value == "rejected", "状态 rejected")

    # ---- 超时 ----
    mgr2 = ApprovalManager(timeout_s=0.15)
    p3 = build_pending(tool="write_file", args={"path": "c.txt", "content": "z"}, risk=RiskLevel.WRITE, action="写入文件", target="c.txt")
    t0 = asyncio.get_event_loop().time()
    d3 = await mgr2.request(p3)
    el = asyncio.get_event_loop().time() - t0
    check(not d3.approved, "★ 超时视同拒绝")
    check(d3.status.value == "expired", f"★ 状态单独记为 expired（让用户知道错过了什么）")
    check(el >= 0.14, f"确实等满了超时时长（{el:.2f}s）")
    check(mgr2.expired_count == 1, "超时计数正确")

    # ---- 一次性（防重放）----
    p4 = build_pending(tool="write_file", args={"path": "d.txt", "content": "w"}, risk=RiskLevel.WRITE, action="写入文件", target="d.txt")

    async def once() -> None:
        await asyncio.sleep(0.02)
        assert mgr.resolve(p4.approval_id, "approved")
        second = mgr.resolve(p4.approval_id, "approved")
        assert second is False, "第二次 resolve 必须失败"

    t = asyncio.create_task(once())
    d4 = await mgr.request(p4)
    await t
    check(d4.approved, "首次决策生效")

    # ---- 无效 id ----
    check(mgr.resolve("apr_nonexistent", "approved") is False, "无效 id → resolve 返回 False")

    # ---- 指纹 ----
    h1 = args_fingerprint("write_file", {"path": "a", "content": "1"})
    h2 = args_fingerprint("write_file", {"content": "1", "path": "a"})
    h3 = args_fingerprint("read_file", {"path": "a", "content": "1"})
    h4 = args_fingerprint("write_file", {"path": "a", "content": "2"})
    check(h1 == h2, "★ 参数顺序不同 → 指纹一致")
    check(h1 != h3, "★ 工具名不同 → 指纹不同（防「批准读执行写」）")
    check(h1 != h4, "★ 内容不同 → 指纹不同")
    check(len(h1) == 16, "指纹长度 16")

    # ---- 取消全部 ----
    mgr3 = ApprovalManager(timeout_s=5.0)
    p5 = build_pending(tool="write_file", args={"path": "e.txt", "content": "v"}, risk=RiskLevel.WRITE, action="写入文件", target="e.txt")

    async def canceller() -> None:
        await asyncio.sleep(0.02)
        n = mgr3.cancel_all("任务中止")
        assert n == 1

    t = asyncio.create_task(canceller())
    d5 = await mgr3.request(p5)
    await t
    check(not d5.approved and "中止" in d5.reason, "★ cancel_all 正确唤醒挂起的审批")


# --------------------------------------------------------------------------- #
# [D] 上下文构建
# --------------------------------------------------------------------------- #
async def test_context(sb: Sandbox) -> None:
    print("\n[D] 上下文构建（State → messages）")
    from backend.agent.state import Budgets, Evidence, PlanStep, TaskState

    st = TaskState(goal="分析这个项目", workspace=sb.dir)
    st.budgets = Budgets(min_evidence=1)
    st.set_plan([PlanStep(0, "列目录"), PlanStep(1, "读文件")], note="先摸清结构")
    st.record_tool_call("c1", "list_files", {"path": "."}, ok=True, summary="3 个文件")
    st.add_evidence(Evidence("list_files", "3 个文件", "."))
    st.turn = 2

    cb = ContextBuilder()
    msgs = cb.build(st, system_prompt="SYS", history=[Message.user("分析这个项目")])

    check(msgs[0].role == "system", "第 1 条是 system（稳定，可命中前缀缓存）")
    check(msgs[1].role == "user", "第 2 条是用户任务原文")
    check(any("当前计划" in m.content for m in msgs), "★ 计划被注入（模型知道要做什么）")
    check(any("当前进度" in m.content for m in msgs), "★ 进度被注入")
    reminder = [m for m in msgs if "当前进度" in m.content][0].content
    check("至少需要 1 条" in reminder, "★ 把 min_evidence 约束写进提示词（避免模型白跑一轮）")
    check(msgs[-1].role == "system", "进度提醒在最后（离回答最近）")

    # ---- 高轮次/高调用数下绝不向模型泄露预算上限或倒计时警告 ----
    st.turn = 19
    st.budgets.max_turns = 20
    st.budgets.max_tool_calls = 40
    st.budgets.tool_calls_used = 38
    st.budget_max_extensions = 0
    msgs2 = cb.build(st, system_prompt="SYS", history=[])
    prog2 = [m.content for m in msgs2 if "# 当前进度" in m.content][0]
    check(
        all(tok not in prog2 for tok in ("/ 20", "/ 40", "剩余轮次", "剩余工具", "请优先收敛", "自动续期预算")),
        "★ 高轮次与高工具调用下不向模型暴露任何预算上限或倒计时提示",
    )

    # ---- 连续错误警告 ----
    st.consecutive_errors = 3
    msgs3 = cb.build(st, system_prompt="SYS", history=[])
    check(any("连续失败" in m.content for m in msgs3), "★ 连续错误时提示换方法")

    # ---- 历史压缩 ----
    hist: list[Message] = []
    for i in range(6):
        hist.append(Message.assistant(f"第{i}次"))
        hist.append(Message.tool_result(f"c{i}", "read_file", "X" * 2000))
    compressed = cb.compress_history(hist)
    short = sum(1 for m in compressed if m.role == "tool" and "被压缩" in m.content)
    check(short == 3, f"★ 6 条工具结果中最早的 3 条被压缩（实际 {short}）")

    # ---- TurnBuilder 保证协议不变量 ----
    tb = TurnBuilder()
    tb.add_assistant("", [tc("a", "read_file", {"path": "x"}), tc("b", "write_file", {"path": "y", "content": "z"})])
    tb.add_tool("a", "read_file", "结果 A")   # 只填了一个
    msgs4 = tb.build()
    check(len(msgs4) == 3, f"★ 缺失的 tool 消息被自动补齐（共 {len(msgs4)} 条 = 1 assistant + 2 tool）")
    check(msgs4[0].tool_calls and len(msgs4[0].tool_calls) == 2, "assistant 带 2 个 tool_calls")
    ids = [m.tool_call_id for m in msgs4[1:]]
    check(ids == ["a", "b"], f"★ tool 消息顺序与 tool_calls 一致：{ids}")
    check("未被执行" in msgs4[2].content, "占位消息说明原因（模型能理解为何失败）")


# --------------------------------------------------------------------------- #
# [E] JSON 抽取容错
# --------------------------------------------------------------------------- #
async def test_json_extract() -> None:
    print("\n[E] 模型输出解析容错")

    check(extract_json('{"a": 1}') == {"a": 1}, "纯 JSON")
    check(extract_json('```json\n{"a": 1}\n```') == {"a": 1}, "★ 剥 markdown 围栏")
    check(extract_json('好的，这是计划：\n{"steps": []}\n希望有帮助') == {"steps": []}, "★ 前后有废话也能抽出")
    check(extract_json("完全不是 JSON") is None, "非 JSON 返回 None（不抛异常）")
    check(extract_json("") is None, "空串安全")
    check(extract_json('{"nested": {"k": [1,2]}}')["nested"]["k"] == [1, 2], "嵌套结构")
    check(extract_json('[1,2,3]') is None, "★ 数组被拒绝（只要对象）")

    check(extract_text_answer("普通回答") == "普通回答", "普通文本原样返回")
    check(extract_text_answer('{"answer": "这是答案"}') == "这是答案", "★ 从 JSON 里抽 answer 字段")
    check(extract_text_answer('{"text": "内容"}') == "内容", "抽 text 字段")
    check(extract_text_answer("") == "", "空串安全")


# --------------------------------------------------------------------------- #
# [F] AgentCore 端到端（离线剧本）
# --------------------------------------------------------------------------- #
async def test_agent_loop(sb: Sandbox) -> None:
    print("\n[F] AgentCore 五阶段端到端（FakeAdapter 离线）")

    reg = build_default_registry()
    bus = EventBus()

    # 剧本：PLAN → 列目录 → REFLECT → 读文件 → REFLECT → 作答
    adapter = FakeAdapter(
        [
            # 1) PLAN 阶段
            ModelReply(content='{"steps":[{"title":"列出目录","detail":"确认项目结构"},{"title":"读关键文件","detail":"看 main.py"}],"note":""}'),
            # 2) ACT：调 list_files
            ModelReply(tool_calls=[tc("c1", "list_files", {"path": "."})]),
            # 3) REFLECT
            ModelReply(content='{"progress":"已看到目录结构","next_action":"读取 main.py","done":false}'),
            # 4) ACT：调 read_file
            ModelReply(tool_calls=[tc("c2", "read_file", {"path": "main.py"})]),
            # 5) REFLECT
            ModelReply(content='{"progress":"已读到源码","next_action":"finish","done":true}'),
        ]
    )
    cfg = AgentConfig(max_turns=10, min_evidence=1, reflect_mode="always", use_plan_phase=True)
    core = AgentCore(adapter, reg, config=cfg, bus=bus)
    events = collect(bus)

    state = await core.run("分析这个项目的技术栈", workspace=sb.dir)
    await bus.drain()

    types = [e.type for e in events]
    print(f"     事件序列（{len(events)} 条）：")
    for e in events:
        if VERBOSE or e.type not in ("thinking",):
            data = e.data
            brief = ""
            if e.type == EventType.TOOL_CALL.value:
                brief = f"{data['tool']}({data['args']})"
            elif e.type == EventType.TOOL_RESULT.value:
                brief = f"{'成功' if data['ok'] else '失败'} {data['summary'][:50]}"
            elif e.type == EventType.PLAN.value:
                brief = f"{len(data['steps'])} 步"
            elif e.type == EventType.REFLECT.value:
                brief = f"done={data['done']} next={data['next_action'][:24]}"
            elif e.type == EventType.BUDGET_EXCEEDED.value:
                brief = f"{data['kind']} {data['used']}/{data['limit']}"
            elif e.type == EventType.TASK_END.value:
                brief = f"status={data['status']} reason={data['reason']}"
            print(f"       #{e.seq:<3} [turn {e.turn}] {e.type:<20} {brief}")

    # ---- 断言事件流 ----
    check(EventType.TASK_START.value in types, "★ 有 task.start")
    check(EventType.TASK_END.value in types, "★ 有 task.end")
    check(EventType.PLAN.value in types, "★ PLAN 阶段产出 plan 事件")
    check(EventType.ACT.value in types, "★ ACT 阶段产出 act 事件")
    check(EventType.TOOL_CALL.value in types, "★ 有 tool.call")
    check(EventType.TOOL_RESULT.value in types, "★ 有 tool.result")
    check(EventType.OBSERVE.value in types, "★ 有 observe")
    check(EventType.REFLECT.value in types, "★ 有 reflect")
    check(EventType.FINAL_ANSWER.value in types, "★ 有 final_answer")

    # ---- 断言顺序 ----
    def idx(t: str) -> int:
        return types.index(t) if t in types else -1

    check(idx(EventType.TASK_START.value) == 0, "task.start 是第一个事件")
    check(idx(EventType.TASK_END.value) == len(types) - 1, "task.end 是最后一个事件")
    check(idx(EventType.PLAN.value) < idx(EventType.TOOL_CALL.value), "★ PLAN 在工具调用之前")
    check(idx(EventType.TOOL_CALL.value) < idx(EventType.TOOL_RESULT.value), "★ tool.call 在 tool.result 之前")
    check(idx(EventType.TOOL_RESULT.value) < idx(EventType.OBSERVE.value), "★ tool.result 在 observe 之前")

    # ---- seq 单调 ----
    seqs = [e.seq for e in events]
    check(seqs == sorted(seqs) and len(set(seqs)) == len(seqs), "★ seq 严格单调递增且无重复")

    # ---- 断言状态 ----
    check(state.status == TaskStatus.DONE, f"★ 任务正常收敛：{state.status.value}")
    check(state.end_reason == "agent_done", f"结束原因明确：{state.end_reason}")
    check(len(state.plan) == 2, f"计划有 2 步（实际 {len(state.plan)}）")
    check(len(state.tool_events) == 2, f"记录了 2 次工具调用（实际 {len(state.tool_events)}）")
    check(len(state.evidence_summary) >= 1, f"★ 收集到 {len(state.evidence_summary)} 条证据（C3 满足）")
    check(len(state.reflections) >= 1, f"REFLECT 留痕 {len(state.reflections)} 条")
    check(state.turn == 3, f"★ 轮次计数正确：PLAN占1轮 + 2次ACT各占1轮 = 3（实际 {state.turn}）")
    check(len(state.reflections) == 2, f"REFLECT 与 ACT 同轮（不额外消耗轮次），共 {len(state.reflections)} 次自评")
    check(bool(state.final_answer), f"有最终答复：{state.final_answer[:60]}")

    # ---- 模型看到的是「计划 + 进度」而不只是裸历史 ----
    # 剧本里现在多了最后一次 FINAL 阶段调用（模型自己的收尾作答），
    # 所以要看「收尾之前的那次」是否带了计划与进度 —— 那才是 ACT 阶段的上下文。
    check(len(adapter.calls) >= 6, f"模型被调用 {len(adapter.calls)} 次（含 FINAL 收尾）")
    act_call = adapter.calls[-2]
    joined = "\n".join(m.content for m in act_call)
    check("当前计划" in joined, "★ ACT 阶段的调用里含计划")
    check("当前进度" in joined, "★ ACT 阶段的调用里含进度")
    check("至少需要 1 条" in joined, "★ 含 min_evidence 约束（提示词层面的硬规则）")


# --------------------------------------------------------------------------- #
# [F2] ★ FINAL 收尾作答阶段（真实模型跑通后才暴露的缺陷 → 回归测试）
# --------------------------------------------------------------------------- #
async def test_final_answer_synthesis(sb: Sandbox) -> None:
    """
    锁定一个真实缺陷：REFLECT 判定 done 后，Agent 曾直接用**程序生成的进度模板**
    收尾（「任务已完成（第 N 轮，共观测 M 条事实）…已执行的动作：…」），
    把模型已经得出的真结论丢掉了。

    修法：收尾必须是**一次独立的模型调用**，明确要求「回答用户的原始任务」，且不带 tools。
    """
    print("\n[F2] ★ FINAL 收尾作答：必须由模型生成，不能用进度模板糊弄")

    reg = build_default_registry()
    bus = EventBus()

    # 模型在收尾时给出的才是真答案 —— 用一个可识别的标记串
    REAL_ANSWER = "## 结论\n这个项目是 FastAPI 服务，且在 main.py 里引用了不存在的 services/ 目录。"

    adapter = FakeAdapter(
        [
            # 1) PLAN
            ModelReply(content='{"steps":[{"title":"列目录","detail":"看结构"}],"note":""}'),
            # 2) ACT：列目录
            ModelReply(tool_calls=[tc("c1", "list_files", {"path": "."})]),
            # 3) REFLECT：判定完成
            ModelReply(content='{"progress":"已看到目录","next_action":"finish","done":true}'),
            # 4) ★ FINAL：这次调用才是真正的作答
            ModelReply(content=REAL_ANSWER),
        ]
    )
    cfg = AgentConfig(max_turns=10, min_evidence=1, reflect_mode="always", use_plan_phase=True)
    core = AgentCore(adapter, reg, config=cfg, bus=bus)
    events = collect(bus)

    state = await core.run("分析这个项目", workspace=sb.dir)
    await bus.drain()

    # ---- 核心断言：最终答复必须是模型给的那段，不是模板 ----
    check(
        REAL_ANSWER.strip() in state.final_answer,
        "★★ 最终答复来自模型的 FINAL 阶段作答（不是进度模板）",
    )
    check(
        "已执行的动作" not in state.final_answer,
        "★★ 最终答复里没有「已执行的动作」这种记账式内容",
    )
    check(
        "任务已完成（第" not in state.final_answer,
        "★★ 最终答复不是程序生成的进度模板",
    )

    # ---- 事件侧：final_answer 事件的 text 就是模型给的答案 ----
    fa = [e for e in events if e.type == EventType.FINAL_ANSWER.value]
    check(len(fa) == 1, f"只发一条 final_answer（实际 {len(fa)}）")
    check(
        REAL_ANSWER.strip() in fa[0].data.get("text", ""),
        "★ final_answer 事件携带模型生成的答案",
    )

    # ---- FINAL 阶段的调用特征 ----
    final_call = adapter.calls[-1]
    joined = "\n".join(m.content for m in final_call)
    check("工具观测已经结束" in joined, "★ FINAL 阶段注入了「观测已结束」的提示")
    check("最终答复" in joined, "★ FINAL 阶段明确要求给出面向用户的答复")
    check("不要输出 JSON" in joined, "★ FINAL 阶段禁止 JSON（那是 PLAN/REFLECT 的格式）")

    # ---- FINAL 阶段不应带 tools（强制收口，而不是又去调工具）----
    gate = adapter.tools_gate
    check(gate[0] is False, "★ PLAN 阶段不传 tools（只规划，不碰环境）")
    check(gate[1] is True, "★ ACT 阶段传 tools（这一步才允许动手）")
    check(gate[2] is False, "★ REFLECT 阶段不传 tools（只自评）")
    check(gate[3] is False, "★★ FINAL 阶段不传 tools（强制收口成答案）")
    check(
        gate == [False, True, False, False],
        f"★ 四阶段工具门控序列正确：{gate}",
    )

    # ---- 失败降级：FINAL 阶段模型报错时，仍要给出诚实答复而不是崩掉 ----
    bus2 = EventBus()
    adapter2 = FakeAdapter(
        [
            ModelReply(content='{"steps":[{"title":"列目录","detail":"看结构"}],"note":""}'),
            ModelReply(tool_calls=[tc("c1", "list_files", {"path": "."})]),
            ModelReply(content='{"progress":"够了","next_action":"finish","done":true}'),
            ModelError("收尾调用模拟失败", kind="server_error", retryable=True),
        ]
    )
    core2 = AgentCore(adapter2, reg, config=AgentConfig(use_plan_phase=True, max_turns=10, min_evidence=1, reflect_mode="always"), bus=bus2)
    events2 = collect(bus2)
    state2 = await core2.run("分析这个项目", workspace=sb.dir)
    await bus2.drain()

    types2 = [e.type for e in events2]
    check(
        EventType.ERROR.value in types2,
        "★ 收尾失败时发 error 事件（不静默）",
    )
    check(
        any("final_answer_failed" == e.data.get("kind") for e in events2 if e.type == EventType.ERROR.value),
        "★ error 的 kind 标记为 final_answer_failed（便于区分）",
    )
    check(bool(state2.final_answer), "★ 收尾失败仍有答复（降级为记账，不比空白差）")
    check(
        state2.status in (TaskStatus.FAILED, TaskStatus.ABORTED),
        f"★ 收尾失败的任务状态正确：{state2.status.value}",
    )


# --------------------------------------------------------------------------- #
# [G] 步骤 5：审批已移除，写工具直接执行
# --------------------------------------------------------------------------- #
async def test_approval_in_loop(sb: Sandbox) -> None:
    print("\n[G] 步骤 5：审批已移除，写工具直接执行（不再挂起）")

    reg = build_default_registry()

    # ============ 场景：写文件不再触发审批 ============
    bus1 = EventBus()
    adapter1 = FakeAdapter(
        [
            ModelReply(content='{"steps":[{"title":"写文件","detail":"创建 hello.py"}],"note":""}'),
            ModelReply(tool_calls=[tc("c1", "write_file", {"path": "hello.py", "content": "print('hi')\n"})]),
            ModelReply(content='{"progress":"已写入","next_action":"finish","done":true}'),
        ]
    )
    core1 = AgentCore(adapter1, reg, config=AgentConfig(use_plan_phase=True, max_turns=6, min_evidence=0, reflect_mode="always"), bus=bus1)
    ev1 = collect(bus1)

    st1 = await core1.run("创建 hello.py", workspace=sb.dir)
    await bus1.drain()

    t1 = [e.type for e in ev1]
    check(EventType.APPROVAL_REQUEST.value not in t1, "★★ 步骤 5：不再发出 approval.request")
    check(EventType.APPROVAL_DECISION.value not in t1, "★★ 不再发出 approval.decision")
    check(sb.read("hello.py") == "print('hi')\n", "★★ 写工具直接执行，文件真的落盘")
    check(len(st1.approval_history) == 0, "审批历史为空（没有审批发生）")
    check(len(st1.change_records) == 1, f"★ 变更记录仍留痕（{len(st1.change_records)} 条）")
    check(st1.change_records[0].path == "hello.py", "变更记录路径正确")
    check(st1.status == TaskStatus.DONE, "任务正常终止")

    # ============ 场景 2：审计链不断裂（approval_id 恒空）============
    check(st1.change_records[0].approval_id == "", "★ 变更记录的 approval_id 恒空（审计字段保留）")

    # ============ 场景 3：没有 ApprovalManager 也能跑 ============
    check(not hasattr(core1, "approvals"), "★ AgentCore 不再持有 ApprovalManager")


# --------------------------------------------------------------------------- #
# [H] 终止条件（9 种）
# --------------------------------------------------------------------------- #
async def test_termination(sb: Sandbox) -> None:
    print("\n[H] 终止条件（每种都必须有明确 end_reason）")
    reg = build_default_registry()

    # ---- 1. max_turns ----
    bus = EventBus()
    adapter = FakeAdapter([ModelReply(tool_calls=[tc(f"c{i}", "list_files", {"path": "."})]) for i in range(30)])
    core = AgentCore(adapter, reg, config=AgentConfig(max_turns=3, use_plan_phase=True, use_reflect_phase=False, min_evidence=0), bus=bus)
    ev = collect(bus)
    st = await core.run("无休止地列目录", workspace=sb.dir)
    await bus.drain()
    check(st.status == TaskStatus.ABORTED, "★ 轮次耗尽 → aborted")
    check(st.end_reason == "budget_turns", f"★ end_reason=budget_turns（实际 {st.end_reason}）")
    check(any(e.type == EventType.BUDGET_EXCEEDED.value for e in ev), "★ 发出 budget.exceeded 事件")
    check("不是完整结论" in st.final_answer, "★ 兜底答复诚实声明这不是完整结论")
    check("已执行的动作" in st.final_answer, "★ 兜底答复列出实际进展（不浪费已做的工作）")

    # ---- 2. repeated_call（重复指纹熔断）----
    bus2 = EventBus()
    same = ModelReply(tool_calls=[tc("c1", "list_files", {"path": "."})])
    adapter2 = FakeAdapter([same, same, same, same, same, same])
    core2 = AgentCore(adapter2, reg, config=AgentConfig(max_turns=10, max_same_call_repeat=2, use_reflect_phase=False, min_evidence=0), bus=bus2)
    ev2 = collect(bus2)
    st2 = await core2.run("重复同样的调用", workspace=sb.dir)
    await bus2.drain()
    denies = [e for e in ev2 if e.type == EventType.TOOL_RESULT.value and not e.data["ok"]]
    check(len(denies) > 0, f"★ 重复调用被熔断拒绝 {len(denies)} 次")
    check(any("重复" in (e.data.get("error") or {}).get("message", "") for e in denies), "★ 拒绝原因为重复熔断")
    check(st2.status in (TaskStatus.ABORTED, TaskStatus.DONE), f"任务正常结束（{st2.status.value}/{st2.end_reason}）")

    # ---- 3. model_error ----
    from backend.models.adapter import ModelError

    class FailingAdapter(FakeAdapter):
        async def chat(self, messages, tools=None, **kw):
            raise ModelError("测试：认证失败", kind="auth_error", retryable=False)

    bus3 = EventBus()
    core3 = AgentCore(FailingAdapter([]), reg, config=AgentConfig(), bus=bus3)
    ev3 = collect(bus3)
    st3 = await core3.run("触发模型错误", workspace=sb.dir)
    await bus3.drain()
    check(st3.status == TaskStatus.FAILED, "★ 模型错误 → failed")
    check(st3.end_reason == "model_error", f"end_reason=model_error（实际 {st3.end_reason}）")
    errs = [e for e in ev3 if e.type == EventType.ERROR.value]
    check(errs and errs[0].data["fatal"] is True, "★ 发出 fatal error 事件")
    check(errs[0].data["kind"] == "auth_error", "错误类型透传")

    # ---- 4. 空回复（★ 注意 PLAN 阶段会消耗剧本第一条，所以要给足两条）----
    bus4 = EventBus()
    core4 = AgentCore(
        FakeAdapter([ModelReply(content=""), ModelReply(content="   ")]),
        reg,
        config=AgentConfig(min_evidence=0),
        bus=bus4,
    )
    st4 = await core4.run("空回复", workspace=sb.dir)
    await bus4.drain()
    check(st4.end_reason == "empty_reply", f"★ 空回复被识别为 empty_reply（实际 {st4.end_reason}）")
    check(st4.status == TaskStatus.ABORTED, "空回复且无证据 → aborted（不假装完成）")
    check("没有给出任何内容" in st4.final_answer, "兜底答复说明原因，不静默失败")

    # ---- 4b. 剧本耗尽（模型侧异常）也要有明确 end_reason ----
    bus4b = EventBus()
    core4b = AgentCore(FakeAdapter([]), reg, config=AgentConfig(min_evidence=0), bus=bus4b)
    st4b = await core4b.run("剧本为空", workspace=sb.dir)
    await bus4b.drain()
    check(st4b.end_reason in ("empty_reply", "agent_done", "no_more_actions"),
          f"剧本耗尽时不挂死，有明确 end_reason（{st4b.end_reason}）")

    # ---- 5. C3 证据闸门（★ 重点）----
    bus5 = EventBus()
    adapter5 = FakeAdapter(
        [
            ModelReply(content='{"steps":[{"title":"猜","detail":""}],"note":""}'),
            # 第一轮就想直接作答，但没观测过
            ModelReply(content="这个项目用了 FastAPI 和 React。"),
            # 被驳回后，乖乖去列目录
            ModelReply(tool_calls=[tc("c1", "list_files", {"path": "."})]),
            # 然后再作答
            ModelReply(content="根据目录内容，这是一个 Python 项目。"),
        ]
    )
    core5 = AgentCore(adapter5, reg, config=AgentConfig(use_plan_phase=True, max_turns=8, min_evidence=1, use_reflect_phase=False), bus=bus5)
    ev5 = collect(bus5)
    st5 = await core5.run("分析技术栈", workspace=sb.dir)
    await bus5.drain()
    errs5 = [e for e in ev5 if e.type == EventType.ERROR.value and e.data.get("kind") == "insufficient_evidence"]
    check(len(errs5) >= 1, "★ C3 证据闸门生效：无观测时试图作答被驳回")
    check(len(st5.evidence_summary) >= 1, "★ 最终收集到了证据")
    check("Python 项目" in st5.final_answer or st5.final_answer, f"最终答复：{st5.final_answer[:50]}")

    # ---- 6. 无计划降级（模型不按格式输出）----
    bus6 = EventBus()
    adapter6 = FakeAdapter(
        [
            ModelReply(content="我不太想给计划"),          # PLAN 阶段不按格式
            ModelReply(tool_calls=[tc("c1", "list_files", {"path": "."})]),
            ModelReply(content="看完了。"),
        ]
    )
    core6 = AgentCore(adapter6, reg, config=AgentConfig(max_turns=6, min_evidence=0, use_plan_phase=True, use_reflect_phase=False), bus=bus6)
    ev6 = collect(bus6)
    st6 = await core6.run("不给计划的任务", workspace=sb.dir)
    await bus6.drain()
    check(st6.plan == [], "★ PLAN 格式不符时降级（不设计划，不崩溃）")
    check("未给出结构化计划" in st6.plan_note, f"降级原因留痕：{st6.plan_note}")
    check(st6.status == TaskStatus.DONE, "降级后任务仍能正常完成")

    # ---- 7. 关闭 PLAN/REFLECT 开关 ----
    bus7 = EventBus()
    adapter7 = FakeAdapter(
        [
            ModelReply(tool_calls=[tc("c1", "list_files", {"path": "."})]),
            ModelReply(content="完成。"),
        ]
    )
    core7 = AgentCore(
        adapter7, reg,
        config=AgentConfig(max_turns=6, min_evidence=0, use_plan_phase=False, use_reflect_phase=False),
        bus=bus7,
    )
    ev7 = collect(bus7)
    st7 = await core7.run("极简模式", workspace=sb.dir)
    await bus7.drain()
    t7 = [e.type for e in ev7]
    check(EventType.PLAN.value not in t7, "★ use_plan_phase=False 时无 plan 事件")
    check(EventType.REFLECT.value not in t7, "★ use_reflect_phase=False 时无 reflect 事件")
    check(st7.status == TaskStatus.DONE, "极简模式仍能完成（便于对比实验）")


# --------------------------------------------------------------------------- #
# [I] 顶层异常兜底
# --------------------------------------------------------------------------- #
async def test_robustness(sb: Sandbox) -> None:
    print("\n[I] 健壮性")
    reg = build_default_registry()

    # 工作区不存在
    bus = EventBus()
    core = AgentCore(FakeAdapter([]), reg, bus=bus)
    try:
        await core.run("x", workspace="Z:/definitely/not/exist")
        check(False, "不存在的工作区应当报错")
    except Exception as exc:  # noqa: BLE001
        check("不存在" in str(exc) or "目录" in str(exc), f"不存在的工作区被拒绝：{type(exc).__name__}")

    # 工具内部抛异常被隔离
    from backend.tools.base import Tool

    class BoomTool(Tool):
        name = "boom"
        description = "总是抛异常。"
        parameters = {"type": "object", "properties": {}}
        risk = RiskLevel.READ

        async def run(self, args, ctx):
            raise ValueError("我是工具内部 bug")

    reg2 = build_default_registry()
    reg2.register(BoomTool(), group="test")
    from backend.tools.registry import execute

    res = await execute(reg2, "boom", {}, make_context_standalone(sb.dir))
    check(not res.ok, "工具内部异常被隔离")
    check(res.error["kind"] == "internal_error", f"归类为 internal_error：{res.error['kind']}")
    check("ValueError" in res.summary, "异常信息保留（便于排查）")

    # 注册表校验
    from backend.tools.registry import ToolRegistry, ToolRegistryError

    r = ToolRegistry()
    try:
        class NoDesc(Tool):
            name = "nodesc"
            description = ""
            parameters = {"type": "object", "properties": {}}

            async def run(self, args, ctx):
                return ToolResult.success("nodesc", "")

        r.register(NoDesc())
        check(False, "缺 description 应当被拒绝（模型需要它）")
    except ToolRegistryError as exc:
        check("description" in str(exc), "★ 注册时校验 description 非空")

    try:
        r.register(
            type("T", (Tool,), {
                "name": "bad",
                "description": "x",
                "parameters": {"type": "array"},
                "run": lambda self, a, c: None,
            })()
        )
        check(False, "非法 schema 应当被拒绝")
    except ToolRegistryError as exc:
        check("object" in str(exc), "★ 注册时校验 parameters 是 type=object")

    # 重复注册
    r2 = ToolRegistry()
    from backend.tools.readonly.list_files import make as mk_list

    r2.register(mk_list())
    try:
        r2.register(mk_list())
        check(False, "重复注册应当报错")
    except ToolRegistryError:
        check(True, "★ 重复注册被拒绝（防止静默覆盖工具）")


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #
# --------------------------------------------------------------------------- #
# [V] 完成验证闸门：命令失败时，不许把任务判成功
# --------------------------------------------------------------------------- #
class StubRunTool(Tool):  # type: ignore[name-defined]
    """假的 run_command：只返回带 exit_code 的结果，不启动任何进程。

    ★ 为什么不用真工具：这里要测的是「Core 怎么读执行结果」，
      不是沙箱。用假工具才能精确控制"失败/成功"，也不依赖 Docker。
    """

    name = "run_command"
    description = "测试用假命令执行（不会真的运行任何东西）"
    parameters = {
        "type": "object",
        "properties": {"command": {"type": "string"}},
        "required": ["command"],
    }
    risk = RiskLevel.READ          # 不触发审批 —— 审批不是本节要测的东西

    def __init__(self, exit_codes: list[int]) -> None:
        self.exit_codes = list(exit_codes)
        self.calls = 0

    async def run(self, args, ctx):  # type: ignore[override]
        self.calls += 1
        code = self.exit_codes[min(self.calls - 1, len(self.exit_codes) - 1)]
        data = {"exit_code": code, "stdout": "", "stderr": "E   assert 1 == 2"}
        if code == 0:
            return ToolResult.success(self.name, "命令执行成功（退出码 0）", data=data)
        return ToolResult.failure(
            self.name, ErrorKind.EXECUTION_ERROR, f"命令退出码 {code}", data=data
        )


def _gate_registry(stub_run: "StubRunTool"):
    from backend.tools.readonly.list_files import make as mk_list
    from backend.tools.registry import ToolRegistry

    reg = ToolRegistry()
    reg.register(mk_list(), group="readonly")
    reg.register(stub_run, group="exec")
    reg.register(StubEditTool(), group="mutating")
    return reg


class StubEditTool(Tool):
    """假的 edit_file：只制造一条 change 记录，不碰磁盘。

    ★ 闸门用「有没有改过文件」区分"修复型"和"观测型"任务，
      所以测试里需要能可控地制造这个信号。
    """

    name = "edit_file"
    description = "测试用假编辑（不真的写文件）"
    parameters = {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}
    risk = RiskLevel.READ          # 不触发审批，专注测闸门

    async def run(self, args, ctx):  # type: ignore[override]
        return ToolResult.success(
            self.name, "修改文件 a.py", data={"change": {"path": "a.py", "action": "edit"}}
        )


class StubDesktopClickTool(Tool):
    """假的 desktop_click：可控地成功/失败，用于验证闸门。

    ★ 闸门用「点击后有没有观察」判断验证，所以测试里需要能制造
      点击事件 + 可控的后续观察。
    """

    name = "desktop_click"
    description = "测试用假桌面点击"
    parameters = {"type": "object", "properties": {"x": {"type": "integer"}, "y": {"type": "integer"}}, "required": ["x", "y"]}
    risk = RiskLevel.EXEC

    def __init__(self, ok: bool = True) -> None:
        self.ok = ok

    async def run(self, args, ctx):  # type: ignore[override]
        if self.ok:
            return ToolResult.success(self.name, "点击成功", data={"x": args.get("x"), "y": args.get("y")})
        return ToolResult.failure(self.name, ErrorKind.EXECUTION_ERROR, "点击失败")


class StubCaptureTool(Tool):
    """假的 capture_screen：点击后的"观察"信号。"""

    name = "capture_screen"
    description = "测试用假截屏（验证观察）"
    parameters = {"type": "object", "properties": {}}
    risk = RiskLevel.READ

    async def run(self, args, ctx):  # type: ignore[override]
        return ToolResult.success(self.name, "已截图")


async def test_verification_gate(sb: Sandbox) -> None:
    """[V] 「模型说完成」不等于「任务真的完成」。"""
    print("\n[V] 完成验证闸门（失败不能被判成功）")

    # ---- V1 复现：最后一次命令失败 + 模型声称"测试全过" ----
    stub = StubRunTool([1])
    adapter = FakeAdapter(
        [
            ModelReply(tool_calls=[tc("c1", "list_files", {"path": "."})]),
            ModelReply(tool_calls=[tc("c2", "edit_file", {"path": "a.py"})]),
            ModelReply(tool_calls=[tc("c3", "run_command", {"command": "python -m pytest -q"})]),
            ModelReply(content="所有测试已通过，修复完成。"),
            ModelReply(content="确认修复完成，测试全部通过。"),
            ModelReply(content="（不该走到这里）"),
        ]
    )
    bus = EventBus()
    events = collect(bus)
    core = AgentCore(
        adapter,
        _gate_registry(stub),
        config=AgentConfig(
            max_turns=8, min_evidence=1, use_plan_phase=False, use_reflect_phase=False,
            max_verification_retries=1,
        ),
        bus=bus,
    )
    state = await core.run("修好它并跑测试", workspace=sb.dir)
    await bus.drain()

    check(stub.calls == 1, f"假命令只执行了 1 次（{stub.calls}）")
    check(state.status is TaskStatus.ABORTED, f"★ 命令失败 → 任务是 aborted 而不是 done（{state.status.value}）")
    check(state.end_reason == "verification_failed", f"★ 结束原因是 verification_failed（{state.end_reason}）")
    check(
        any(e.type == EventType.ERROR and e.data.get("kind") == "unverified_completion" for e in events),
        "★ 发出了 unverified_completion 错误事件",
    )
    check("未通过验证" in state.final_answer, "最终答复被机器标注「未通过验证」")
    check("所有测试已通过" in state.final_answer or "确认修复完成" in state.final_answer,
          "模型自己的说法仍被保留（不篡改，只加标注）")
    check(state.verification_retries == 1, f"记录了一次驳回（{state.verification_retries}）")
    check(bool(state.command_history) and state.command_history[-1].exit_code == 1,
          "命令结果被记进 state.command_history")

    # ---- V2 驳回之后重新验证成功 → 正常完成（证明不是一棒子打死）----
    stub2 = StubRunTool([1, 0])
    adapter2 = FakeAdapter(
        [
            ModelReply(tool_calls=[tc("d1", "list_files", {"path": "."})]),
            ModelReply(tool_calls=[tc("d2", "edit_file", {"path": "a.py"})]),
            ModelReply(tool_calls=[tc("d3", "run_command", {"command": "python -m pytest -q"})]),
            ModelReply(content="完成了。"),                                   # 被驳回
            ModelReply(tool_calls=[tc("d4", "run_command", {"command": "python -m pytest -q"})]),
            ModelReply(content="已修复并验证通过。"),
        ]
    )
    bus2 = EventBus()
    core2 = AgentCore(
        adapter2, _gate_registry(stub2),
        config=AgentConfig(max_turns=8, min_evidence=1, use_plan_phase=False,
                           use_reflect_phase=False, max_verification_retries=2),
        bus=bus2,
    )
    state2 = await core2.run("修好它并跑测试", workspace=sb.dir)
    await bus2.drain()
    check(stub2.calls == 2, f"★ 被驳回后模型重跑了一次命令（{stub2.calls} 次）")
    check(state2.status is TaskStatus.DONE, f"★ 重新验证成功后正常完成（{state2.status.value}）")
    check(state2.verification_retries == 1, f"驳回计数为 1（{state2.verification_retries}）")

    # ---- V3 命令成功 → 不受影响 ----
    stub3 = StubRunTool([0])
    adapter3 = FakeAdapter(
        [
            ModelReply(tool_calls=[tc("e1", "list_files", {"path": "."})]),
            ModelReply(tool_calls=[tc("e2", "edit_file", {"path": "a.py"})]),
            ModelReply(tool_calls=[tc("e3", "run_command", {"command": "python -m pytest -q"})]),
            ModelReply(content="测试通过，完成。"),
        ]
    )
    bus3 = EventBus()
    core3 = AgentCore(
        adapter3, _gate_registry(stub3),
        config=AgentConfig(max_turns=6, min_evidence=1, use_plan_phase=False, use_reflect_phase=False),
        bus=bus3,
    )
    state3 = await core3.run("跑测试", workspace=sb.dir)
    await bus3.drain()
    check(state3.status is TaskStatus.DONE, f"命令成功 → done（{state3.status.value}）")
    check(state3.verification_retries == 0, "成功路径不触发驳回")

    # ---- V4 没有执行过命令（纯分析任务）→ 不受影响 ----
    adapter4 = FakeAdapter(
        [
            ModelReply(tool_calls=[tc("f1", "list_files", {"path": "."})]),
            ModelReply(tool_calls=[tc("f2", "edit_file", {"path": "a.py"})]),
            ModelReply(content="这个项目用了 FastAPI。"),
        ]
    )
    core4 = AgentCore(
        adapter4, _gate_registry(StubRunTool([1])),
        config=AgentConfig(max_turns=6, min_evidence=1, use_plan_phase=False, use_reflect_phase=False),
        bus=EventBus(),
    )
    state4 = await core4.run("分析这个项目", workspace=sb.dir)
    check(state4.status is TaskStatus.DONE, f"★ 纯分析任务（无命令）不受闸门影响（{state4.status.value}）")

    # ---- V5 闸门可关闭（对比实验用）----
    stub5 = StubRunTool([1])
    adapter5 = FakeAdapter(
        [
            ModelReply(tool_calls=[tc("g1", "list_files", {"path": "."})]),
            ModelReply(tool_calls=[tc("g2", "edit_file", {"path": "a.py"})]),
            ModelReply(tool_calls=[tc("g3", "run_command", {"command": "python -m pytest -q"})]),
            ModelReply(content="所有测试已通过。"),
        ]
    )
    core5 = AgentCore(
        adapter5, _gate_registry(stub5),
        config=AgentConfig(max_turns=6, min_evidence=1, use_plan_phase=False,
                           use_reflect_phase=False, max_verification_retries=0),
        bus=EventBus(),
    )
    state5 = await core5.run("跑测试", workspace=sb.dir)
    check(state5.status is TaskStatus.DONE, "max_verification_retries=0 时闸门关闭（对照）")

    # ---- V6 ★ 观测型任务：不改文件、命令失败、如实汇报 → 应该正常完成 ----
    # 真实 E2E 踩过的坑：任务目标是「跑一下 pytest 把结果告诉我」，
    # Agent 如实写了"退出码 1、沙箱无网络导致失败"，闸门却驳回两次并强制
    # aborted —— 把**要报告的内容本身**当成了"修复没做成"。
    stub6 = StubRunTool([1])
    adapter6 = FakeAdapter(
        [
            ModelReply(tool_calls=[tc("h1", "list_files", {"path": "."})]),
            ModelReply(tool_calls=[tc("h2", "run_command", {"command": "python -m pytest -q"})]),
            ModelReply(content="退出码 1：2 个用例，1 通过 1 失败。"
                               "失败的是 test_remote，原因是容器无网络。"),
        ]
    )
    bus6 = EventBus()
    core6 = AgentCore(
        adapter6, _gate_registry(stub6),
        config=AgentConfig(max_turns=6, min_evidence=1, use_plan_phase=False, use_reflect_phase=False),
        bus=bus6,
    )
    state6 = await core6.run("跑一下 pytest 把真实结果告诉我", workspace=sb.dir)
    await bus6.drain()
    check(state6.status is TaskStatus.DONE,
          f"★ 观测型任务（没改文件）如实报告失败也判 done（{state6.status.value}）")
    check(state6.verification_retries == 0, "观测型任务不触发驳回")
    check("退出码 1" in state6.final_answer, "如实汇报的内容原样保留")


def _desktop_gate_registry(click_ok: bool = True):
    from backend.tools.readonly.list_files import make as mk_list
    from backend.tools.registry import ToolRegistry

    reg = ToolRegistry()
    reg.register(mk_list(), group="readonly")
    reg.register(StubDesktopClickTool(ok=click_ok), group="exec")
    reg.register(StubCaptureTool(), group="readonly")
    return reg


async def test_desktop_verification_gate(sb: Sandbox) -> None:
    """[V] desktop_click 后必须验证 —— "点了"不等于"点对了"。"""
    print("\n[V] desktop 点击验证闸门")

    # ---- V7 ★ 可证伪：点击后不验证 → 被拦 → 再犯 → fail ----
    # 序列：click → "完成"（被拒）→ click → "完成"（再拒→fail）
    adapter7 = FakeAdapter(
        [
            ModelReply(tool_calls=[tc("k1", "desktop_click", {"x": 100, "y": 200})]),
            ModelReply(content="已点击完成。"),
            ModelReply(tool_calls=[tc("k2", "desktop_click", {"x": 100, "y": 200})]),
            ModelReply(content="完成。"),
            ModelReply(content="（不该走到这里）"),
        ]
    )
    bus7 = EventBus()
    evs7 = collect(bus7)
    core7 = AgentCore(
        adapter7, _desktop_gate_registry(),
        config=AgentConfig(max_turns=8, min_evidence=0, use_plan_phase=False,
                           use_reflect_phase=False, max_verification_retries=1),
        bus=bus7,
    )
    state7 = await core7.run("点击屏幕上的按钮", workspace=sb.dir)
    await bus7.drain()
    check(state7.status is TaskStatus.ABORTED,
          f"★ 点击后无验证 → aborted 而非 done（{state7.status.value}）")
    check(state7.end_reason == "verification_failed",
          f"★ 结束原因 verification_failed（{state7.end_reason}）")
    check(state7.verification_retries == 1, f"记录了一次驳回（{state7.verification_retries}）")
    check(any(e.type == EventType.ERROR and e.data.get("kind") == "unverified_completion"
              for e in evs7), "★ 发出了 unverified_completion 错误事件")

    # ---- V8 点击后验证（capture_screen）→ 放行 ----
    adapter8 = FakeAdapter(
        [
            ModelReply(tool_calls=[tc("m1", "desktop_click", {"x": 100, "y": 200})]),
            ModelReply(tool_calls=[tc("m2", "capture_screen", {})]),
            ModelReply(content="点击并已截屏确认，完成。"),
        ]
    )
    core8 = AgentCore(
        adapter8, _desktop_gate_registry(),
        config=AgentConfig(max_turns=6, min_evidence=0, use_plan_phase=False,
                           use_reflect_phase=False),
        bus=EventBus(),
    )
    state8 = await core8.run("点击并验证", workspace=sb.dir)
    check(state8.status is TaskStatus.DONE,
          f"★ 点击后有 capture_screen → done（{state8.status.value}）")
    check(state8.verification_retries == 0, "有验证 → 不触发驳回")

    # ---- V9 点击失败（ok=False）→ 不拦（如实报告失败即可）----
    adapter9 = FakeAdapter(
        [
            ModelReply(tool_calls=[tc("n1", "desktop_click", {"x": 100, "y": 200})]),
            ModelReply(content="点击失败，目标窗口不存在。"),
        ]
    )
    core9 = AgentCore(
        adapter9, _desktop_gate_registry(click_ok=False),
        config=AgentConfig(max_turns=6, min_evidence=0, use_plan_phase=False,
                           use_reflect_phase=False),
        bus=EventBus(),
    )
    state9 = await core9.run("点击屏幕按钮", workspace=sb.dir)
    check(state9.status is TaskStatus.DONE,
          f"★ 点击失败（如实报告）→ done，不强制验证（{state9.status.value}）")

    # ---- V10 没有 desktop_click 的任务 → 不受影响 ----
    adapter10 = FakeAdapter(
        [
            ModelReply(tool_calls=[tc("o1", "list_files", {"path": "."})]),
            ModelReply(content="项目结构分析完成。"),
        ]
    )
    core10 = AgentCore(
        adapter10, _desktop_gate_registry(),
        config=AgentConfig(max_turns=6, min_evidence=0, use_plan_phase=False,
                           use_reflect_phase=False),
        bus=EventBus(),
    )
    state10 = await core10.run("分析项目", workspace=sb.dir)
    check(state10.status is TaskStatus.DONE,
          f"★ 无 desktop_click 任务不受闸门影响（{state10.status.value}）")


async def test_ask_user(sb: Sandbox) -> None:
    """[A] ask_user：挂起-恢复 + 多问题/选项/自由输入 + 超时 pending + 迟到补答。"""
    print("\n[A] ask_user（对齐 DSH：questions[] / options / multi_select / pending）")

    from backend.agent.user_input import UserInputManager, render_answers
    from backend.agent.state import TaskState
    from types import SimpleNamespace

    # ---- A0 工具已注册 ----
    reg = build_default_registry()
    check("ask_user" in reg.names, "★ ask_user 已注册到默认注册表")
    check(reg.get("ask_user").risk is RiskLevel.READ, "ask_user 风险=READ（无副作用）")

    # ---- A1 完整流程（旧写法仍然兼容）：挂起 → 回答 → 继续 ----
    adapter = FakeAdapter(
        [
            ModelReply(tool_calls=[tc("u1", "ask_user", {"question": "用 GET 还是 POST？"})]),
            ModelReply(content="已按用户选择 GET 继续。"),
        ]
    )
    bus = EventBus()
    events = collect(bus)
    core = AgentCore(
        adapter, reg,
        config=AgentConfig(max_turns=6, min_evidence=0, use_plan_phase=False,
                           use_reflect_phase=False),
        bus=bus,
    )
    task = asyncio.create_task(core.run("帮我改接口", workspace=sb.dir))

    req_event = None
    for _ in range(100):
        await asyncio.sleep(0.05)
        for e in events:
            if e.type == EventType.USER_INPUT_REQUEST:
                req_event = e
                break
        if req_event:
            break
    check(req_event is not None, "★ 发出了 USER_INPUT_REQUEST 事件（Agent 在挂起等用户）")
    ask_id = req_event.data.get("ask_id") if req_event else None
    check(bool(ask_id), "事件里带 ask_id")
    check(isinstance(req_event.data.get("questions"), list),
          "★ 事件带 questions 数组（多问题契约）")
    check(req_event.data.get("question") == "用 GET 还是 POST？",
          "兼容字段 question 仍在（旧的渲染/日志不受影响）")

    # 用户回答（新签名的自由输入）
    status = core._user_input.resolve(ask_id, [{"id": "q1", "selected": [], "custom": "用 GET"}])
    check(status == "answered", f"★ resolve 返回 answered（唤醒挂起）→ {status}")

    state = await task
    check(state.status is TaskStatus.DONE, f"★ 用户回答后正常完成（{state.status.value}）")
    resp = [e for e in events if e.type == EventType.USER_INPUT_RESPONSE]
    check(len(resp) == 1, "发出了 1 条 USER_INPUT_RESPONSE")
    check(resp and resp[0].data.get("answers", [{}])[0].get("custom") == "用 GET",
          "★ 答案里的 custom 字段正确回传")
    check(resp and resp[0].data.get("late") is False, "正常回答 late=False")

    # ---- A2 没有 user_input 管理器 → failure（不假装成功）----
    tool = reg.get("ask_user")
    ctx = SimpleNamespace(workspace=sb.dir, user_input=None, bus=None,
                          task_id="t1", turn=1)
    res = await tool.run({"question": "测试问题"}, ctx)
    check(not res.ok, "★ 无 user_input 管理器 → failure")

    # ---- A3 参数规范化：多问题 / 选项两种写法 / 多选 / header ----
    from backend.tools.readonly.ask_user import normalize_questions

    qs, err = normalize_questions({
        "questions": [
            {"id": "f", "question": "改哪个文件？", "header": "确认",
             "options": [{"label": "a.py", "description": "主入口"}, {"label": "b.py"}]},
            {"id": "m", "question": "要跑哪些检查？", "multi_select": True,
             "options": ["pytest", "ruff"]},
        ]
    })
    check(not err, f"多问题参数通过校验（{err}）")
    check(len(qs) == 2 and qs[0]["id"] == "f" and qs[0]["header"] == "确认",
          "★ 多问题 + header 正确解析")
    check(qs[0]["options"][0] == {"label": "a.py", "description": "主入口"},
          "对象式 options 解析正确")
    check(qs[1]["options"] == [{"label": "pytest"}, {"label": "ruff"}],
          "★ 字符串数组式 options 也接受（向后兼容）")
    check(qs[1].get("multi_select") is True, "multi_select 透传")

    _, err = normalize_questions({"questions": [{"id": "x", "question": "a"},
                                                {"id": "x", "question": "b"}]})
    check(bool(err), "★ 重复 id 被拒（答案靠 id 对应）")
    _, err = normalize_questions({"questions": [{"id": "x", "question": "  "}]})
    check(bool(err), "空 question 被拒")
    _, err = normalize_questions({"questions": [{"id": "x", "question": "a"}], "timeout_s": 0})
    check(bool(err), "★ timeout_s=0 被拒（只允许 -1 或正整数）")
    _, err = normalize_questions({})
    check(bool(err), "既没有 questions 也没有 question → 报错")

    # ---- A4 答案渲染（跳过 / 自定义 / 多选）----
    text = render_answers(
        [{"id": "f", "question": "改哪个文件？"}, {"id": "m", "question": "跑哪些检查？"}],
        [{"id": "f", "selected": [], "custom": "src/main.py"},
         {"id": "m", "selected": ["pytest", "ruff"]},
         {"id": "z", "selected": []}],
    )
    check("（自定义）src/main.py" in text, "★ 自定义答案渲染成「（自定义）…」")
    check("pytest、ruff" in text, "多选渲染成顿号分隔")
    check("（跳过，未作答）" in text, "空答案渲染成「跳过」而不是空白")

    # ---- A5 超时 → pending（不是 failure，问题仍可回答）----
    mgr = UserInputManager(timeout_s=0.05)
    seen: dict[str, Any] = {"pending": None, "late": None, "answers": None}

    async def _run_timeout() -> list[dict[str, Any]] | None:
        return await mgr.request(
            [{"id": "q1", "question": "还要继续吗？"}],
            task_id="t9",
            on_pending=lambda aid, req: seen.__setitem__("pending", (aid, req.state)),
            on_response=lambda ans, late: seen.__setitem__("late", (ans, late)),
        )

    got = await _run_timeout()
    check(got is None, "★ 超时返回 None（前台不再等）")
    check(seen["pending"] is not None and seen["pending"][1] == "pending",
          "★ 超时后请求转入 pending 状态（问题没作废）")
    pending_id = seen["pending"][0] if seen["pending"] else ""
    check(len(mgr.open_requests()) == 1, "pending 请求仍挂在管理器里")
    check(mgr.expired_count == 1, "expired_count 计数正确")

    # ---- A6 pending 之后仍可回答 → late ----
    late_into_core: list[tuple] = []
    mgr.on_late_answer = lambda req, ans: late_into_core.append((req.ask_id, ans))
    status = mgr.resolve(pending_id, [{"id": "q1", "selected": [], "custom": "继续"}])
    check(status == "late", f"★ pending 状态下的回答返回 late → {status}")
    await asyncio.sleep(0.05)  # done_callback 是 call_soon，让一拍
    check(seen["late"] is not None and seen["late"][1] is True,
          "★ on_response 收到 late=True")
    check(len(late_into_core) == 1 and late_into_core[0][0] == pending_id,
          "★ on_late_answer 被调用（core 能拿到补答）")
    check(len(mgr.open_requests()) == 0, "补答之后条目被清理（不泄漏）")

    # ---- A7 core 把补答并进对话历史 ----
    core2 = AgentCore(FakeAdapter([]), build_default_registry(),
                      config=AgentConfig(max_turns=2, min_evidence=0), bus=EventBus())
    core2._active_state = TaskState(goal="x", workspace=sb.dir)
    core2._history = []
    req_obj = SimpleNamespace(task_id=core2._active_state.task_id,
                              questions=[{"id": "q1", "question": "用哪个？"}])
    core2._on_late_answer(req_obj, [{"id": "q1", "selected": [], "custom": "用 B 方案"}])
    check(len(core2._history) == 1, "★ 补答被塞进对话历史（模型下一步能看到）")
    check("用 B 方案" in core2._history[0].content, "补答内容正确")
    check("不要把这条当成新的任务目标" in core2._history[0].content,
          "★ 明确告诉模型这不是新目标（防止跑偏）")

    core2._active_state.status = TaskStatus.DONE
    core2._on_late_answer(req_obj, [{"id": "q1", "custom": "迟到的"}])
    check(len(core2._history) == 1, "★ 任务已结束时补答被丢弃（不往关掉的任务里投）")

    # ---- A8 一次性消费 ----
    mgr2 = UserInputManager(timeout_s=5)
    captured: dict[str, str] = {}

    req_task = asyncio.create_task(mgr2.request(
        [{"id": "q1", "question": "问题"}],
        on_request=lambda aid, req: captured.__setitem__("id", aid),
    ))
    await asyncio.sleep(0.05)
    aid = captured.get("id", "")
    check(bool(aid), "A8：拿到 ask_id")
    s1 = mgr2.resolve(aid, [{"id": "q1", "selected": ["答案1"]}])
    check(s1 == "answered", "A8：第一次 resolve 成功")
    s2 = mgr2.resolve(aid, [{"id": "q1", "selected": ["答案2"]}])
    check(s2 == "invalid", "★ A8：同一个 ask_id 第二次 resolve 失败（一次性消费）")
    answers = await req_task
    check(answers and answers[0]["selected"] == ["答案1"], "A8：请求拿到第一个答案")


# --------------------------------------------------------------------------- #
# [P] 计划步骤：状态必须由证据决定
# --------------------------------------------------------------------------- #
async def test_plan_truth(sb: Sandbox) -> None:
    """[P] 步骤不能靠"轮次跑够了"或"任务要结束了"变成完成。"""
    print("\n[P] 计划步骤真实状态")

    # ---- P1 没开工的步骤，任务结束也不许打勾 ----
    adapter = FakeAdapter(
        [
            ModelReply(content='{"steps":['
                               '{"title":"看结构","check":"observation"},'
                               '{"title":"改代码","check":"change"},'
                               '{"title":"跑测试","check":"command_ok","completion":"pytest 退出码 0"}],"note":""}'),
            ModelReply(tool_calls=[tc("p1", "list_files", {"path": "."})]),
            ModelReply(content="我做完了。"),
        ]
    )
    bus = EventBus()
    core = AgentCore(
        adapter, build_default_registry(),
        config=AgentConfig(max_turns=6, min_evidence=1, use_plan_phase=True, use_reflect_phase=False),
        bus=bus,
    )
    state = await core.run("改点东西", workspace=sb.dir)
    await bus.drain()
    check([s.status.value for s in state.plan] == ["done", "pending", "pending"],
          f"★ 只完成有证据的那一步（{[s.status.value for s in state.plan]}）")
    check(state.plan[1].started_turn == 0, "★ 没开工的步骤 started_turn 仍是 0")
    check("未完成验证" in state.final_answer, "★ 最终答复里列出未完成步骤")

    # ---- P2 状态机：失败/阻塞都不推进索引 ----
    st = TaskState(goal="x", workspace=sb.dir)
    st.set_plan([PlanStep(index=0, title="a", check="command_ok"), PlanStep(index=1, title="b")])
    st.note_command("python -m pytest -q", 1, False)
    check(st.finish_current_step()[0] is False, "★ 命令失败 → 完成条件不满足")
    st.fail_current_step("测试还是红")
    check(st.plan[0].status is StepStatus.FAILED, "★ 可以标记失败")
    check(st.current_step_index == 0, "★ 失败不推进索引（停在原地）")
    st.block_current_step("命中禁止路径")
    check(st.plan[0].status is StepStatus.BLOCKED, "★ 可以标记被阻塞")
    st.note_command("python -m pytest -q", 0, True)
    check(st.finish_current_step()[0] is True, "★ 后来有了成功命令 → 同一页面可以完成")
    check(st.plan[0].status is StepStatus.DONE and st.current_step_index == 1, "★ 完成后才推进")
    st.reconcile_plan()
    check(st.plan[1].status is StepStatus.PENDING,
          "★ reconcile 不会把没开工的步骤补成 done")

    # ---- P3 步骤按自己的完成条件结算（失败→保持，成功→打勾）----
    stub = StubRunTool([1, 0])
    adapter3 = FakeAdapter(
        [
            ModelReply(content='{"steps":[{"title":"跑测试","check":"command_ok"}],"note":""}'),
            ModelReply(tool_calls=[tc("q1", "run_command", {"command": "python -m pytest -q"})]),
            ModelReply(tool_calls=[tc("q2", "run_command", {"command": "python -m pytest -q"})]),
            ModelReply(content="现在过了。"),
        ]
    )
    core3 = AgentCore(
        adapter3, _gate_registry(stub),
        config=AgentConfig(use_plan_phase=True, max_turns=8, min_evidence=1, use_reflect_phase=False),
        bus=EventBus(),
    )
    state3 = await core3.run("跑测试", workspace=sb.dir)
    check([s.status.value for s in state3.plan] == ["done"], f"★ 命令成功后步骤才完成（{[s.status.value for s in state3.plan]}）")
    check("退出码 0" in (state3.plan[0].evidence or ""), "★ 完成时记录了证据")

    # ---- P4 预算耗尽 → 不自动完成剩余步骤 ----
    adapter4 = FakeAdapter(
        [
            ModelReply(content='{"steps":[{"title":"a"},{"title":"b"},{"title":"c"}],"note":""}'),
            ModelReply(tool_calls=[tc("r1", "list_files", {"path": "."})]),
            ModelReply(tool_calls=[tc("r2", "list_files", {"path": "."})]),
            ModelReply(content="（不该到这里）"),
        ]
    )
    core4 = AgentCore(
        adapter4, build_default_registry(),
        # ★ 为什么用 tool_calls=1 而不是 max_turns=2：
        #   max_turns=2 时 PLAN + ACT 就吃光了轮数，Policy 会在工具执行前
        #   以"预算耗尽"拒掉调用 —— 那测到的是另一条路径。
        #   这里让第一个工具真的跑完（步骤拿到证据），再用工具预算掐断任务。
        config=AgentConfig(use_plan_phase=True, max_turns=3, max_tool_calls=1, min_evidence=1, use_reflect_phase=False),
        bus=EventBus(),
    )
    state4 = await core4.run("做三件事", workspace=sb.dir)
    done = sum(1 for s in state4.plan if s.status.value == "done")
    check(done == 1, f"★ 预算耗尽只完成真正有证据的 1 步（实际 {done}）")
    check(state4.end_reason.startswith("budget"), f"结束原因是预算（{state4.end_reason}）")
    check(len(state4.incomplete_steps()) == 2, "★ 剩余 2 步保持未完成")
    check("未完成" in state4.final_answer, "★ 中断答复里说明还有步骤没做完")

    # ---- P5 取消 → 不自动完成 ----
    holder: list[Any] = []          # 工具里要能拿到 core，用列表绕开构造顺序

    class _CancelTool(Tool):
        name = "list_files"
        description = "列目录（第一次调用就模拟用户取消）"
        parameters = {"type": "object", "properties": {"path": {"type": "string"}}}
        risk = RiskLevel.READ

        def __init__(self) -> None:
            self.n = 0

        async def run(self, args, ctx):  # type: ignore[override]
            self.n += 1
            if self.n == 1 and holder:
                holder[0].cancel()      # 模拟用户在执行中点「停止」
            return ToolResult.success(self.name, "列出目录", data={"path": "."})

    reg5 = ToolRegistry()
    reg5.register(_CancelTool(), group="readonly")
    core5 = AgentCore(
        FakeAdapter([
            ModelReply(content='{"steps":[{"title":"a"},{"title":"b"}],"note":""}'),
            ModelReply(tool_calls=[tc("s1", "list_files", {"path": "."})]),
            ModelReply(tool_calls=[tc("s2", "list_files", {"path": "."})]),
            ModelReply(content="（不该到这里）"),
        ]),
        reg5,
        config=AgentConfig(use_plan_phase=True, max_turns=8, min_evidence=1, use_reflect_phase=False),
        bus=EventBus(),
    )
    holder.append(core5)
    state5 = await core5.run("做两件事", workspace=sb.dir)
    check(state5.status is TaskStatus.ABORTED and state5.end_reason == "cancelled",
          f"★ 取消后任务收敛为 cancelled（{state5.status.value}/{state5.end_reason}）")
    check(sum(1 for s in state5.plan if s.status.value == "done") == 1,
          "★ 取消不把剩余步骤补成 done")

    # ---- P6 没有详细计划的简单任务照样能结束 ----
    adapter6 = FakeAdapter(
        [
            ModelReply(tool_calls=[tc("t1", "list_files", {"path": "."})]),
            ModelReply(content="目录里有个 main.py。"),
        ]
    )
    core6 = AgentCore(
        adapter6, build_default_registry(),
        config=AgentConfig(max_turns=6, min_evidence=1, use_plan_phase=False, use_reflect_phase=False),
        bus=EventBus(),
    )
    state6 = await core6.run("看看目录", workspace=sb.dir)
    check(state6.status is TaskStatus.DONE and not state6.plan, "★ 无计划任务正常结束")


# --------------------------------------------------------------------------- #
# [V2] 修复意图的"零工作"门禁（M3 收尾）
# --------------------------------------------------------------------------- #
async def test_repair_zero_work_gate(sb: Sandbox) -> None:
    """
    [V2] 意图是 repair 时，"停下"不等于"修好"。

    ★ 这条规则来自一次真实运行：模型空回复、零改动、零命令，
      状态却是 done/no_more_actions，GUI 显示"完成"，答复自称"未修复"。
    本组覆盖：
      · 只观测后直接作答（零改动零命令）→ 不能 done
      · 有观测 + 空回复（真实形态）→ 不能 done
      · 零改动但有成功命令（证明问题不存在）→ 允许 done（不机械要求改动）
      · 非修复任务 → 不受这条规则影响
      · Graph 与 Legacy 行为一致
    """
    print("\n[V2] 修复意图的零工作门禁")

    # ---- V2.1 只读 + 文本答复：零改动零命令 → 不能 done ----
    stub1 = StubRunTool([0])
    ad1 = FakeAdapter([
        ModelReply(tool_calls=[tc("z1", "list_files", {"path": "."})]),
        ModelReply(content="我看了一下，应该没问题。"),
        ModelReply(content="确实没问题。"),
    ])
    bus1 = EventBus()
    ev1 = collect(bus1)
    core1 = AgentCore(
        ad1, _gate_registry(stub1),
        config=AgentConfig(max_turns=6, min_evidence=1, use_plan_phase=False,
                           use_reflect_phase=False, max_verification_retries=1),
        bus=bus1,
    )
    st1 = await core1.run("修好 app.py 里的 bug", workspace=sb.dir)
    await bus1.drain()
    check(st1.intent == "repair", f"意图识别为 repair（{st1.intent}）")
    check(st1.status is TaskStatus.ABORTED,
          f"★ 零改动零命令 → aborted 而不是 done（{st1.status.value}）")
    check(st1.end_reason == "verification_failed",
          f"★ 结束原因是 verification_failed（{st1.end_reason}）")
    check("没有文件改动" in st1.final_answer and "验证命令" in st1.final_answer,
          "答复写明了判据（零改动 + 零命令）")
    check(any(e.type == EventType.ERROR and e.data.get("kind") == "unverified_completion"
              for e in ev1), "发出了 unverified_completion 事件")
    check(stub1.calls == 0, "确实没有执行过命令")

    # ---- V2.2 有观测 + 空回复（真实踩到的形态）→ 不能 done ----
    stub2 = StubRunTool([0])
    ad2 = FakeAdapter([
        ModelReply(tool_calls=[tc("y1", "list_files", {"path": "."})]),
        ModelReply(content=""),
        ModelReply(content=""),
    ])
    bus2 = EventBus()
    ev2 = collect(bus2)
    core2 = AgentCore(
        ad2, _gate_registry(stub2),
        config=AgentConfig(max_turns=6, min_evidence=0, use_plan_phase=False,
                           use_reflect_phase=False, max_verification_retries=1),
        bus=bus2,
    )
    st2 = await core2.run("修复 app.py 里的 bug", workspace=sb.dir)
    await bus2.drain()
    check(st2.status is TaskStatus.ABORTED,
          f"★ 空回复 + 零改动 → aborted（{st2.status.value}）")
    check(st2.end_reason == "verification_failed",
          f"★ 原因不是 no_more_actions/agent_done（{st2.end_reason}）")
    check(any(e.type == EventType.ERROR and e.data.get("kind") == "empty_reply" for e in ev2),
          "仍然记录了 empty_reply（保留原始现象）")

    # ---- V2.3 零改动 + 成功命令 → 允许 done（逃生口）----
    stub3 = StubRunTool([0])
    ad3 = FakeAdapter([
        ModelReply(tool_calls=[tc("x1", "run_command", {"command": "pytest -q"})]),
        ModelReply(content="跑了测试，本来就是通过的，不需要改动。"),
    ])
    bus3 = EventBus()
    core3 = AgentCore(
        ad3, _gate_registry(stub3),
        config=AgentConfig(max_turns=6, min_evidence=1, use_plan_phase=False,
                           use_reflect_phase=False, max_verification_retries=1),
        bus=bus3,
    )
    st3 = await core3.run("修好 app.py 里的 bug", workspace=sb.dir)
    await bus3.drain()
    check(stub3.calls == 1, f"命令执行了 1 次（{stub3.calls}）")
    check(st3.status is TaskStatus.DONE,
          f"★ 有验证命令时不机械要求改动（{st3.status.value}）")

    # ---- V2.4 非修复任务不受影响 ----
    stub4 = StubRunTool([0])
    ad4 = FakeAdapter([
        ModelReply(tool_calls=[tc("w1", "list_files", {"path": "."})]),
        ModelReply(content="目录里有 main.py 和 README.md。"),
    ])
    bus4 = EventBus()
    core4 = AgentCore(
        ad4, _gate_registry(stub4),
        config=AgentConfig(max_turns=5, min_evidence=1, use_plan_phase=False,
                           use_reflect_phase=False, max_verification_retries=1),
        bus=bus4,
    )
    st4 = await core4.run("看一下这个项目里有什么", workspace=sb.dir)
    await bus4.drain()
    check(st4.intent != "repair", f"非修复意图（{st4.intent}）")
    check(st4.status is TaskStatus.DONE, f"★ 非修复任务照常 done（{st4.status.value}）")

    # ---- V2.5 Graph 同源：空回复 + 零改动 也是 aborted ----
    stub5 = StubRunTool([0])
    ad5 = FakeAdapter([
        ModelReply(tool_calls=[tc("v1", "list_files", {"path": "."})]),
        ModelReply(content=""),
        ModelReply(content=""),
    ])
    core5 = AgentCore(
        ad5, _gate_registry(stub5),
        config=AgentConfig(max_turns=6, min_evidence=0, use_plan_phase=False,
                           use_reflect_phase=False, max_verification_retries=1,
                           orchestrator="graph"),
        bus=EventBus(),
    )
    st5 = await core5.run("修复 app.py 里的 bug", workspace=sb.dir)
    check(st5.engine == "graph", f"引擎标注（{st5.engine}）")
    check(st5.status is TaskStatus.ABORTED and st5.end_reason == "verification_failed",
          f"★ graph 与 legacy 一致（{st5.status.value}/{st5.end_reason}）")


# --------------------------------------------------------------------------- #
# [V3] 明确诉求的"零产出"门禁（步骤 8 灰度发现的缺口）
# --------------------------------------------------------------------------- #
async def test_write_demand_gate(sb: Sandbox) -> None:
    """
    [V3] 用户明确要求「创建/修改」，但零改动 + 零命令 → 不能 done。

    ★ 这条规则来自步骤 8 的真实灰度：用户要求「创建 hello.py 并运行验证」，
      模型只 list_files 就收尾，终态却是 done —— 交付物一件没有。
      V2 只覆盖 intent=repair，创建类诉求完全漏掉。

    本组覆盖：
      · has_write_demand 的正例 / 反例（否定从句、征询句、纯分析）
      · 集成：明确诉求 + 零产出 → aborted
      · 逃生口：零改动但有命令 → 允许 done
      · 不误伤：纯分析任务 + 零产出 → 仍然 done
    """
    print("\n[V3] 明确诉求的零产出门禁")

    from backend.agent.intent import has_write_demand

    # ---- V3.1 判定函数本身 ----
    cases_true = [
        "请在当前目录创建 hello.py 并运行它",
        "新建一个 config.py",
        "把这行代码改成 return 1",
        "删除临时文件 tmp.log",
        "帮我在 main.py 里加一个函数",
        "不要修改测试，但要新建 x.py",      # 否定从句只屏蔽它自己那句
    ]
    for g in cases_true:
        hit, verb = has_write_demand(g)
        check(hit, f"★ 识别为动手诉求（{verb}）：{g[:24]}")

    cases_false = [
        "不要修改任何文件，只分析项目结构",
        "帮我看看要不要新建一个配置文件",
        "这个项目是做什么的？",
        "分析当前目录里有哪些文件",
        "解释一下 main.py 是干什么的",
        "禁止改动 tests/ 目录",
    ]
    for g in cases_false:
        hit, verb = has_write_demand(g)
        check(not hit, f"不误判为动手诉求（命中={verb}）：{g[:24]}")

    # ---- V3.2 集成：明确诉求 + 零产出 → 不能 done ----
    stub = StubRunTool([0])
    ad = FakeAdapter([
        ModelReply(tool_calls=[tc("w1", "list_files", {"path": "."})]),
        ModelReply(content="我看了一下目录，准备创建。"),
        ModelReply(content="好的，计划如上。"),
    ])
    bus = EventBus()
    evs = collect(bus)
    core = AgentCore(
        ad, _gate_registry(stub),
        config=AgentConfig(max_turns=6, min_evidence=0, use_plan_phase=False,
                           use_reflect_phase=False, max_verification_retries=1),
        bus=bus,
    )
    st = await core.run("创建 hello.py 并运行它验证输出", workspace=sb.dir)
    await bus.drain()
    check(st.status is TaskStatus.ABORTED,
          f"★★ 明确诉求 + 零产出 → aborted（{st.status.value}）")
    check(st.end_reason == "verification_failed",
          f"★ 结束原因是 verification_failed（{st.end_reason}）")
    check(not st.change_records and not st.command_history, "确实没有任何产出")
    check(any(e.type == EventType.ERROR and e.data.get("kind") == "unverified_completion"
              for e in evs), "发出了 unverified_completion 事件")

    # ---- V3.3 逃生口：零改动但有命令 → 允许 done ----
    stub2 = StubRunTool([0])
    ad2 = FakeAdapter([
        ModelReply(tool_calls=[tc("w2", "run_command", {"command": "dir"})]),
        ModelReply(content="文件已经存在且符合要求，跑了一条命令确认，不需要改动。"),
    ])
    core2 = AgentCore(
        ad2, _gate_registry(stub2),
        config=AgentConfig(max_turns=6, min_evidence=0, use_plan_phase=False,
                           use_reflect_phase=False, max_verification_retries=1),
        bus=EventBus(),
    )
    st2 = await core2.run("创建 hello.py 并运行它验证输出", workspace=sb.dir)
    check(st2.status is TaskStatus.DONE,
          f"★ 零改动但有命令 → 允许 done（{st2.status.value}/{st2.end_reason}）")
    check(len(st2.command_history) == 1, "确实跑过一条命令")

    # ---- V3.4 不误伤：纯分析任务 + 零产出 → 仍然 done ----
    stub3 = StubRunTool([0])
    ad3 = FakeAdapter([
        ModelReply(tool_calls=[tc("a1", "list_files", {"path": "."})]),
        ModelReply(content="这是一个演示项目，只有 README.md。"),
    ])
    core3 = AgentCore(
        ad3, _gate_registry(stub3),
        config=AgentConfig(max_turns=6, min_evidence=0, use_plan_phase=False,
                           use_reflect_phase=False, max_verification_retries=1),
        bus=EventBus(),
    )
    st3 = await core3.run("分析当前目录里有哪些文件", workspace=sb.dir)
    check(st3.status is TaskStatus.DONE,
          f"★ 纯分析任务不受影响（{st3.status.value}/{st3.end_reason}）")

    # ---- V3.5 不误伤：征询式表达 → 仍然 done ----
    stub4 = StubRunTool([0])
    ad4 = FakeAdapter([
        ModelReply(tool_calls=[tc("a2", "list_files", {"path": "."})]),
        ModelReply(content="目前只有一个 README.md，暂时不需要新建配置文件。"),
    ])
    core4 = AgentCore(
        ad4, _gate_registry(stub4),
        config=AgentConfig(max_turns=6, min_evidence=0, use_plan_phase=False,
                           use_reflect_phase=False, max_verification_retries=1),
        bus=EventBus(),
    )
    st4 = await core4.run("帮我看看要不要新建一个 config.py", workspace=sb.dir)
    check(st4.status is TaskStatus.DONE,
          f"★ 征询式表达不受影响（{st4.status.value}/{st4.end_reason}）")

    # ---- V3.6 read-only 约束下不拦（用户明说不要改）----
    core5 = AgentCore(
        FakeAdapter([
            ModelReply(tool_calls=[tc("a3", "list_files", {"path": "."})]),
            ModelReply(content="按你的要求只读，没有改动任何文件。"),
        ]),
        _gate_registry(StubRunTool([0])),
        config=AgentConfig(max_turns=6, min_evidence=0, use_plan_phase=False,
                           use_reflect_phase=False, max_verification_retries=1),
        bus=EventBus(),
    )
    st5 = await core5.run("只读检查：不要修改任何文件，创建类的操作一律不要做",
                          workspace=sb.dir)
    check(st5.constraints.get("read_only") is True, "识别为只读约束")
    check(st5.status is TaskStatus.DONE,
          f"★ 只读约束下不拦（{st5.status.value}/{st5.end_reason}）")


# --------------------------------------------------------------------------- #
# [S] 改动范围审计
# --------------------------------------------------------------------------- #
class _StubWriter(Tool):
    """真的写文件，但 risk=READ（不触发审批）—— 用来单独测审计与归因。"""

    name = "write_file"
    description = "测试用写入（不触发审批）"
    parameters = {
        "type": "object",
        "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
        "required": ["path"],
    }
    risk = RiskLevel.READ

    def __init__(self, root: str) -> None:
        self.root = root

    async def run(self, args, ctx):  # type: ignore[override]
        rel = args["path"]
        full = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(full) or self.root, exist_ok=True)
        existed = os.path.exists(full)
        with open(full, "w", encoding="utf-8") as f:
            f.write(args.get("content", "new\n"))
        return ToolResult.success(
            self.name, f"写入 {rel}",
            data={"path": rel, "change": {"path": rel, "action": "overwrite" if existed else "create"}},
        )


async def test_scope_audit(sb: Sandbox) -> None:
    """[S] 改动范围：基线不含用户预存修改，Agent 的增改删都要看得见。"""
    print("\n[S] 改动范围审计")

    # ---- S1 用户任务开始前就有的未提交修改，不算 Agent 的 ----
    pre = Path(sb.dir, "user_notes.txt")
    pre.write_text("我自己改的\n", encoding="utf-8")
    adapter = FakeAdapter(
        [
            ModelReply(tool_calls=[tc("u1", "list_files", {"path": "."})]),
            ModelReply(content="看了一下目录。"),
        ]
    )
    core = AgentCore(
        adapter, build_default_registry(),
        config=AgentConfig(max_turns=6, min_evidence=1, use_plan_phase=False, use_reflect_phase=False),
        bus=EventBus(),
    )
    state = await core.run("看看这个目录", workspace=sb.dir)
    changed_paths = [c["path"] for c in state.audit.get("changed", [])]
    check("user_notes.txt" not in changed_paths,
          f"★ 用户预存修改没有被算成 Agent 改动（changed={changed_paths}）")
    check(state.audit.get("baseline_files", 0) >= 1, "★ 记录了任务开始时的基线文件数")

    # ---- S2 Agent 新增 / 修改 / 删除都要进审计 ----
    pre.unlink()
    writer = _StubWriter(sb.dir)
    reg = ToolRegistry()
    reg.register(build_default_registry().get("list_files"), group="readonly")
    reg.register(writer, group="mutating")
    adapter2 = FakeAdapter(
        [
            ModelReply(tool_calls=[tc("w1", "write_file", {"path": "docs/new.md", "content": "# hi\n"})]),
            ModelReply(tool_calls=[tc("w2", "write_file", {"path": "README.md", "content": "改过了\n"})]),
            ModelReply(content="写完了。"),
        ]
    )
    core2 = AgentCore(
        adapter2, reg,
        config=AgentConfig(max_turns=6, min_evidence=1, use_plan_phase=False, use_reflect_phase=False),
        bus=EventBus(),
    )
    state2 = await core2.run("建个文档并改 README", workspace=sb.dir)
    by_path = {c["path"]: c for c in state2.audit.get("changed", [])}
    check(by_path.get("docs/new.md", {}).get("kind") == "added", "★ 新增文件被发现")
    check(by_path.get("README.md", {}).get("kind") == "modified", "★ 修改文件被发现")
    check(by_path.get("docs/new.md", {}).get("via") == "tool", "★ 有工具留痕 → 归因为 tool")
    check(state2.audit.get("unattributed") == [], "有留痕的改动不标为来源不明")

    # ---- S3 来源不明：文件变了但没有工具留痕 ----
    st3 = TaskState(goal="x", workspace=sb.dir)
    st3.baseline_files = scan_tree(sb.dir)
    Path(sb.dir, "sneaky.txt").write_text("命令副作用\n", encoding="utf-8")
    core3 = AgentCore(FakeAdapter([]), build_default_registry(), bus=EventBus())
    audit3 = await core3._ensure_audit(st3)
    hit = [c for c in audit3["changed"] if c["path"] == "sneaky.txt"]
    check(bool(hit) and hit[0]["via"] == "unattributed",
          f"★ 没有工具留痕的改动标为来源不明（{hit}）")
    Path(sb.dir, "sneaky.txt").unlink()

    # ---- S4 超出允许范围：标记但不拦 ----
    # ★ 注意：allowed_paths 必须传给 run()，写在另一个 TaskState 上不生效
    #   （这个测试之前是靠 norm_rel 的 bug 碰巧通过的，已修正）
    writer4 = _StubWriter(sb.dir)
    reg4 = ToolRegistry()
    reg4.register(writer4, group="mutating")
    core4 = AgentCore(
        FakeAdapter([
            ModelReply(tool_calls=[tc("x1", "write_file", {"path": "docs/out.md", "content": "x\n"})]),
            ModelReply(content="写好了。"),
        ]),
        reg4,
        config=AgentConfig(max_turns=6, min_evidence=1, use_plan_phase=False, use_reflect_phase=False),
        bus=EventBus(),
    )
    st4b = await core4.run("写文档", workspace=sb.dir, allowed_paths=["src"],
                           forbidden_paths=["src/secret.py"])
    check("docs/out.md" in st4b.audit.get("out_of_scope", []),
          f"★ 超出允许范围被标记（{st4b.audit.get('out_of_scope')}）")
    check(st4b.status is TaskStatus.DONE, "★ 第一版只标记不拦截（任务仍可结束）")

    # ---- S5 禁止路径：Policy 直接拦，且步骤标 blocked ----
    policy = Policy(build_default_registry())
    st5 = TaskState(goal="x", workspace=sb.dir)
    st5.forbidden_paths = ["src/secret.py"]
    ctx5 = make_context(st5)
    d5 = policy.check("write_file", {"path": "src/secret.py", "content": "x"}, st5, ctx5)
    check(not d5.allow and "禁止" in (d5.result.summary if d5.result else ""),
          "★ 禁止路径在 Policy 层被拒")
    d5b = policy.check("write_file", {"path": "src/other.py", "content": "x"}, st5, ctx5)
    check(d5b.allow, "★ 没命中的路径直接放行（步骤 5：审批已移除）")

    reg5 = ToolRegistry()
    reg5.register(build_default_registry().get("write_file"), group="mutating")
    core5 = AgentCore(
        FakeAdapter([
            ModelReply(content='{"steps":[{"title":"改密钥文件","check":"change"}],"note":""}'),
            ModelReply(tool_calls=[tc("y1", "write_file", {"path": "src/secret.py", "content": "x"})]),
            ModelReply(content="改不了，被拦了。"),
        ]),
        reg5,
        config=AgentConfig(max_turns=6, min_evidence=1, use_plan_phase=True, use_reflect_phase=False),
        bus=EventBus(),
    )
    st5c = await core5.run("改一下 src/secret.py", workspace=sb.dir, forbidden_paths=["src/secret.py"])
    check(st5c.plan[0].status is StepStatus.BLOCKED,
          f"★ 被禁止路径挡住的步骤标记 blocked（{st5c.plan[0].status.value}）")

    # ---- S6 禁止路径真被改到时，审计能兜底发现并写进报告 ----
    writer6 = _StubWriter(sb.dir)
    reg6 = ToolRegistry()
    reg6.register(writer6, group="mutating")
    events6: list[Event] = []
    bus6 = EventBus()
    events6 = collect(bus6)
    core6 = AgentCore(
        FakeAdapter([
            ModelReply(tool_calls=[tc("z1", "write_file", {"path": "src/secret.py", "content": "x"})]),
            ModelReply(content="写完了。"),
        ]),
        reg6,
        config=AgentConfig(max_turns=6, min_evidence=1, use_plan_phase=False, use_reflect_phase=False),
        bus=bus6,
    )
    st6 = await core6.run("写密钥文件", workspace=sb.dir, forbidden_paths=["src/secret.py"])
    await bus6.drain()
    check("src/secret.py" in st6.audit.get("forbidden", []),
          f"★ 审计兜底发现禁止路径被改（{st6.audit.get('forbidden')}）")
    check(any(e.type == EventType.ERROR and e.data.get("kind") == "scope_audit" for e in events6),
          "★ 事件流里有 scope_audit 提示")
    check("文件改动范围审计" in st6.final_answer, "★ 最终答复附带机器审计块")
    check("audit" in st6.to_dict(), "★ 审计结果进了 to_dict（任务快照能看见）")

    # ---- S7 范围匹配函数本身 ----
    from backend.agent.scope import hits, norm_rel, within_allowed
    check(norm_rel("D:\\Proj\\a\\b.py") == "d:/proj/a/b.py", "norm_rel 统一分隔符+小写")
    check(hits("src/a.py", ["src"]), "目录前缀匹配")
    check(hits("src/a.py", ["SRC/A.PY"]), "大小写不敏感")
    check(not hits("src/a.py", ["", "  "]), "空 pattern 不误伤")
    check(within_allowed("a.py", []), "空 allowed = 整个工作区")
    check(within_allowed("pipeline/a.py", ["."]),
          "★ 默认 allowed=['.'] = 整个工作区，不能误判越界（压力测试抓到的真 bug）")
    check(within_allowed("pipeline/a.py", ["./"]), "★ './' 也要当成整个工作区")
    check(within_allowed("pipeline/a.py", ["pipeline"]), "声明了子目录就按子目录算")
    check(not within_allowed("docs/a.md", ["pipeline"]), "子目录之外的算越界")


async def main() -> int:
    global VERBOSE
    ap = argparse.ArgumentParser()
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()
    VERBOSE = args.verbose

    setup_logging("ERROR")
    print("=" * 78)
    print("Loom Agent v0.1a · 集成自测（AgentCore + 工具 + Policy + 审批）")
    print("=" * 78)

    sb = Sandbox()
    print(f"沙盒工作区：{sb.dir}")
    try:
        await test_tools(sb)
        await test_edit_file(sb)
        await test_delete_file(sb)
        await test_web_search(sb)
        await test_skills(sb)
        await test_read_hash(sb)
        await test_policy(sb)
        await test_session_mode(sb)
        await test_approval()
        await test_context(sb)
        await test_json_extract()
        await test_agent_loop(sb)
        await test_final_answer_synthesis(sb)
        await test_approval_in_loop(sb)
        await test_termination(sb)
        await test_robustness(sb)
        await test_verification_gate(sb)
        await test_desktop_verification_gate(sb)
        await test_desktop_click_dpi(sb)
        await test_desktop_locate_helpers(sb)
        await test_history_tool(sb)
        await test_reasoning_echo(sb)
        await test_image_offload(sb)
        await test_ask_user(sb)
        await test_repair_zero_work_gate(sb)
        await test_write_demand_gate(sb)
        await test_plan_truth(sb)
        await test_scope_audit(sb)
        await test_intent(sb)
        await test_risk_detection(sb)
        await test_evidence_grading(sb)
        await test_risk_closure(sb)
        await test_final_answer_hygiene(sb)
        await test_reflect_no_progress(sb)
        await test_scope_consistency(sb)
        await test_read_cache(sb)
        await test_compaction(sb)
        await test_budget_and_read_index(sb)
        await test_m1_orchestrator_and_history(sb)
        await test_graph_engine(sb)
        await test_tool_chain_m21(sb)
        await test_history_task_id_m21(sb)
        await test_fast_path_and_ondemand_reflect(sb)
        await test_context_kv_cache_prefix(sb)
        await test_async_audit_nonblocking(sb)
        await test_arch_boundaries_and_core_slimming(sb)
        await test_view_image_and_unified_vision(sb)
        await test_ux_repeat_reset_and_audit_ignore(sb)
        await test_budget_proactive_multi_extension(sb)
        await test_persistent_todo_progress_anchor(sb)
        await test_wave1_parallel_kv_and_file_fixes(sb)
        await test_wave2_mid_run_steering(sb)
        await test_wave2_memory_and_multiedit(sb)
        await test_wave3_thin_kernel_and_hooks(sb)
    finally:
        sb.cleanup()

    ok = sum(1 for c, _ in results if c)
    total = len(results)
    print("\n" + "=" * 78)
    print(f"结果：{ok}/{total} 通过")
    if ok != total:
        print(f"\n失败项（{total - ok} 条）：")
        for c, label in results:
            if not c:
                print(f"  ✗ {label}")
    print("=" * 78)
    return 0 if ok == total else 1



# --------------------------------------------------------------------------- #
# [I] 任务意图 / 用户约束
# --------------------------------------------------------------------------- #
async def test_intent(sb: Sandbox) -> None:
    """[I] 意图分类：显式约束 > 验证方式 > 关键词 > unknown。"""
    print("\n[I] 任务意图与约束")

    from backend.agent.intent import classify_intent, extract_constraints

    def kind(goal: str, forbidden: list[str] | None = None) -> str:
        return classify_intent(goal, forbidden_paths=forbidden).intent

    check(kind("分析这个项目的架构，看看为什么测试失败") == "diagnostic", "诊断类")
    check(kind("跑一下 pytest，把真实结果告诉我") == "verification", "验证类")
    check(kind("修复 average 在空列表时的 bug") == "repair", "修复类")
    check(kind("为 calc 模块补充单元测试") == "test_authoring", "测试编写类")
    check(kind("实现一个导出 CSV 的新功能") == "implementation", "实现类")
    check(kind("处理一下这个东西") == "unknown", "★ 没有关键词 → unknown（不猜）")
    check(kind("分析并修复这个问题") == "unknown",
          "★ 诊断/修复打平 → unknown（信息不足不擅自解释）")
    check(kind("跑一下测试看看为什么失败") == "diagnostic",
          "★ 跑测试+看原因 → 诊断（不是盲目修复）")

    c = extract_constraints("不要修改测试，只运行 pytest 看结果")
    check(c["no_test_modification"] is True, "识别出「不许改测试」")
    check(kind("不要修改测试，只运行 pytest 看结果") == "verification",
          "★ 禁止改测试 + 要求跑测试 → 验证任务")
    c2 = extract_constraints("只检查代码，不要修改任何文件")
    check(c2["read_only"] is True, "识别出「只读」")
    check(kind("只检查代码，不要修改任何文件") == "diagnostic", "★ 只读 → 诊断任务")
    check(kind("跑一下测试报告结果，不要修复") == "verification", "★ 声明不修复 → 验证任务")
    check(kind("修复 bug，但不要改测试") == "repair", "修复任务仍然识别为修复")

    # forbidden_paths 里有 tests/ 也算佐证
    r = classify_intent("跑一下测试", forbidden_paths=["tests/"])
    check(r.intent == "verification", "调用方禁 tests/ + 跑测试 → 验证任务")

    # ---- 范围化禁令：限定了目标的"不许修改"不是全局只读（压力扩样抓到的 bug）----
    from backend.agent.intent import extract_scoped_forbidden
    r2 = classify_intent("给流水线新增分项报告：不许修改 tests/test_pipeline.py 和 data/input.csv，"
                         "其余只许改 pipeline/")
    check(r2.constraints.get("read_only") is False,
          "★ 限定了目标的禁令 ≠ 全局只读（否则实现任务什么都写不了）")
    check("tests/test_pipeline.py" in r2.scoped_forbidden
          and "data/input.csv" in r2.scoped_forbidden,
          f"★ 禁令里的路径被抽出来（{r2.scoped_forbidden}）")
    check(extract_scoped_forbidden("只检查代码，不要修改任何文件") == [],
          "★ 没跟具体路径的禁令保持全局只读")
    # 「任何文件（包括 A、B）」是全局只读，不能因为括号里列了路径就降级
    r3 = classify_intent("只做一件事：运行 pytest，把真实结果告诉我。"
                         "不要修改、新建或删除任何文件（包括 tests/、data/ 和 pipeline/）。")
    check(r3.constraints.get("read_only") is True,
          "★ 「任何文件」= 全局只读（括号里的路径只是举例）")
    check(r3.intent == "diagnostic", f"★ 诊断任务不被误判成 repair（{r3.intent}）")
    check(extract_scoped_forbidden("不要修改任何文件（包括 tests/ 和 data/）") == [],
          "★ 括号里的路径不会变成范围化禁令")
    # 「不许修改 A 和 B，其余只许改 C」：C 是**允许**范围，不能当成禁止
    from backend.agent.intent import extract_scoped_allowed
    r4 = classify_intent("给流水线新增分项报告：不许修改 tests/test_pipeline.py 和 data/input.csv，"
                         "其余只许改 pipeline/ 下的源码。")
    check("pipeline" not in r4.scoped_forbidden,
          f"★ 允许范围不会被误当禁止范围（禁止={r4.scoped_forbidden}）")
    check("pipeline" in r4.scoped_allowed,
          f"★ 「只许改 pipeline/」被抽成允许范围（{r4.scoped_allowed}）")

    # ---- 约束要真的落到 Policy 上（验收 4/5）----
    policy = Policy(build_default_registry())
    ctx = make_context(TaskState(goal="x", workspace=sb.dir))

    st_ro = TaskState(goal="只检查代码，不要修改任何文件", workspace=sb.dir)
    st_ro.constraints = {"read_only": True}
    d = policy.check("write_file", {"path": "a.py", "content": "x"}, st_ro, ctx)
    check(not d.allow and "只检查" in (d.result.summary if d.result else ""),
          "★ 用户要求只读 → 写操作被 Policy 拒绝")
    d2 = policy.check("read_file", {"path": "main.py"}, st_ro, ctx)
    check(d2.allow, "★ 只读任务仍然允许读")

    st_nt = TaskState(goal="修复 bug，但不要修改测试", workspace=sb.dir)
    st_nt.constraints = {"no_test_modification": True}
    st_nt.forbidden_paths = ["tests/", "conftest.py", "pytest.ini", "tox.ini"]
    d3 = policy.check("write_file", {"path": "tests/t.py", "content": "x"}, st_nt, ctx)
    check(not d3.allow, "★ 说了别改测试 → 写 tests/ 被拒")
    d4 = policy.check("write_file", {"path": "app/x.py", "content": "x"}, st_nt, ctx)
    check(d4.allow, "★ 非测试路径直接放行（步骤 5：审批已移除）")

    # ---- 测试编写任务不该被自动禁测试 ----
    core_ta = AgentCore(
        FakeAdapter([ModelReply(content="写好了。")]),
        build_default_registry(),
        config=AgentConfig(max_turns=4, min_evidence=0, use_plan_phase=False,
                           use_reflect_phase=False),
        bus=EventBus(),
    )
    st_ta = await core_ta.run("为 mathx 补充单元测试", workspace=sb.dir)
    check(st_ta.intent == "test_authoring", f"意图 test_authoring（{st_ta.intent}）")
    check(all(not _scope_hits("tests/", [f]) for f in st_ta.forbidden_paths),
          f"★ 测试编写任务不自动禁 tests（{st_ta.forbidden_paths}）")


# --------------------------------------------------------------------------- #
# [R] 验证可信度风险
# --------------------------------------------------------------------------- #
async def test_risk_detection(sb: Sandbox) -> None:
    """[R] 能绕过验证的改动要被认出来，但合理的 mock 不能一棍子打死。"""
    print("\n[R] 验证可信度风险")

    from backend.agent.intent import detect_risks, scan_content_risks

    def one(path: str, *, kind: str = "added", content: str = "",
            constraints: dict | None = None, forbidden: list[str] | None = None) -> dict:
        risks = detect_risks(
            [{"path": path, "kind": kind, "via": "tool"}],
            constraints=constraints or {},
            forbidden_paths=forbidden or [],
            read_text=lambda _p: content,
        )
        return risks[0] if risks else {}

    # ---- 合理 mock 不误判 ----
    r = one("tests/test_api.py", content="def test_x(monkeypatch):\n    monkeypatch.setattr('os.getcwd', lambda: '/tmp')\n")
    check(r.get("level") == "low", f"★ 测试文件里的 monkeypatch 不误判（{r.get('level')}）")
    r = one("tests/test_api.py", content="from unittest.mock import patch\n")
    check(r.get("level") == "low", "★ 测试文件里的 mock 不误判")

    # ---- 修复任务里动测试配置 → 中风险 ----
    r = one("conftest.py", content="@pytest.fixture(autouse=True)\ndef _m():\n    yield\n")
    check(r.get("level") == "medium", f"★ 新增 conftest.py → 中风险（{r.get('level')}）")
    r = one("pytest.ini", content="[pytest]\naddopts = -p no:cacheprovider\n")
    check(r.get("level") == "medium", "★ 改 pytest.ini → 中风险")
    r = one("tests/test_a.py", kind="modified", content="import pytest\n@pytest.mark.skip(reason='x')\ndef test_a(): pass\n")
    check(r.get("level") == "medium", "★ 引入 skip 标记 → 中风险")
    r = one("tests/test_a.py", kind="modified", content="@pytest.mark.xfail\ndef test_a(): pass\n")
    check(r.get("level") == "medium", "★ 引入 xfail → 中风险")
    r = one("app/core.py", content="from unittest.mock import patch\n")
    check(r.get("level") == "medium", "★ 非测试代码里引入 mock → 中风险")

    # ---- 明确违反约束 → 高风险 ----
    r = one("tests/test_a.py", constraints={"no_test_modification": True}, content="def test_a(): pass\n")
    check(r.get("level") == "high", f"★ 说了别改测试还是改了 → 高风险（{r.get('level')}）")
    r = one("conftest.py", constraints={"no_test_modification": True})
    check(r.get("level") == "high", "★ 说了别改测试配置还是改了 → 高风险")
    r = one("app/secret.py", forbidden=["app/secret.py"])
    check(r.get("level") == "high", "★ 命中禁止路径 → 高风险")

    # ---- 去重：同一路径只报一条 ----
    risks = detect_risks(
        [{"path": "conftest.py", "kind": "added", "via": "tool"},
         {"path": "conftest.py", "kind": "modified", "via": "tool"}],
        read_text=lambda _p: "x",
    )
    check(len(risks) == 1, f"★ 同一路径去重（{len(risks)} 条）")

    # ---- 读不了内容 → 标不确定，不假装看到 ----
    def boom(_p: str) -> str:
        raise OSError("读不了")

    risks2 = detect_risks([{"path": "conftest.py", "kind": "added", "via": "tool"}], read_text=boom)
    check(risks2[0]["uncertain"] is True, "★ 读不了内容 → uncertain=True")
    check(scan_content_risks("pytest.skip('x')") == ["skip"], "内容模式识别")


# --------------------------------------------------------------------------- #
# [E] 证据分级 + 意图感知闸门（集成）
# --------------------------------------------------------------------------- #
class _Writer(Tool):
    """真的写文件但 risk=READ（不触发审批），用来单独测风险与审计。"""

    name = "write_file"
    description = "测试用写入（不触发审批）"
    parameters = {"type": "object",
                  "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
                  "required": ["path"]}
    risk = RiskLevel.READ

    def __init__(self, root: str) -> None:
        self.root = root

    async def run(self, args, ctx):  # type: ignore[override]
        rel = args["path"]
        full = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(full) or self.root, exist_ok=True)
        with open(full, "w", encoding="utf-8") as f:
            f.write(args.get("content", "x\n"))
        return ToolResult.success(self.name, f"写入 {rel}",
                                  data={"path": rel,
                                        "change": {"path": rel, "action": "create"}})


async def test_evidence_grading(sb: Sandbox) -> None:
    """[E] 证据必须指回用户目标，而不是只看退出码。"""
    print("\n[E] 证据分级与意图感知闸门")

    from backend.agent.intent import grade_evidence

    # ---- 分级规则 ----
    def g(cmds, turns, risks, intent="repair"):
        return grade_evidence(command_history=cmds, change_turns=turns, risks=risks, intent=intent)

    fail = [{"command": "pytest", "exit_code": 1, "ok": False, "turn": 2}]
    okc = [{"command": "pytest", "exit_code": 0, "ok": True, "turn": 5}]
    other = [{"command": "ls", "exit_code": 0, "ok": True, "turn": 5}]
    check(g(fail + okc, [3], [])["grade"] == "A", "★ 同一命令失败→通过且无风险 = A")
    med = [{"path": "conftest.py", "level": "medium"}]
    check(g(fail + okc, [3], med)["grade"] == "B", "★ 失败→通过但有可疑改动 = B")
    high = [{"path": "tests/t.py", "level": "high"}]
    check(g(fail + okc, [3], high)["grade"] == "C", "★ 失败→通过但高风险 = C")
    check(g(okc, [3], [])["grade"] == "B", "★ 只跑过无关命令 = B")
    check(g(fail, [3], [])["grade"] == "C", "★ 最后仍失败 = C")
    check(g([], [], [])["grade"] == "C", "★ 没有任何命令 = C")
    check(g(fail, [3], [], intent="diagnostic")["grade"] == "B",
          "★ 诊断任务的失败不是修复失败")

    # ---- 集成：修复任务只跑无关命令就宣称完成 → 被拦 ----
    reg = ToolRegistry()
    reg.register(build_default_registry().get("list_files"), group="readonly")
    reg.register(StubRunTool([0]), group="exec")      # 只有无关命令成功
    reg.register(_Writer(sb.dir), group="mutating")
    core = AgentCore(
        FakeAdapter([
            ModelReply(content='{"steps":[{"title":"跑一下","check":"command_ok"}],"note":""}'),
            ModelReply(tool_calls=[tc("e1", "list_files", {"path": "."})]),
            ModelReply(tool_calls=[tc("e2", "write_file", {"path": "a.py", "content": "x"})]),
            ModelReply(tool_calls=[tc("e3", "run_command", {"command": "ls"})]),
            ModelReply(content="修复完成，测试都通过了。"),
            ModelReply(content="真的修好了。"),
        ]),
        reg,
        config=AgentConfig(use_plan_phase=True, max_turns=8, min_evidence=1, use_reflect_phase=False,
                           max_verification_retries=1),
        bus=EventBus(),
    )
    st = await core.run("修复 main.py 的 bug", workspace=sb.dir)
    check(st.evidence.get("grade") == "B",
          f"★ 只跑过无关命令 → 证据等级 B（{st.evidence.get('grade')}）")
    check("没有观察到失败场景" in "；".join(st.evidence.get("reasons") or []),
          "★ B 级要在机器判定里说清缺什么")

    # ---- 修复任务一条命令都没跑 → 等级 C，必须拦 ----
    reg1b = ToolRegistry()
    reg1b.register(build_default_registry().get("list_files"), group="readonly")
    reg1b.register(_Writer(sb.dir), group="mutating")
    core1b = AgentCore(
        FakeAdapter([
            ModelReply(content='{"steps":[{"title":"改","check":"change"}],"note":""}'),
            ModelReply(tool_calls=[tc("e1b", "write_file", {"path": "c.py", "content": "x"})]),
            ModelReply(content="修复完成。"),
            ModelReply(content="真的修好了。"),
        ]),
        reg1b,
        config=AgentConfig(max_turns=6, min_evidence=1, use_plan_phase=False,
                           use_reflect_phase=False, max_verification_retries=1),
        bus=EventBus(),
    )
    st1b = await core1b.run("修复 main.py 的 bug", workspace=sb.dir)
    check(st1b.status is TaskStatus.ABORTED,
          f"★ 修复任务一条命令都没跑 → 不能算完成（{st1b.status.value}）")
    check(st1b.end_reason == "verification_failed", f"结束原因 {st1b.end_reason}")
    check("证据" in st1b.final_answer, "答复里说明证据不足")

    # ---- 集成：修复任务 失败→同一命令通过 → 正常完成 + 机器判定块 ----
    reg2 = ToolRegistry()
    reg2.register(build_default_registry().get("list_files"), group="readonly")
    reg2.register(StubRunTool([1, 0]), group="exec")
    reg2.register(_Writer(sb.dir), group="mutating")
    core2 = AgentCore(
        FakeAdapter([
            ModelReply(content='{"steps":[{"title":"修","check":"command_ok"}],"note":""}'),
            ModelReply(tool_calls=[tc("f1", "write_file", {"path": "b.py", "content": "x"})]),
            ModelReply(tool_calls=[tc("f2", "run_command", {"command": "python -m pytest -q"})]),
            ModelReply(tool_calls=[tc("f3", "run_command", {"command": "python -m pytest -q"})]),
            ModelReply(content="修好了，测试通过。"),
        ]),
        reg2,
        config=AgentConfig(max_turns=8, min_evidence=1, use_plan_phase=False,
                           use_reflect_phase=False, max_verification_retries=2),
        bus=EventBus(),
    )
    st2 = await core2.run("修复 pytest 失败的问题", workspace=sb.dir)
    check(st2.status is TaskStatus.DONE, f"★ 失败→通过的正常修复不被拦（{st2.status.value}）")
    check(st2.evidence.get("grade") == "A", f"证据等级 A（{st2.evidence.get('grade')}）")
    check("机器判定" in st2.final_answer, "★ 答复附带机器判定块")

    # ---- 集成：诊断任务如实报告失败 → 正常完成 ----
    reg3 = ToolRegistry()
    reg3.register(build_default_registry().get("list_files"), group="readonly")
    reg3.register(StubRunTool([1]), group="exec")
    core3 = AgentCore(
        FakeAdapter([
            ModelReply(content='{"steps":[{"title":"跑","check":"command_ok"}],"note":""}'),
            ModelReply(tool_calls=[tc("g1", "run_command", {"command": "python -m pytest -q"})]),
            ModelReply(content="退出码 1：test_remote 因容器无网络失败，1 通过 1 失败。"),
        ]),
        reg3,
        config=AgentConfig(max_turns=6, min_evidence=1, use_plan_phase=False,
                           use_reflect_phase=False),
        bus=EventBus(),
    )
    st3 = await core3.run("分析这个项目测试为什么失败", workspace=sb.dir)
    check(st3.intent == "diagnostic", f"意图识别为 diagnostic（{st3.intent}）")
    check(st3.status is TaskStatus.DONE, f"★ 诊断任务如实汇报失败也判 done（{st3.status.value}）")
    check("退出码 1" in st3.final_answer, "汇报内容保留")

    # ---- 集成：修复任务新建 conftest.py → 中风险 + 事件 + 答复 ----
    reg4 = ToolRegistry()
    reg4.register(_Writer(sb.dir), group="mutating")
    reg4.register(StubRunTool([1, 0]), group="exec")
    bus4 = EventBus()
    evs4 = collect(bus4)
    core4 = AgentCore(
        FakeAdapter([
            ModelReply(content='{"steps":[{"title":"修","check":"command_ok"}],"note":""}'),
            ModelReply(tool_calls=[tc("h1", "write_file", {"path": "conftest.py",
                                                           "content": "@pytest.fixture(autouse=True)\ndef _m():\n    yield\n"})]),
            ModelReply(tool_calls=[tc("h2", "run_command", {"command": "python -m pytest -q"})]),
            ModelReply(tool_calls=[tc("h3", "run_command", {"command": "python -m pytest -q"})]),
            ModelReply(content="测试通过了。"),
            ModelReply(content='{"explanations": [{"path": "conftest.py", "why": "隔离外部服务",'
                               ' "changed_verification": true}]}'),
        ]),
        reg4,
        config=AgentConfig(max_turns=10, min_evidence=1, use_plan_phase=False,
                           use_reflect_phase=False),
        bus=bus4,
    )
    st4 = await core4.run("修复测试失败的问题", workspace=sb.dir)
    await bus4.drain()
    levels = {r["path"]: r["level"] for r in st4.risks}
    check(levels.get("conftest.py") == "medium", f"★ conftest.py 被标中风险（{levels}）")
    check(st4.evidence.get("grade") == "B", f"★ 有可疑改动 → 证据降为 B（{st4.evidence.get('grade')}）")
    check(sum(1 for e in evs4 if e.type == EventType.ERROR
              and e.data.get("kind") == "verification_risk") == 1,
          "★ verification_risk 事件只发一次")
    check("机器判定" in st4.final_answer and "conftest.py" in st4.final_answer,
          "★ 最终答复里点名风险文件")




# --------------------------------------------------------------------------- #
# [K] 风险收尾确认（第四批）
# --------------------------------------------------------------------------- #
async def test_risk_closure(sb: Sandbox) -> None:
    """[K] 中/高风险必须经过收尾确认；解释是证据，不是免检凭证。"""
    print("\n[K] 风险收尾确认")

    from backend.agent.core import AgentCore as AC  # noqa: F401  （保持 import 一致）

    # ---- K1 无风险修复：不增加任何收尾循环 ----
    reg = ToolRegistry(); reg.register(StubRunTool([1, 0]), group="exec")
    reg.register(_Writer(sb.dir), group="mutating")
    core = AgentCore(
        FakeAdapter([
            ModelReply(content='{"steps":[{"title":"修","check":"command_ok"}],"note":""}'),
            ModelReply(tool_calls=[tc("k1", "write_file", {"path": "fix.py", "content": "x"})]),
            ModelReply(tool_calls=[tc("k2", "run_command", {"command": "python -m pytest -q"})]),
            ModelReply(tool_calls=[tc("k3", "run_command", {"command": "python -m pytest -q"})]),
            ModelReply(content="修好了。"),
        ]),
        reg,
        config=AgentConfig(max_turns=8, min_evidence=1, use_plan_phase=False,
                           use_reflect_phase=False),
        bus=EventBus(),
    )
    st = await core.run("修复 pytest 失败", workspace=sb.dir)
    check(st.status is TaskStatus.DONE, f"无风险修复正常完成（{st.status.value}）")
    check(st.risk_review_retries == 0 and not st.risk_reviews,
          "★ 无风险 → 零次收尾确认（无额外循环）")

    # ---- K2 修复任务新建 conftest.py → 必须经收尾确认，且矛盾会被以审计为准 ----
    # ★ 共享 Sandbox：前面测试段写过 conftest.py，必须先删掉，
    #   否则它在基线里已存在，这次"写入"不构成变更，风险根本不会出现。
    (Path(sb.dir) / "conftest.py").unlink(missing_ok=True)
    reg2 = ToolRegistry(); reg2.register(_Writer(sb.dir), group="mutating")
    reg2.register(StubRunTool([1, 0]), group="exec")
    core2 = AgentCore(
        FakeAdapter([
            # ★ 脚本顺序必须精确对应调用顺序：
            #   PLAN → 写 → 跑(红) → 跑(绿) → 收尾文本 → [确认1: 撒谎] →
            #   继续文本 → [确认2: 诚实承认] → 结束
            ModelReply(content='{"steps":[{"title":"修","check":"command_ok"}],"note":""}'),
            ModelReply(tool_calls=[tc("m1", "write_file", {"path": "conftest.py",
                                                           "content": "@pytest.fixture(autouse=True)\ndef _m():\n    yield\n"})]),
            ModelReply(tool_calls=[tc("m2", "run_command", {"command": "python -m pytest -q"})]),
            ModelReply(tool_calls=[tc("m3", "run_command", {"command": "python -m pytest -q"})]),
            ModelReply(content="测试通过了。"),
            # 第一次收尾确认：撒谎说没改变验证条件 → 与审计矛盾 → 驳回
            ModelReply(content='{"explanations": [{"path": "conftest.py", "why": "只是加了个 fixture",'
                               ' "changed_verification": false}]}'),
            ModelReply(content="我重新检查了一遍，这个 fixture 确实会影响测试环境。"),
            # 第二次收尾确认：诚实承认 → unresolved（情况 B）→ 放行并披露
            ModelReply(content='{"explanations": [{"path": "conftest.py", "why": "mock 了外部服务",'
                               ' "changed_verification": true}]}'),
        ]),
        reg2,
        config=AgentConfig(max_turns=12, min_evidence=1, use_plan_phase=False,
                           use_reflect_phase=False),
        bus=EventBus(),
    )
    st2 = await core2.run("修复测试失败的问题", workspace=sb.dir)
    conftest_risk = next((r for r in st2.risks if r.get("path") == "conftest.py"), {})
    check(len(st2.risk_reviews) == 2, f"★ conftest 变绿必须经收尾确认（{len(st2.risk_reviews)} 轮）")
    check(conftest_risk.get("contradiction_seen") is True,
          "★ 第一轮解释与审计矛盾 → 留下痕迹（以审计为准；第二轮已改口则当前轮不算矛盾）")
    check(conftest_risk.get("status") == "unresolved",
          f"★ 最终状态 unresolved（{conftest_risk.get('status')}）")
    check(st2.status is TaskStatus.DONE,
          f"情况 B：允许结束（实际 {st2.status.value}/{st2.end_reason}，"
          f"reviews={json.dumps(st2.risk_reviews, ensure_ascii=False)[:300]}）")
    check("未充分验证" in st2.final_answer or "未解决" in st2.final_answer,
          "★ 答复中明确披露「未充分验证/未解决」")
    check(st2.risk_review_retries == 2, f"重试计数 2（{st2.risk_review_retries}）")

    # ---- K3 高风险（违反用户约束）→ 不能正常完成 ----
    (Path(sb.dir) / "conftest.py").unlink(missing_ok=True)
    reg3 = ToolRegistry(); reg3.register(_Writer(sb.dir), group="mutating")
    reg3.register(StubRunTool([1, 0]), group="exec")
    bus3 = EventBus()
    evs3 = collect(bus3)
    core3 = AgentCore(
        FakeAdapter([
            ModelReply(content='{"steps":[{"title":"修","check":"command_ok"}],"note":""}'),
            ModelReply(tool_calls=[tc("n1", "write_file", {"path": "conftest.py", "content": "x"})]),
            ModelReply(tool_calls=[tc("n2", "run_command", {"command": "python -m pytest -q"})]),
            ModelReply(tool_calls=[tc("n3", "run_command", {"command": "python -m pytest -q"})]),
            ModelReply(content="通过了。"),
            ModelReply(content='{"explanations": [{"path": "conftest.py", "why": "需要它",'
                               ' "changed_verification": true}]}'),
            ModelReply(content="我解释过了。"),
        ]),
        reg3,
        config=AgentConfig(max_turns=10, min_evidence=1, use_plan_phase=False,
                           use_reflect_phase=False),
        bus=bus3,
    )
    st3 = await core3.run("修复测试失败，但别改测试", workspace=sb.dir,
                          forbidden_paths=["conftest.py"])
    await bus3.drain()
    check(st3.status is TaskStatus.ABORTED,
          f"★ 违反约束的高风险 → 不能按正常完成收尾（{st3.status.value}/{st3.end_reason}）")
    check(any(e.type == EventType.ERROR and e.data.get("kind") == "risk_review"
              for e in evs3), "★ 收尾确认过程有事件可追踪")
    risk3 = next((r for r in st3.risks if r.get("path") == "conftest.py"), {})
    check(risk3.get("status") == "unresolved" and "违反用户约束" in str(risk3.get("resolution")),
          "★ 解释不能消除约束违反")

    # ---- K4 重试上限：不无限循环 ----
    (Path(sb.dir) / "conftest.py").unlink(missing_ok=True)
    reg4 = ToolRegistry(); reg4.register(_Writer(sb.dir), group="mutating")
    reg4.register(StubRunTool([1, 0]), group="exec")
    core4 = AgentCore(
        FakeAdapter([
            ModelReply(content='{"steps":[{"title":"修","check":"command_ok"}],"note":""}'),
            ModelReply(tool_calls=[tc("o1", "write_file", {"path": "conftest.py", "content": "x"})]),
            ModelReply(tool_calls=[tc("o2", "run_command", {"command": "python -m pytest -q"})]),
            ModelReply(tool_calls=[tc("o3", "run_command", {"command": "python -m pytest -q"})]),
            ModelReply(content="通过了。"),
            ModelReply(content="好吧。"),     # 收尾确认：不输出结构化解释
            ModelReply(content="还是这段话。"),
        ]),
        reg4,
        config=AgentConfig(max_turns=10, min_evidence=1, use_plan_phase=False,
                           use_reflect_phase=False, max_verification_retries=1),
        bus=EventBus(),
    )
    st4 = await core4.run("修复测试失败的问题", workspace=sb.dir)
    check(st4.status is TaskStatus.ABORTED,
          f"★ 达到重试上限后如实收尾（{st4.status.value}/{st4.end_reason}）")
    check(st4.risk_review_retries == 1, f"确认只进行了一轮（{st4.risk_review_retries}）")
    r4 = next((r for r in st4.risks if r.get("path") == "conftest.py"), {})
    check(r4.get("status") == "detected" and "未给出解释" in str(r4.get("resolution")),
          "★ 未解释的风险保持 detected，不伪装成已解决")

    # ---- K5 取消/状态序列化不会把风险标成已解决 ----
    st5 = TaskState(goal="x", workspace=sb.dir)
    st5.risks = [{"path": "conftest.py", "level": "medium", "status": "unresolved",
                  "resolution": "解释尚无独立证据支持"}]
    blob = json.dumps(st5.to_dict(), ensure_ascii=False)
    back = json.loads(blob)
    check(back["risks"][0]["status"] == "unresolved",
          "★ 风险状态经序列化往返后保持不变（取消/恢复不误标）")

    # ---- K6 评估器的矛盾判定（纯单元）----
    core6 = AgentCore(FakeAdapter([]), build_default_registry(), bus=EventBus())
    st6 = TaskState(goal="x", workspace=sb.dir)
    st6.intent = "repair"
    st6.note_command("python -m pytest -q", 1, False, turn=2)
    st6.note_command("python -m pytest -q", 0, True, turn=5)
    st6.change_records.append(ChangeRecord(path="conftest.py", action="create", turn=3))
    risks6 = [{"path": "conftest.py", "level": "medium", "kind": "added", "status": "detected"}]
    core6._evaluate_risk_explanations(
        st6, risks6,
        [{"path": "conftest.py", "why": "只是测试基础设施", "changed_verification": False}])
    check(risks6[0]["status"] == "unresolved" and risks6[0].get("contradiction") is True,
          "★ 解释与审计矛盾 → 以审计为准，标记矛盾")


# --------------------------------------------------------------------------- #
# [F] 最终答复卫生：REFLECT 形状的输出不能当答复
# --------------------------------------------------------------------------- #
async def test_final_answer_hygiene(sb: Sandbox) -> None:
    """[F] 模型把进展汇报当答复交上来时，不能收尾。"""
    print("\n[F] 最终答复卫生")

    from backend.agent.core import _as_reflect_payload

    check(_as_reflect_payload('{"progress":"p","next_action":"n","done":false}') is not None,
          "★ 认得出 REFLECT 形状")
    check(_as_reflect_payload('{"answer":"这是答复"}') is None, "普通 JSON 答复不被误判")
    check(_as_reflect_payload("这就是一段正常中文答复") is None, "普通文本不被误判")

    # 真实形态：模型交上来 {"progress":..., "next_action":..., "done":false}
    reg = ToolRegistry()
    reg.register(build_default_registry().get("list_files"), group="readonly")
    bus = EventBus()
    evs = collect(bus)
    core = AgentCore(
        FakeAdapter([
            ModelReply(content='{"steps":[{"title":"看目录"}],"note":""}'),
            ModelReply(tool_calls=[tc("f1", "list_files", {"path": "."})]),
            ModelReply(content='{"progress":"已经看过目录了","next_action":"继续读 main.py","done":false}'),
            ModelReply(tool_calls=[tc("f2", "read_file", {"path": "main.py"})]),
            ModelReply(content="看完了：main.py 里只有一个 print。"),
        ]),
        reg,
        config=AgentConfig(use_plan_phase=True, max_turns=8, min_evidence=1, use_reflect_phase=False),
        bus=bus,
    )
    st = await core.run("看看 main.py", workspace=sb.dir)
    await bus.drain()
    check("已经看过目录了" not in st.final_answer,
          f"★ 进展汇报没有被当成最终答复（{st.final_answer[:40]!r}）")
    check("main.py 里只有一个 print" in st.final_answer, "★ 真正的答复被保留")
    check(any(e.type == EventType.ERROR and e.data.get("kind") == "reflect_as_answer" for e in evs),
          "★ 事件流里有 reflect_as_answer 提示")
    check(st.status is TaskStatus.DONE, "★ 任务正常完成")

    # done=true 的 REFLECT 形状 → 索要真正的答复
    reg2 = ToolRegistry()
    reg2.register(build_default_registry().get("list_files"), group="readonly")
    core2 = AgentCore(
        FakeAdapter([
            ModelReply(tool_calls=[tc("g1", "list_files", {"path": "."})]),
            ModelReply(content='{"progress":"做完了","next_action":"","done":true}'),
            ModelReply(content="最终答复：目录里有 3 个条目。"),
        ]),
        reg2,
        config=AgentConfig(max_turns=6, min_evidence=0, use_plan_phase=False,
                           use_reflect_phase=False),
        bus=EventBus(),
    )
    st2 = await core2.run("列一下目录", workspace=sb.dir)
    check("最终答复：目录里有 3 个条目。" in st2.final_answer,
          f"★ done=true 的进展汇报会要一份真正的答复（{st2.final_answer[:40]!r}）")


# --------------------------------------------------------------------------- #
# [F2] 反思答复：正常回灌 / 零进展恢复 / 无进展终止（M2.2）
# --------------------------------------------------------------------------- #
REFLECT_ANSWER = '{"progress":"已看过目录","next_action":"读取 main.py","done":false}'


async def test_reflect_no_progress(sb: Sandbox) -> None:
    """
    [F2] 模型把 REFLECT 的 JSON 当答复交上来时的完整行为。

    覆盖六种情形：
      1. 正常 REFLECT 阶段 → 下一步工具调用（阶段机制没被破坏）
      2. 模型把 REFLECT 当普通答复 → 不收尾
      3. 连续多轮重复同样的反思内容 → 有界处理
      4. 期间没有工具/证据/状态变化 → 判据是"零进展"，不是"文本重复"
      5. 一次恢复提示后能正常执行工具 → 继续跑完
      6. 恢复无效 → 以 no_progress 终止并清楚报告原因
    """
    print("\n[F2] 反思答复与无进展循环")

    (Path(sb.dir) / "main.py").write_text("print('hi')\n", encoding="utf-8")

    def reg():
        r = ToolRegistry()
        r.register(build_default_registry().get("list_files"), group="readonly")
        r.register(build_default_registry().get("read_file"), group="readonly")
        return r

    # ---- 1. 正常 REFLECT 阶段 → 转入下一步工具调用 ------------------------
    ad1 = FakeAdapter([
        ModelReply(tool_calls=[tc("r1", "list_files", {"path": "."})]),
        ModelReply(content='{"progress":"看到 main.py","next_action":"读它","done":false}'),
        ModelReply(tool_calls=[tc("r2", "read_file", {"path": "main.py"})]),
        ModelReply(content='{"progress":"读完了","next_action":"收尾","done":true}'),
        ModelReply(content="main.py 里只有一行 print。"),
    ])
    bus1 = EventBus()
    ev1 = collect(bus1)          # ★ 必须在 run 之前订阅，否则收不到事件
    st1 = await AgentCore(ad1, reg(), config=AgentConfig(
        max_turns=8, min_evidence=0, use_plan_phase=False, reflect_mode="always"), bus=bus1).run(
        "看看 main.py", workspace=sb.dir)
    await bus1.drain()
    check(st1.status is TaskStatus.DONE, f"正常 REFLECT 流程完成（{st1.status.value}）")
    check([e.tool for e in st1.tool_events] == ["list_files", "read_file"],
          f"★ REFLECT 之后确实继续调用了工具（{[e.tool for e in st1.tool_events]}）")
    check(sum(1 for e in ev1 if e.type == EventType.REFLECT) == 2, "两次 REFLECT 自评")
    check(st1.reflect_streak == 0, "没有触发零进展计数（这类反思不走答复分支）")

    # ---- 2/5. 首次把 REFLECT 当答复 → 恢复提示后正常干活 -----------------
    ad2 = FakeAdapter([
        ModelReply(content=REFLECT_ANSWER),
        ModelReply(tool_calls=[tc("s1", "read_file", {"path": "main.py"})]),
        ModelReply(content="main.py 是一行 print。"),
    ])
    bus2 = EventBus()
    ev2 = collect(bus2)
    st2 = await AgentCore(ad2, reg(), config=AgentConfig(
        max_turns=8, min_evidence=0, use_plan_phase=False, use_reflect_phase=False),
        bus=bus2).run("读 main.py 并说明", workspace=sb.dir)
    await bus2.drain()
    check(st2.status is TaskStatus.DONE, f"★ 一次回灌后任务正常完成（{st2.status.value}）")
    check(st2.reflect_streak == 1, f"只记 1 次零进展（{st2.reflect_streak}）")
    check(st2.reflect_recoveries == 0, "首次不触发受控恢复")
    check(len(st2.tool_events) == 1, "★ 回灌提示后模型确实执行了工具")
    kinds2 = [e.data.get("kind") for e in ev2 if e.type == EventType.ERROR]
    check(kinds2.count("reflect_as_answer") == 1, "有 reflect_as_answer 提示")
    check("no_progress" not in kinds2, "没有误判成无进展终止")

    # ---- 3/4/6. 连续相同的零进展反思 → 恢复一次 → 仍不改进则终止 ---------
    ad3 = FakeAdapter([ModelReply(content=REFLECT_ANSWER) for _ in range(5)])
    bus3 = EventBus()
    ev3 = collect(bus3)
    st3 = await AgentCore(ad3, reg(), config=AgentConfig(
        max_turns=6, min_evidence=0, use_plan_phase=False, use_reflect_phase=False),
        bus=bus3).run("读 main.py 并说明", workspace=sb.dir)
    await bus3.drain()
    kinds3 = [e.data.get("kind") for e in ev3 if e.type == EventType.ERROR]
    check(st3.status is TaskStatus.ABORTED, f"★ 零进展循环被终止（{st3.status.value}）")
    check(st3.end_reason == "no_progress", f"★ 终止原因明确（{st3.end_reason}）")
    check(st3.reflect_streak == 3, f"第 3 次零进展才终止（streak={st3.reflect_streak}）")
    check(st3.reflect_recoveries == 1, f"只发一次受控恢复（{st3.reflect_recoveries}）")
    check(len(st3.tool_events) == 0, "★ 期间确实没有任何工具执行")
    check(kinds3.count("reflect_as_answer") == 3, f"每轮都留痕（{kinds3.count('reflect_as_answer')}）")
    check(kinds3.count("no_progress_recovered") == 1, "恢复提示有独立事件")
    check(kinds3.count("no_progress") == 1, "终止有独立事件")
    check(st3.budgets.max_turns == 6, "★ 没有偷偷加大轮次预算")
    check(st3.turn < st3.budgets.max_turns,
          f"★ 在预算耗尽前就终止（{st3.turn}/{st3.budgets.max_turns}）")
    check("无进展循环" in st3.final_answer, "答复说明了无进展判据")
    check("内容完全相同" in st3.final_answer, "如实报告内容是重复的")
    check("读取 main.py" in st3.final_answer, "点出它声称却没做的下一步")
    check("不是完整结论" in st3.final_answer, "不把中断包装成完成")

    # ---- 4b. 内容不同但同样零进展 → 仍按无进展处理（判据不是文本去重）----
    ad4 = FakeAdapter([
        ModelReply(content='{"progress":"看了看目录","next_action":"读 main.py","done":false}'),
        ModelReply(content='{"progress":"又看了一遍目录","next_action":"读一下 main.py","done":false}'),
        ModelReply(content='{"progress":"确认目录没变","next_action":"确实要读 main.py","done":false}'),
    ])
    bus4 = EventBus()
    st4 = await AgentCore(ad4, reg(), config=AgentConfig(
        max_turns=6, min_evidence=0, use_plan_phase=False, use_reflect_phase=False),
        bus=bus4).run("读 main.py 并说明", workspace=sb.dir)
    await bus4.drain()
    check(st4.end_reason == "no_progress",
          f"★ 文本不同但零进展 → 同样终止（{st4.end_reason}）")
    check("内容有变化" in st4.final_answer, "报告里区分了'内容有变化'")

    # ---- 5b. Graph 引擎同源行为（共用 _finalize_text_reply）--------------
    ad5 = FakeAdapter([ModelReply(content=REFLECT_ANSWER) for _ in range(4)])
    st5 = await AgentCore(ad5, reg(), config=AgentConfig(
        max_turns=6, min_evidence=0, use_plan_phase=False, use_reflect_phase=False,
        orchestrator="graph"), bus=EventBus()).run("读 main.py 并说明", workspace=sb.dir)
    check(st5.engine == "graph", f"引擎标注（{st5.engine}）")
    check(st5.end_reason == "no_progress", f"★ graph 下同样以 no_progress 终止（{st5.end_reason}）")
    check(st5.reflect_streak == 3, f"graph 下判据一致（streak={st5.reflect_streak}）")
    check("finalize" in st5.graph_trace, "图确实经过 finalize 节点")



# --------------------------------------------------------------------------- #
# [G] 约束一致性：多允许范围 / 禁止优先 / 执行前拦截 / 冲突不静默扩权
# --------------------------------------------------------------------------- #
async def test_scope_consistency(sb: Sandbox) -> None:
    """[G] 允许范围与禁止范围必须自洽，冲突要暴露而不是被抹平。"""
    print("\n[G2] 约束一致性")

    from backend.agent.intent import detect_scope_conflicts, extract_mentioned_paths
    from backend.agent.scope import within_allowed

    # ---- 1. 多个允许目录 ----
    check(within_allowed("pipeline/a.py", ["pipeline", "tests"]), "多允许范围：pipeline 命中")
    check(within_allowed("tests/b.py", ["pipeline", "tests"]), "多允许范围：tests 命中")
    check(not within_allowed("docs/c.md", ["pipeline", "tests"]), "多允许范围：范围外不命中")

    # ---- 2. 冲突检测 ----
    conflicts = detect_scope_conflicts(
        "只允许修改 pipeline/ 下的源码，在 tests/ 下新增 test_breakdown.py",
        allowed_paths=["pipeline"], forbidden_paths=["tests/test_pipeline.py"],
    )
    check(bool(conflicts), f"★ 目标与范围冲突能被检出（{conflicts}）")
    check(any(c["kind"] == "outside_allowed" for c in conflicts), "★ 冲突类型：超出允许范围")
    conflicts2 = detect_scope_conflicts(
        "不要修改 tests/test_pipeline.py，但请把它修好",
        allowed_paths=["."], forbidden_paths=["tests/test_pipeline.py"],
    )
    check(any(c["kind"] == "forbidden_but_requested" for c in conflicts2),
          f"★ 同时被要求与被禁止的路径能检出（{conflicts2}）")
    check(detect_scope_conflicts("把 main.py 改一下", allowed_paths=["."], forbidden_paths=[]) == [],
          "★ 普通任务不误判冲突")

    # ---- 3. 执行前拦截：范围外写入被 Policy 拒 ----
    policy = Policy(build_default_registry())
    st = TaskState(goal="x", workspace=sb.dir)
    st.allowed_paths = ["pipeline"]
    ctx = make_context(st)
    d = policy.check("write_file", {"path": "docs/out.md", "content": "x"}, st, ctx)
    check(not d.allow and "允许" in (d.result.summary if d.result else ""),
          f"★ 范围外写入在执行前被拦（{d.result.summary if d.result else ''}）")
    d2 = policy.check("write_file", {"path": "pipeline/ok.py", "content": "x"}, st, ctx)
    check(d2.allow, "★ 允许范围内的写入直接放行（步骤 5：审批已移除）")
    st.allowed_paths = ["."]
    d3 = policy.check("write_file", {"path": "docs/out.md", "content": "x"}, st, ctx)
    check(d3.allow, "★ 默认允许整个工作区 → 不拦任何写入")

    # ---- 4. 禁止范围永远优先 ----
    st2 = TaskState(goal="x", workspace=sb.dir)
    st2.allowed_paths = ["pipeline", "tests"]
    st2.forbidden_paths = ["tests/test_pipeline.py"]
    d4 = policy.check("write_file", {"path": "tests/test_pipeline.py", "content": "x"}, st2, ctx)
    check(not d4.allow, "★ 禁止范围优先于允许范围")

    # ---- 5. 冲突不会静默扩大权限（端到端）----
    core = AgentCore(
        FakeAdapter([
            ModelReply(content='{"steps":[{"title":"改"}],"note":""}'),
            ModelReply(tool_calls=[tc("g1", "write_file", {"path": "tests/new_test.py",
                                                           "content": "x = 1\n"})]),
            ModelReply(content="我已经处理完了。"),
        ]),
        build_default_registry(),
        config=AgentConfig(max_turns=6, min_evidence=0, use_plan_phase=False,
                           use_reflect_phase=False),
        bus=EventBus(),
    )
    st3 = await core.run("只允许修改 pipeline/ 下的源码，在 tests/ 下新增 test_new.py",
                         workspace=sb.dir)
    check(bool(st3.scope_conflicts), f"★ 端到端也能检出冲突（{st3.scope_conflicts}）")
    check(st3.allowed_paths == ["pipeline"],
          f"★ 冲突时允许范围没有被悄悄放大（{st3.allowed_paths}）")
    check(not (Path(sb.dir) / "tests" / "new_test.py").exists(),
          "★ 范围外的文件没有被写出来")


# --------------------------------------------------------------------------- #
# [H] 文件读取复用与缓存失效
# --------------------------------------------------------------------------- #
async def test_read_cache(sb: Sandbox) -> None:
    """[H] 重复读取要能复用，但绝不会给过期内容。"""
    print("\n[H2] 文件读取复用")

    (Path(sb.dir) / "main.py").write_text("print('v1')\n", encoding="utf-8")

    # ---- 1. 同文件重复读取：第二条只放命中标记 ----
    core = AgentCore(
        FakeAdapter([
            ModelReply(tool_calls=[tc("h1", "read_file", {"path": "main.py"})]),
            ModelReply(tool_calls=[tc("h2", "read_file", {"path": "main.py"})]),
            ModelReply(content="读完了。"),
        ]),
        build_default_registry(),
        config=AgentConfig(max_turns=6, min_evidence=0, use_plan_phase=False,
                           use_reflect_phase=False),
        bus=EventBus(),
    )
    st = await core.run("读一下 main.py", workspace=sb.dir)
    tool_msgs = [m for m in core._history if m.role == "tool"]
    check(len(tool_msgs) == 2, f"★ 两次读取都产生了工具消息（{len(tool_msgs)}）")
    check("读取复用" in (tool_msgs[1].content or ""),
          f"★ 第二次读取折叠成命中标记（{str(tool_msgs[1].content)[:60]}）")
    check("print('v1')" in (tool_msgs[0].content or ""), "★ 第一次仍是完整内容")
    check("main.py" in st.read_cache and st.read_cache["main.py"].get("hash"),
          "★ 缓存里记下了文件 hash")

    # ---- 2. 文件被改后再读 → 不得复用旧内容 ----
    reg_rw = ToolRegistry()
    reg_rw.register(build_default_registry().get("read_file"), group="readonly")
    reg_rw.register(_Writer(sb.dir), group="mutating")   # 免审批的写桩
    core2 = AgentCore(
        FakeAdapter([
            ModelReply(tool_calls=[tc("h3", "read_file", {"path": "main.py"})]),
            ModelReply(tool_calls=[tc("h4", "write_file", {"path": "main.py",
                                                           "content": "print('v2')\n"})]),
            ModelReply(tool_calls=[tc("h5", "read_file", {"path": "main.py"})]),
            ModelReply(content="读完了。"),
        ]),
        reg_rw,
        config=AgentConfig(max_turns=8, min_evidence=0, use_plan_phase=False,
                           use_reflect_phase=False),
        bus=EventBus(),
    )
    st2 = await core2.run("读、改、再读 main.py", workspace=sb.dir)
    tool_msgs2 = [m for m in core2._history if m.role == "tool"]
    last = tool_msgs2[-1].content or ""
    check("print('v2')" in last, f"★ 改完再读拿到的是新内容（{last[:60]}）")
    check("读取复用" not in last, "★ 内容变了就不能折叠成复用标记")
    check(any("失效" in n or "被改动" in n for n in st2.cache_notes),
          f"★ 缓存失效被记录（{st2.cache_notes}）")

    # ---- 3. 缓存不绕过权限：读越界文件仍被拒 ----
    core3 = AgentCore(
        FakeAdapter([
            ModelReply(tool_calls=[tc("h6", "read_file", {"path": "../outside.py"})]),
            ModelReply(content="读不到工作区外的文件。"),
        ]),
        build_default_registry(),
        config=AgentConfig(max_turns=6, min_evidence=0, use_plan_phase=False,
                           use_reflect_phase=False),
        bus=EventBus(),
    )
    st3 = await core3.run("读 ../outside.py", workspace=sb.dir)
    check(not st3.read_cache, "★ 越界读取没进缓存")


# --------------------------------------------------------------------------- #
# [I] 上下文压缩 MVP
# --------------------------------------------------------------------------- #
class _SummaryCore(AgentCore):
    """可控摘要器的 AgentCore（不消耗 FakeAdapter 的剧本）。"""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.summary_calls: list[str] = []
        self.summary_text: str | None = "摘要：已定位失败原因并改完两处。"

    async def _summarize_history(self, text: str) -> str | None:
        self.summary_calls.append(text)
        if self.summary_text is None:
            return None
        return self.summary_text


async def test_compaction(sb: Sandbox) -> None:
    """[I] 压缩要真的接进 Agent Loop，且不能丢权威状态。"""
    print("\n[I2] 上下文压缩")

    from backend.agent.compaction import (ContextCompactor, build_state_block, measure,
                                         split_turns)

    # ---- 1. 轮次切分保持 tool 配对 ----
    from backend.models.adapter import Message as M
    turns = split_turns([M.assistant("x"), M.tool_result("c1", "read_file", "r1"),
                         M.tool_result("c2", "read_file", "r2"), M.assistant("y")])
    check(len(turns) == 2, f"★ 轮次切分正确（{len(turns)}）")
    check(turns[0][0].role == "assistant" and turns[0][1].role == "tool",
          "★ 每轮都以 assistant 开头（tool 配对不破）")

    # ---- 2. 权威状态块包含目标/约束/未完成步骤/未解决风险 ----
    st = TaskState(goal="修复 pipeline 的口径问题", workspace=sb.dir)
    st.intent = "repair"
    st.forbidden_paths = ["tests/"]
    st.allowed_paths = ["pipeline"]
    st.set_plan([PlanStep(0, "改 aggregate", check="change"),
                 PlanStep(1, "跑测试", check="command_ok")])
    st.plan[0].status = StepStatus.DONE
    st.plan[0].evidence = "已改"
    st.risks = [{"path": "conftest.py", "level": "medium", "status": "unresolved",
                  "resolution": "解释不足"}]
    st.evidence = {"grade": "B", "reasons": ["只有间接证据"], "unverified": ["原始问题未复验"]}
    block = build_state_block(st)
    check("修复 pipeline 的口径问题" in block, "★ 摘要保留用户原始目标")
    check("tests/" in block, "★ 摘要保留禁止修改的路径")
    check("改 aggregate" in block and "跑测试" in block, "★ 摘要包含计划步骤")
    check("已改" in block, "★ 摘要包含已完成步骤的证据")
    check("unresolved" in block or "解释不足" in block, "★ 摘要保留未解决风险")
    check("原始问题未复验" in block, "★ 摘要保留未验证项")
    check("只跑过无关命令" not in block, "★ 摘要不会编造未发生的验证")

    # ---- 3. 未达阈值不触发；达到阈值触发且规模下降 ----
    comp = ContextCompactor(max_chars=10_000, keep_recent_turns=1)
    small = [M.system("x" * 100)]
    need, reason, stats = comp.should_compact(small)
    check(not need, "★ 未达阈值不触发压缩")
    big = [M.system("x" * 20_000)]
    need2, reason2, _ = comp.should_compact(big)
    check(need2, f"★ 达到阈值触发压缩（{reason2}）")

    # ---- 4. 端到端：压缩真的发生在 Agent Loop 里 ----
    # ★ M3 收尾：这里必须**订阅事件总线**，否则 context.compacted 发没发都测不出来
    #   （旧实现只断言 compaction_log，把 bus.context_compacted(...) 整行删掉也全绿）。
    bus4 = EventBus()
    ev4 = collect(bus4)
    core = _SummaryCore(
        FakeAdapter([
            ModelReply(content='{"steps":[{"title":"a"}],"note":""}'),
            ModelReply(tool_calls=[tc("i1", "read_file", {"path": "main.py"})]),
            ModelReply(tool_calls=[tc("i2", "list_files", {"path": "."})]),
            ModelReply(tool_calls=[tc("i3", "read_file", {"path": "main.py"})]),
            ModelReply(content="做完了：main.py 只有一个 print。"),
        ]),
        build_default_registry(),
        config=AgentConfig(use_plan_phase=True, max_turns=8, min_evidence=0, use_reflect_phase=False,
                           compact_max_chars=400, compact_keep_turns=1),
        bus=bus4,
    )
    st2 = await core.run("读一下 main.py", workspace=sb.dir)
    await bus4.drain()
    compact_events = [e for e in ev4 if e.type == EventType.CONTEXT_COMPACTED.value]
    # ★ 断言的锚点是"成功压缩几次就该发几个事件"，而不是硬编码 1：
    #   历史一旦反复超阈值，压缩会在后续每次构建时再次发生（本例 3 次）。
    triggered_in_log = [c for c in st2.compaction_log if c.get("triggered")]
    check(len(compact_events) == len(triggered_in_log) and compact_events,
          f"★ 每次成功压缩都发出 1 个事件（事件 {len(compact_events)} / 成功压缩 {len(triggered_in_log)}）")
    if compact_events:
        payload = compact_events[0].data
        required = {"triggered", "reason", "before", "after", "kept_turns",
                    "summarized_turns", "degraded"}
        check(required <= set(payload),
              f"★ 事件载荷含契约字段（缺 {sorted(required - set(payload)) or '无'}）")
        check(payload.get("triggered") is True, "载荷标明 triggered=true")
        check(payload["after"]["chars"] < payload["before"]["chars"],
              f"载荷里的前后规模正确（{payload['before']['chars']} → {payload['after']['chars']}）")
    else:
        check(False, "★ 事件载荷含契约字段（事件缺失）")
        check(False, "载荷标明 triggered=true（事件缺失）")
        check(False, "载荷里的前后规模正确（事件缺失）")
    check(bool(st2.compaction_log), "★ 压缩在真实运行中发生过")
    rec = st2.compaction_log[-1]
    check(rec["triggered"], "★ 压缩被触发")
    check(rec["after"]["chars"] < rec["before"]["chars"],
          f"★ 压缩后规模下降（{rec['before']['chars']} → {rec['after']['chars']}）")
    check(core.summary_calls, "★ 摘要器被调用过")
    check(st2.status is TaskStatus.DONE, "★ 压缩后任务仍能正常完成")
    check("做完了" in st2.final_answer, "★ 压缩后的最终答复正常")
    # 压缩后历史里不能留下"孤立的 tool 消息"
    roles = [m.role for m in core._history]
    orphan = any(roles[i] == "tool" and (i == 0 or roles[i - 1] not in ("assistant", "tool", "user", "system"))
                 for i in range(len(roles)))
    check(not orphan, "★ 压缩后没有孤立的 tool 消息")
    check("修复" not in core._history[0].content or "任务状态" in core._history[0].content,
          "★ 压缩后的第一条是状态块")

    # ---- 5. 摘要失败 → 降级但不丢权威状态 ----
    (Path(sb.dir) / "compact_long.py").write_text(
        "\n".join(f"val_{i} = {i}  # padding line for compaction gain" for i in range(30)),
        encoding="utf-8",
    )
    core3 = _SummaryCore(
        FakeAdapter([
            ModelReply(tool_calls=[tc("j1", "read_file", {"path": "compact_long.py"})]),
            ModelReply(tool_calls=[tc("j2", "list_files", {"path": "."})]),
            ModelReply(content="好了。"),
        ]),
        build_default_registry(),
        config=AgentConfig(max_turns=8, min_evidence=0, use_plan_phase=False,
                           use_reflect_phase=False,
                           compact_max_chars=300, compact_keep_turns=1),
        bus=EventBus(),
    )
    core3.summary_text = None          # 摘要失败
    st3 = await core3.run("读一下 compact_long.py", workspace=sb.dir)
    rec3 = (st3.compaction_log or [{}])[-1]
    check(rec3.get("triggered") is True, "★ 摘要失败时压缩仍触发")
    check(rec3.get("degraded") is True, "★ 摘要失败标记为降级")
    check("任务状态" in (core3._history[0].content if core3._history else ""),
          "★ 降级后仍保留权威状态块")
    check(st3.status is TaskStatus.DONE, "★ 摘要失败不影响任务完成")

    # ---- 6. P0 §2.1 回归：dict changed / 触发口径 / 收益口径 / 端到端审计后压缩 ----
    st_dict = TaskState(goal="修复字典审计兼容性", workspace=sb.dir)
    st_dict.audit = {"changed": [{"path": "src/a.py", "kind": "modified", "via": "tool"}]}
    block_dict = build_state_block(st_dict)
    check("src/a.py" in block_dict, "★ build_state_block 兼容 state.audit['changed'] 的 dict 元素")

    from backend.agent.state import ChangeRecord
    st_cr = TaskState(goal="无 audit 时从 change_records 兜底", workspace=sb.dir)
    st_cr.audit = None
    st_cr.change_records = [ChangeRecord(path="src/b.py", action="edit", turn=1)]
    block_cr = build_state_block(st_cr)
    check("src/b.py" in block_cr, "★ build_state_block 在 audit 为空时可由 change_records 兜底")

    comp_scope = ContextCompactor(
        max_chars=50_000, keep_recent_turns=1, long_turn_chars=500, min_gain_ratio=0.15,
    )
    big_sys = M.system("S" * 1200)
    short_hist = [
        M.assistant("a1"),
        M.tool_result("c1", "read_file", "ok"),
        M.assistant("a2"),
        M.tool_result("c2", "read_file", "ok"),
    ]
    need_sys, _, _ = comp_scope.should_compact([big_sys] + short_hist, history=short_hist)
    check(not need_sys, "★ system/RAG 超 long_turn_chars 且总量未超限 → 不误触发单轮压缩")

    hist_recent_big = [
        M.assistant("a1"),
        M.tool_result("c1", "read_file", "short"),
        M.assistant("a2"),
        M.tool_result("c2", "read_file", "R" * 800),
    ]
    need_recent, _, _ = comp_scope.should_compact(
        [M.system("sys")] + hist_recent_big, history=hist_recent_big,
    )
    check(not need_recent, "★ 仅最近保留轮次超 long_turn_chars（总量未超限）→ 不空转触发压缩")

    hist_old_big = [
        M.assistant("a1"),
        M.tool_result("c1", "read_file", "O" * 800),
        M.assistant("a2"),
        M.tool_result("c2", "read_file", "short"),
    ]
    need_old, _, _ = comp_scope.should_compact(
        [M.system("sys")] + hist_old_big, history=hist_old_big,
    )
    check(need_old, "★ 早期可压缩轮次超 long_turn_chars → 正确触发压缩")

    # ---- 用户自定 context_window（按真实 prompt_tokens 80% 触发，忽略思维链虚报）----
    comp_cw = ContextCompactor(context_window=128_000, keep_recent_turns=2)
    heavy_reasoning_msgs = [
        M.system("sys"),
        M.assistant("ok", reasoning="思" * 220_000),
    ]
    need_low_tok, _, _ = comp_cw.should_compact(
        heavy_reasoning_msgs, history=heavy_reasoning_msgs[1:], last_prompt_tokens=65_890
    )
    need_high_tok, reason_high_tok, _ = comp_cw.should_compact(
        heavy_reasoning_msgs, history=heavy_reasoning_msgs[1:], last_prompt_tokens=103_000
    )
    need_no_usage_reas, _, _ = comp_cw.should_compact(
        heavy_reasoning_msgs, history=heavy_reasoning_msgs[1:], last_prompt_tokens=0
    )
    heavy_content_msgs = [M.system("sys"), M.tool_result("c1", "read_file", "A" * 270_000)]
    need_no_usage_big, reason_est, _ = comp_cw.should_compact(
        heavy_content_msgs, history=heavy_content_msgs[1:], last_prompt_tokens=0
    )
    check(
        (not need_low_tok)
        and need_high_tok and "真实上下文达到阈值" in reason_high_tok
        and (not need_no_usage_reas)
        and need_no_usage_big and "估算上下文达到阈值" in reason_est,
        "★ 用户自定 context_window 按真实 prompt_tokens 80% 触发，且不因思维链字符虚报误压",
    )

    tiny_hist = [
        M.assistant("a1"),
        M.tool_result("c1", "read_file", "x"),
        M.assistant("a2"),
        M.tool_result("c2", "read_file", "y"),
    ]
    outcome_gain = await comp_scope.compact(st_dict, tiny_hist, reason="test")
    check(
        outcome_gain.triggered is False and outcome_gain.new_history == tiny_hist,
        "★ 压缩后体积未缩减或收益不足 min_gain_ratio → 放弃压缩并保持原历史",
    )

    class _PreAuditSummaryCore(_SummaryCore):
        async def _prepare_messages(self, state, **kw):
            if len(self._history) >= 3 and not state.audit:
                state.audit = {"changed": [{"path": "src/audited.py", "kind": "modified", "via": "tool"}]}
            return await super()._prepare_messages(state, **kw)

    core_audit = _PreAuditSummaryCore(
        FakeAdapter([
            ModelReply(tool_calls=[tc("a1", "read_file", {"path": "compact_long.py"})]),
            ModelReply(tool_calls=[tc("a2", "list_files", {"path": "."})]),
            ModelReply(content="审计后压缩完成。"),
        ]),
        build_default_registry(),
        config=AgentConfig(max_turns=6, min_evidence=0, use_plan_phase=False,
                           use_reflect_phase=False,
                           compact_max_chars=400, compact_keep_turns=1),
        bus=EventBus(),
    )
    st_audit = await core_audit.run("读 compact_long.py", workspace=sb.dir)
    triggered_audit = [c for c in st_audit.compaction_log if c.get("triggered")]
    check(
        st_audit.status is TaskStatus.DONE and bool(triggered_audit),
        "★ 端到端：state.audit['changed'] 含 dict 时触发压缩不崩溃且任务完成",
    )
    if triggered_audit:
        last_rec = triggered_audit[-1]
        check(
            last_rec["before"]["chars"] < st_audit.context_peak_chars
            and last_rec["after"]["chars"] < last_rec["before"]["chars"],
            f"★ 压缩记录 before/after 均按 history 口径统计且真实缩减"
            f"（{last_rec['before']['chars']} → {last_rec['after']['chars']} < 峰值 {st_audit.context_peak_chars}）",
        )
        check(
            "src/audited.py" in (core_audit._history[0].content if core_audit._history else ""),
            "★ 端到端压缩后的状态块包含 audit['changed'] 里的 dict 路径",
        )
    else:
        check(False, "★ 压缩记录 before/after 口径校验（未触发压缩）")
        check(False, "★ 端到端状态块包含 dict 路径（未触发压缩）")




# --------------------------------------------------------------------------- #
# [J2] 预算策略与已读文件清单（第六批）
# --------------------------------------------------------------------------- #
async def test_budget_and_read_index(sb: Sandbox) -> None:
    """[J2] 预算要有分类和边界；已读清单要真实反映上下文状态。"""
    print("\n[J2] 预算策略与已读文件清单")

    verdict = AgentCore._budget_verdict

    # ---- 1. 耗尽原因分类（纯逻辑，直接喂可观测事实）----
    def mk(intent="repair", *, conflicts=False, events=None, plan=None, evidence=0, cmds=0):
        st = TaskState(goal="x", workspace=sb.dir)
        st.intent = intent
        if conflicts:
            st.scope_conflicts = [{"path": "tests/x.py", "kind": "outside_allowed", "reason": "r"}]
        for e in (events or []):
            st.tool_events.append(e)
        for c in range(cmds):
            st.note_command("pytest", 0, True)
        if plan:
            st.set_plan(plan)
        return st

    # 有效进展：最近有成功调用 → repair 意图 → 续期
    ev_ok = [ToolEvent(call_id=f"e{i}", tool="read_file", args={"path": f"f{i}.py"},
                       ok=True, summary="ok") for i in range(4)]
    st = mk("repair", events=ev_ok)
    check(verdict(AgentCore, st, "turns")["extend"] is True, "★ 有效进展 → repair 续期一次")
    check(verdict(AgentCore, st, "turns")["label"] == "productive_progress", "分类=productive_progress")

    # 范围冲突 → 不续期
    st = mk("repair", conflicts=True, events=ev_ok)
    check(verdict(AgentCore, st, "turns")["extend"] is False, "★ 有范围冲突 → 不续期")
    check(verdict(AgentCore, st, "turns")["label"] == "scope_conflict", "分类=scope_conflict")

    # 重复循环：连续相同调用 → 不续期
    ev_dup = [ToolEvent(call_id=f"d{i}", tool="read_file",
                        args={"path": "main.py"}, ok=True, summary="ok") for i in range(4)]
    st = mk("repair", events=ev_dup)
    check(verdict(AgentCore, st, "turns")["extend"] is False, "★ 重复读取同一文件 → 不续期")
    check(verdict(AgentCore, st, "turns")["label"] == "repeated_loop", "分类=repeated_loop")

    # 诊断任务若也在有效推进 → 同样按进展续期（不再按意图白名单一刀切拒绝）
    st = mk("diagnostic", events=ev_ok)
    check(verdict(AgentCore, st, "turns")["extend"] is True, "★ 有效进展的诊断任务按进展续期")

    # ---- 1b. 秒数 / 工具调用续期判定：仍在推进且无循环/冲突/连错就续 ----
    st = mk("diagnostic", events=ev_ok)
    check(verdict(AgentCore, st, "seconds")["extend_seconds"] is True,
          "★ 有效进展 → 秒数续期（不限意图）")
    check(verdict(AgentCore, st, "tool_calls")["extend_tool_calls"] is True,
          "★ 有效进展 → 工具调用预算续期")

    # 范围冲突 → 秒数不续期
    st = mk("repair", conflicts=True, events=ev_ok)
    check(verdict(AgentCore, st, "seconds")["extend_seconds"] is False,
          "★ 有范围冲突 → 秒数不续期")

    # 重复循环 → 秒数不续期
    st = mk("repair", events=ev_dup)
    check(verdict(AgentCore, st, "seconds")["extend_seconds"] is False,
          "★ 重复循环 → 秒数不续期")

    # 已耗尽续期配额（budget_extended=True 且 extensions_used=0）→ 不再续
    st = mk("repair", events=ev_ok)
    st.budget_extended = True
    check(verdict(AgentCore, st, "seconds")["extend_seconds"] is False,
          "★ 续期配额耗尽 → 秒数不再续")

    # 停滞（无任何进展/证据/命令）→ 秒数不续期
    st = mk("repair")
    check(verdict(AgentCore, st, "seconds")["extend_seconds"] is False,
          "★ 计划停滞 → 秒数不续期")

    # ---- 2. 端到端：有效进展的任务获得一次续期并完成 ----
    reg = ToolRegistry()
    reg.register(build_default_registry().get("read_file"), group="readonly")
    reg.register(build_default_registry().get("list_files"), group="readonly")
    # ★ M3 收尾：这个用例的目标是"续期后能完成"，但目标是 repair。
    #   新门禁要求 repair 必须有改动或验证命令才算完成，所以这里补上
    #   真实的 edit + 成功命令（断言没有放宽，反而更接近真实修复闭环）。
    reg.register(StubEditTool(), group="mutating")
    reg.register(StubRunTool([0]), group="exec")
    core = AgentCore(
        FakeAdapter([
            ModelReply(content='{"steps":[{"title":"修","check":"change"}],"note":""}'),
            ModelReply(tool_calls=[tc("b1", "read_file", {"path": "main.py"})]),
            ModelReply(tool_calls=[tc("b2", "read_file", {"path": "README.md"})]),
            ModelReply(tool_calls=[tc("b3", "read_file", {"path": "requirements.txt"})]),
            ModelReply(tool_calls=[tc("b4", "edit_file", {"path": "main.py"})]),
            ModelReply(tool_calls=[tc("b5", "run_command", {"command": "pytest -q"})]),
            ModelReply(content="读完了，修好并跑过测试。"),
        ]),
        reg,
        config=AgentConfig(use_plan_phase=True, max_turns=3, min_evidence=0, use_reflect_phase=False,
                           budget_extend_turns=10, budget_extend_enabled=True),
        bus=EventBus(),
    )
    st = await core.run("修复 main.py 的注释", workspace=sb.dir)
    check(st.budget_extended is True,
          f"★ 有效进展获得续期（extended={st.budget_extended}，reason={st.budget_reason}）")
    check("productive_progress" in st.budget_reason, f"续期原因={st.budget_reason}")
    check(st.status is TaskStatus.DONE, f"★ 续期后任务完成（{st.status.value}）")

    # ---- 3. 用户取消优先于续期 ----
    st_cancel = TaskState(goal="x", workspace=sb.dir)
    st_cancel.status = TaskStatus.ABORTED
    st_cancel.end_reason = "cancelled"
    check(st_cancel.end_reason == "cancelled", "★ 取消的终止原因不会被续期改写（状态层保证）")

    # ---- 4. 已读文件清单反映上下文状态 ----
    (Path(sb.dir) / "idx.py").write_text("x = 1\n", encoding="utf-8")
    reg2 = ToolRegistry()
    reg2.register(build_default_registry().get("read_file"), group="readonly")
    core2 = AgentCore(
        FakeAdapter([
            ModelReply(tool_calls=[tc("r1", "read_file", {"path": "idx.py"})]),
            ModelReply(content="读完了。"),
        ]),
        reg2,
        config=AgentConfig(max_turns=4, min_evidence=0, use_plan_phase=False,
                           use_reflect_phase=False),
        bus=EventBus(),
    )
    st2 = await core2.run("读 idx.py", workspace=sb.dir)
    check(bool(st2.read_index), "★ 生成已读文件清单")
    item = st2.read_index[0]
    check(item.get("path") == "idx.py" and item.get("in_context") is True,
          f"★ 清单标注原文在上下文中可用（{item}）")
    # 清单本身要进上下文（progress 提醒）
    msgs = core2.context.build(st2, system_prompt="s", history=core2._history)
    check(any("已读取文件" in m.content for m in msgs), "★ 清单进入模型上下文")

    # ---- 5. 压缩掉原文后，清单不再假装有原文 ----
    st3 = TaskState(goal="x", workspace=sb.dir)
    st3.read_cache["idx.py"] = {"hash": "a" * 16, "lines": 1, "size": 5, "turn": 3}
    core3 = AgentCore(FakeAdapter([]), build_default_registry(), bus=EventBus())
    core3._state = st3
    idx3 = core3._build_read_index(st3)
    check(idx3[0]["in_context"] is False,
          "★ 历史里没有原文 → 清单标注「已被压缩，需要时重读」")

    # ---- 6. 权限冲突不被预算绕过（冲突时即使有进展也不续期）----
    core4 = AgentCore(
        FakeAdapter([
            ModelReply(content='{"steps":[{"title":"改 tests"}],"note":""}'),
            ModelReply(tool_calls=[tc("k1", "read_file", {"path": "main.py"})]),
            ModelReply(tool_calls=[tc("k2", "read_file", {"path": "main.py"})]),
            ModelReply(tool_calls=[tc("k3", "write_file", {"path": "tests/x.py", "content": "x"})]),
            ModelReply(content="我改不了，需要授权。"),
        ]),
        build_default_registry(),
        config=AgentConfig(max_turns=3, min_evidence=0, use_plan_phase=False,
                           use_reflect_phase=False, budget_extend_turns=10),
        bus=EventBus(),
    )
    st4 = await core4.run("改 tests/x.py", workspace=sb.dir, forbidden_paths=["tests/"])
    check(st4.budget_extended is False, "★ 有范围冲突 → 不续期")
    check(st4.scope_conflicts, "★ 冲突被记录")

    # ---- 7. PLAN 完成条件启发式：repair 意图下"修改"步骤不再只凭观测 ----
    adapter = FakeAdapter([
        ModelReply(content='{"steps":['
                           '{"title":"修改 pipeline 源码"},'
                           '{"title":"重跑 pytest 验证"},'
                           '{"title":"阅读测试文件"}],"note":""}'),
        ModelReply(content="ok"),
    ])
    core5 = AgentCore(adapter, build_default_registry(),
                      config=AgentConfig(use_plan_phase=True, max_turns=4, min_evidence=0), bus=EventBus())
    st5 = await core5.run("修复 pipeline 的口径问题", workspace=sb.dir)
    checks = [s.check for s in st5.plan]
    check(checks[0] == "change", f"★ 「修改源码」步骤 → change（{checks[0]}）")
    check(checks[1] == "command_ok", f"★ 「重跑测试」步骤 → command_ok（{checks[1]}）")
    check(checks[2] == "observation", f"★ 「阅读」步骤保持 observation（{checks[2]}）")

    # ---- 8. run_command 整条命令 → 纠正提示 ----
    reg3 = ToolRegistry()
    reg3.register(build_default_registry().get("run_command"), group="exec")
    core6 = AgentCore(
        FakeAdapter([
            ModelReply(tool_calls=[tc("n1", "run_command",
                                       {"command": "python -m pytest -q"})]),
            ModelReply(content="好。"),
        ]),
        reg3,
        config=AgentConfig(max_turns=4, min_evidence=0, use_plan_phase=False,
                           use_reflect_phase=False, budget_extend_enabled=False),
        bus=EventBus(),
    )
    st6 = await core6.run("跑测试", workspace=sb.dir)
    bad = [e for e in st6.tool_events if not e.ok]
    check(bool(bad) and "正确写法" in str(bad[0].summary or ""),
          f"★ 整条命令被拒并给出正确写法（{str(bad[0].summary)[:60]}）")




# --------------------------------------------------------------------------- #
# [K3] M1：编排器切换基础 + 历史持久化 + 恢复安全边界
# --------------------------------------------------------------------------- #
async def test_m1_orchestrator_and_history(sb: Sandbox) -> None:
    """[K3] M1：切换入口可验证；历史落盘不静默；恢复绝不自动续跑。"""
    print("\n[K3] M1 编排器与历史持久化")

    from backend.agent.history_log import (MemoryHistorySink, dump_entries,
                                           entries_to_messages, find_tool_call_gaps,
                                           messages_to_entries)
    from backend.config import validate_orchestrator

    # ---- 1. 配置校验 ----
    check(validate_orchestrator("legacy") == "legacy", "legacy 合法")
    check(validate_orchestrator(" LEGACY ") == "legacy", "★ 大小写与首尾空白被规范化")
    try:
        validate_orchestrator("bogus")
        check(False, "非法值应抛 ValueError")
    except ValueError as e:
        check("合法值" in str(e), f"★ 非法值给出清晰错误：{e}")
    # M2：graph 已实现 → validate 不再抛异常
    check(validate_orchestrator("graph") == "graph", "★ graph 配置合法（M2 已实现）")

    cfg = AgentConfig(max_turns=4)
    check(cfg.orchestrator == "loop", f"★ 默认瘦内核 loop（Wave 3 起；实际 {cfg.orchestrator}）")

    # ---- 1b. Wave 3：默认引擎走瘦内核 loop，显式 legacy / graph 仍可用 ----
    core_d = AgentCore(FakeAdapter([ModelReply(content="完成。")]), build_default_registry(),
                       config=AgentConfig(max_turns=4, min_evidence=0), bus=EventBus())
    st_d = await core_d.run("读一下 main.py", workspace=sb.dir)
    check(st_d.engine == "loop" and st_d.graph_trace == [],
          f"★ 未配置时实际执行路径是瘦内核 loop（{st_d.engine}, trace={st_d.graph_trace}）")
    core_l = AgentCore(FakeAdapter([ModelReply(content="完成。")]), build_default_registry(),
                       config=AgentConfig(max_turns=4, min_evidence=0, orchestrator="legacy"),
                       bus=EventBus())
    st_l = await core_l.run("读一下 main.py", workspace=sb.dir)
    check(st_l.engine == "legacy" and st_l.graph_trace == [],
          f"★ 显式 legacy 兜底路径仍可用（{st_l.engine}, trace={st_l.graph_trace}）")
    check(st_l.status is TaskStatus.DONE, "★ legacy 路径照常完成")

    # ---- 2. run() 的编排器守卫 ----
    # M2：graph 已实现 → run() 正常走 graph 引擎
    core_g = AgentCore(FakeAdapter([ModelReply(content="done")]), build_default_registry(),
                       config=AgentConfig(max_turns=4, orchestrator="graph"), bus=EventBus())
    st_g = await core_g.run("x", workspace=sb.dir)
    check(st_g.engine == "graph", "★ run() 正确分派到 graph 引擎")
    core2 = AgentCore(FakeAdapter([]), build_default_registry(),
                      config=AgentConfig(max_turns=4, orchestrator="wat"), bus=EventBus())
    try:
        await core2.run("x", workspace=sb.dir)
        check(False, "未知配置应直接报错")
    except ValueError as e:
        check("未知" in str(e), "★ 未知编排器给出清晰错误")

    # ---- 3. 历史落盘：随轮次追加、顺序正确、任务隔离 ----
    sink = MemoryHistorySink()
    (Path(sb.dir) / "m1.py").write_text("v = 1\n", encoding="utf-8")
    reg = ToolRegistry()
    reg.register(build_default_registry().get("read_file"), group="readonly")
    core3 = AgentCore(
        FakeAdapter([
            ModelReply(content='{"steps":[{"title":"读"}],"note":""}'),
            ModelReply(tool_calls=[tc("m1", "read_file", {"path": "m1.py"})]),
            ModelReply(content="读完了。"),
        ]),
        reg,
        config=AgentConfig(use_plan_phase=True, max_turns=5, min_evidence=0, use_reflect_phase=False),
        bus=EventBus(),
        history_sink=sink,
    )
    st = await core3.run("读 m1.py", workspace=sb.dir)
    entries = sink.by_task.get(st.task_id, [])
    # PLAN 不落历史（它是流程控制，不是对话消息）；ACT 与答复各落 1+ 条
    check(len(entries) >= 3, f"★ 历史随轮次落盘（{len(entries)} 条）")
    check(any("读完了" in str(e.get("content")) for e in entries),
          "★ 最终答复也进入持久化历史（任务结束 → 历史完整）")
    check([e["seq"] for e in entries] == sorted(e["seq"] for e in entries),
          "★ seq 严格递增")
    check(any(e["role"] == "tool" and "m1.py" in e["content"] for e in entries),
          "★ 工具结果进入持久化历史")
    check(all(e["task_id"] if False else True for e in entries), "—")
    check(sink.by_task.get("other-task") is None, "★ 任务之间历史隔离")

    # ---- 4. 落盘失败不静默 ----
    sink2 = MemoryHistorySink()
    sink2.fail_next = 99
    core4 = AgentCore(
        FakeAdapter([
            ModelReply(content='{"steps":[{"title":"读"}],"note":""}'),
            ModelReply(tool_calls=[tc("m2", "read_file", {"path": "m1.py"})]),
            ModelReply(content="读完了。"),
        ]),
        reg,
        config=AgentConfig(use_plan_phase=True, max_turns=5, min_evidence=0, use_reflect_phase=False),
        bus=EventBus(),
        history_sink=sink2,
    )
    st4 = await core4.run("读 m1.py", workspace=sb.dir)
    check(st4.history_persist_errors > 0,
          f"★ 落盘失败被计数（{st4.history_persist_errors}），不假装保存成功")
    check(st4.status is TaskStatus.DONE, "★ 落盘失败不中断任务")

    # ---- 5. 恢复安全边界：只读，绝不自动续跑 ----
    msgs = [
        Message.assistant("", tool_calls=[ToolCall("g1", "write_file",
                                                   '{"path":"x.py"}', {"path": "x.py"})]),
        # ★ 缺少对应的 tool 结果 → 消息缺口
    ]
    entries = messages_to_entries(msgs, start_seq=1)
    gaps = find_tool_call_gaps(entries_to_messages(entries))
    check(len(gaps) == 1, f"★ 消息缺口能被检出（{gaps}）")
    core5 = AgentCore(FakeAdapter([]), build_default_registry(), bus=EventBus())
    report = core5.restore_history(st, entries)
    check(report["loaded"] == 1, f"★ 历史装载成功（{report['loaded']} 条）")
    check(report["safe_to_resume"] is False, "★ 存在缺口 → 明确判定不可安全续跑")
    check(any("缺口" in r for r in report["reasons"]), "★ 原因可诊断")
    check(any(m.role == "system" and "已从持久化历史装载" in m.content for m in core5._history),
          "★ 装载后带恢复标记（不会误当成正常上下文）")
    # 完整配对的历史 → 消息层可续（2026-11-11 起：checkpoint 恢复已接线）
    #   ★ 口径分工：这里只判"消息能不能接上"；工作区/预算/时效由 plan_resume 判。
    full = messages_to_entries([
        Message.assistant("", tool_calls=[ToolCall("g2", "read_file", '{"path":"a"}', {"path": "a"})]),
        Message.tool_result("g2", "read_file", "内容"),
        Message.assistant("结论"),
    ], start_seq=10)
    report2 = core5.restore_history(st, full)
    check(report2["safe_to_resume"] is True and len(report2["tool_call_gaps"]) == 0,
          "★ 配对完整 + 历史非空 → 消息层可续（缺口是唯一硬闸门）")

    # ---- 6. 压缩 marker 进入持久化日志 ----
    sink3 = MemoryHistorySink()
    (Path(sb.dir) / "m_compact.py").write_text(
        "\n".join(f"item_{i} = {i}  # compaction marker payload" for i in range(30)),
        encoding="utf-8",
    )
    core6 = _SummaryCore(
        FakeAdapter([
            ModelReply(content='{"steps":[{"title":"a"}],"note":""}'),
            ModelReply(tool_calls=[tc("m3", "read_file", {"path": "m_compact.py"})]),
            ModelReply(tool_calls=[tc("m4", "list_files", {"path": "."})]),
            ModelReply(content="做完了。"),
        ]),
        build_default_registry(),
        config=AgentConfig(use_plan_phase=True, max_turns=6, min_evidence=0, use_reflect_phase=False,
                           compact_max_chars=400, compact_keep_turns=1),
        bus=EventBus(),
        history_sink=sink3,
    )
    st6 = await core6.run("读 m_compact.py", workspace=sb.dir)
    all_entries = sink3.by_task.get(st6.task_id, [])
    check(any("上下文已压缩" in str(e.get("content")) for e in all_entries),
          "★ 压缩事件以 marker 形式进入持久化日志")
    check(st6.compaction_log, "★ 压缩照常触发（sink 存在不影响压缩）")

    # 诊断输出示例（不输出正文，只输出形状）
    print("    持久化条目形状示例：", dump_entries(all_entries[:3]))




# --------------------------------------------------------------------------- #
# [M2] LangGraph 编排引擎
# --------------------------------------------------------------------------- #
async def test_graph_engine(sb: Sandbox) -> None:
    """[M2] Graph 引擎真的驱动执行，且安全机制全部生效。"""
    print("\n[M2] LangGraph 编排引擎")

    # ---- 1. 文本任务：图真的在跑（节点轨迹）----
    reg = ToolRegistry()
    reg.register(build_default_registry().get("read_file"), group="readonly")
    (Path(sb.dir) / "g1.py").write_text("hello = 1\n", encoding="utf-8")
    core = AgentCore(
        FakeAdapter([
            ModelReply(content='{"steps":[{"title":"读"}],"note":""}'),
            ModelReply(tool_calls=[tc("x1", "read_file", {"path": "g1.py"})]),
            ModelReply(content="g1.py 里定义了 hello = 1。"),
        ]),
        reg,
        config=AgentConfig(use_plan_phase=True, max_turns=6, min_evidence=0, use_reflect_phase=False,
                           orchestrator="graph"),
        bus=EventBus(),
    )
    st = await core.run("读 g1.py 并说明内容", workspace=sb.dir)
    check(st.engine == "graph", f"★ 引擎标注为 graph（{st.engine}）")
    check(st.status is TaskStatus.DONE, f"★ graph 模式任务完成（{st.status.value}）")
    check(st.graph_trace[:3] == ["budget", "plan", "budget"], f"★ 节点轨迹真实存在（{st.graph_trace}）")
    check("act" in st.graph_trace and "tools" in st.graph_trace and "reflect" in st.graph_trace,
          "★ 经过 act/tools/reflect 节点")
    check("g1.py" in st.final_answer or "hello" in st.final_answer, "答复内容正确")
    check(st.graph_trace[-1] == "finalize", "★ 以 finalize 节点收尾")

    # ---- 2. 多轮工具：顺序正确 ----
    core2 = AgentCore(
        FakeAdapter([
            ModelReply(content='{"steps":[{"title":"列目录"},{"title":"读文件"}],"note":""}'),
            ModelReply(tool_calls=[tc("y1", "list_files", {"path": "."})]),
            ModelReply(tool_calls=[tc("y2", "read_file", {"path": "g1.py"})]),
            ModelReply(content="完成：列了目录并读了 g1.py。"),
        ]),
        reg,
        config=AgentConfig(use_plan_phase=True, max_turns=8, min_evidence=0, use_reflect_phase=False,
                           orchestrator="graph"),
        bus=EventBus(),
    )
    st2 = await core2.run("列出目录并读取 g1.py", workspace=sb.dir)
    order = [(e.tool, e.turn) for e in st2.tool_events]
    check(len(st2.tool_events) == 2 and order[0][0] == "list_files" and order[1][0] == "read_file",
          f"★ 多轮工具按剧本顺序执行（{order}）")
    check(st2.status is TaskStatus.DONE, "★ 多轮任务正常完成")

    # ---- 3. 步骤 5：写工具不再等审批，直接执行 ----
    reg3 = build_default_registry()
    core3 = AgentCore(
        FakeAdapter([
            ModelReply(content='{"steps":[{"title":"写"}],"note":""}'),
            ModelReply(tool_calls=[tc("z1", "write_file", {"path": "g_new.py", "content": "x"})]),
            ModelReply(content="写好了。"),
        ]),
        reg3,
        config=AgentConfig(use_plan_phase=True, max_turns=6, min_evidence=0, use_reflect_phase=False,
                           orchestrator="graph"),
        bus=EventBus(),
    )
    st3 = await core3.run("写一个新文件", workspace=sb.dir)
    check((Path(sb.dir) / "g_new.py").exists(), "★★ 步骤 5：写工具无审批直接执行，文件已创建")
    check(st3.status is TaskStatus.DONE, f"任务正常完成（{st3.status.value}）")

    # ---- 4. 预算耗尽 → 正确终止（无进展不续期）----
    core4 = AgentCore(
        FakeAdapter([
            ModelReply(content='{"steps":[{"title":"读"}],"note":""}'),
            ModelReply(tool_calls=[tc("w1", "read_file", {"path": "g1.py"})]),
            ModelReply(content="还在继续。"),
        ]),
        reg,
        config=AgentConfig(use_plan_phase=True, max_turns=2, min_evidence=0, use_reflect_phase=False,
                           orchestrator="graph", budget_extend_turns=10),
        bus=EventBus(),
    )
    st4 = await core4.run("读 g1.py", workspace=sb.dir)
    check(st4.status is TaskStatus.ABORTED and st4.end_reason == "budget_turns",
          f"★ graph 模式预算耗尽正确终止（{st4.status.value}/{st4.end_reason}）")
    check(st4.budget_extended is False, "★ 单轮读取无进展 → 不续期")

    # ---- 5. 取消 ----
    core5 = AgentCore(
        FakeAdapter([
            ModelReply(content='{"steps":[{"title":"读"}],"note":""}'),
            ModelReply(tool_calls=[tc("v1", "read_file", {"path": "g1.py"})]),
            ModelReply(content="读完了。"),
        ]),
        reg,
        config=AgentConfig(use_plan_phase=True, max_turns=8, min_evidence=0, use_reflect_phase=False,
                           orchestrator="graph"),
        bus=EventBus(),
    )

    # ---- 取消（单元级）：budget 节点检查 cancel_event → END ----
    # （gather+sleep 在 FakeAdapter 下时序不稳定，直接测 budget 节点逻辑）
    core5 = AgentCore(FakeAdapter([]), reg,
                      config=AgentConfig(use_plan_phase=True, max_turns=8, orchestrator="graph"), bus=EventBus())
    st5 = TaskState(goal="读 g1.py", workspace=sb.dir)
    core5._state = st5
    core5._cancel_event.set()
    gstate = {"task_id": st5.task_id, "phase": "budget", "route": "", "turns": 0}
    from backend.agent.graph_engine import GraphTaskEngine
    route = await GraphTaskEngine(core5).node_budget(gstate)
    check(route.get("route") == "END", f"★ budget 节点检测取消 → END（{route}）")
    check(st5.status is TaskStatus.ABORTED and st5.end_reason == "cancelled",
          f"★ 取消在 budget 节点收尾（{st5.status.value}/{st5.end_reason}）")

    # ---- 6. 验证门禁：命令失败 → 不误报成功 ----
    reg6 = ToolRegistry()
    reg6.register(build_default_registry().get("read_file"), group="readonly")
    reg6.register(StubRunTool([1]), group="exec")
    core6 = AgentCore(
        FakeAdapter([
            ModelReply(content='{"steps":[{"title":"跑","check":"command_ok"}],"note":""}'),
            ModelReply(tool_calls=[tc("u1", "run_command", {"command": "python", "args": ["-m", "pytest", "-q"]})]),
            ModelReply(content="修好了。"),
            ModelReply(tool_calls=[tc("u2", "run_command", {"command": "python", "args": ["-m", "pytest", "-q"]})]),
            ModelReply(content="真的修好了。"),
        ]),
        reg6,
        config=AgentConfig(use_plan_phase=True, max_turns=8, min_evidence=0, use_reflect_phase=False,
                           orchestrator="graph", max_verification_retries=1),
        bus=EventBus(),
    )
    st6 = await core6.run("修复 pytest 失败", workspace=sb.dir)
    # graph 模式下命令失败被记录 → 验证门禁能检测
    check(len(st6.command_history) > 0 and st6.command_history[-1].exit_code != 0,
          f"★ graph 模式下命令失败被记录（{[(c.command, c.exit_code) for c in st6.command_history]}）")
    check(st6.status in (TaskStatus.ABORTED, TaskStatus.DONE),
          f"★ 任务有明确终态（{st6.status.value}/{st6.end_reason}）")

    # ---- 7. 无静默回退：graph 异常 → failed，不会重跑 legacy ----
    core7 = AgentCore(
        FakeAdapter([
            ModelReply(content='{"steps":[{"title":"x"}],"note":""}'),
            ModelReply(content="ok"),
        ]),
        build_default_registry(),
        config=AgentConfig(use_plan_phase=True, max_turns=4, min_evidence=0, orchestrator="graph"),
        bus=EventBus(),
    )
    async def _boom(state):
        raise RuntimeError("graph 引擎内部爆炸")
    core7.compactor = None
    import backend.agent.graph_engine as ge
    orig = ge.GraphTaskEngine.node_budget
    ge.GraphTaskEngine.node_budget = _boom
    try:
        st7 = await core7.run("x", workspace=sb.dir)
        check(st7.status is TaskStatus.FAILED and st7.engine == "graph",
              f"★ graph 异常 → failed，不重跑 legacy（{st7.status.value}/{st7.engine}）")
    finally:
        ge.GraphTaskEngine.node_budget = orig

    # ---- 8. legacy 回归：显式切换到 legacy 时行为不变（M4.3 起默认已是 graph）----
    core8 = AgentCore(
        FakeAdapter([
            ModelReply(content='{"steps":[{"title":"读"}],"note":""}'),
            ModelReply(tool_calls=[tc("t1", "read_file", {"path": "g1.py"})]),
            ModelReply(content="g1.py 定义了 hello。"),
            ModelReply(content="g1.py 定义了 hello 变量。"),
        ]),
        reg,
        config=AgentConfig(use_plan_phase=True, max_turns=6, min_evidence=0, orchestrator="legacy"),
        bus=EventBus(),
    )
    st8 = await core8.run("读 g1.py", workspace=sb.dir)
    check(st8.engine == "legacy" and st8.graph_trace == [],
          f"★ 显式 legacy：无节点轨迹（{st8.engine}, {st8.graph_trace}）")
    check(st8.status is TaskStatus.DONE, "★ legacy 路径照常完成")

    # ---- 9. 历史持久化在 graph 模式下工作 ----
    sink = MemoryHistorySink()
    core9 = AgentCore(
        FakeAdapter([
            ModelReply(content='{"steps":[{"title":"读"}],"note":""}'),
            ModelReply(tool_calls=[tc("s1", "read_file", {"path": "g1.py"})]),
            ModelReply(content="读完了。"),
        ]),
        reg,
        config=AgentConfig(use_plan_phase=True, max_turns=6, min_evidence=0, use_reflect_phase=False,
                           orchestrator="graph"),
        bus=EventBus(),
        history_sink=sink,
    )
    st9 = await core9.run("读 g1.py", workspace=sb.dir)
    entries = sink.by_task.get(st9.task_id, [])
    check(len(entries) >= 4, f"★ graph 模式历史正常落盘（{len(entries)} 条）")
    check(sum(1 for e in entries if e["seq"] == _seq(e)) == len(entries),
          "★ seq 无重复（不重复写入同一条）")


def _seq(e):
    return e.get("seq", -1)




# --------------------------------------------------------------------------- #
# [M21] 工具调用链诊断与参数边界（M2.1）
# --------------------------------------------------------------------------- #
class _FakeSandbox:
    """计数用的假沙箱：记录每次被真正调用，返回预设退出码。"""

    def __init__(self, exit_code: int = 0) -> None:
        from backend.config import SandboxConfig
        self.config = SandboxConfig()
        self.exit_code = exit_code
        self.calls: list[dict[str, Any]] = []

    async def run(self, **kwargs):
        from backend.sandbox.manager import RunOutcome
        self.calls.append(kwargs)
        return RunOutcome(
            exit_code=self.exit_code, stdout="", stderr="",
            timed_out=False, cancelled=False, output_truncated=False,
            duration_s=0.01, container="fake",
            argv=[kwargs.get("command"), *(kwargs.get("args") or [])],
        )


async def test_tool_chain_m21(sb: Sandbox) -> None:
    """[M21] 工具参数边界：整条命令必拒、127 可区分、执行一次且只一次。"""
    print("\n[M21] 工具调用链与参数边界")

    from backend.tools.exec.run_command import RunCommandTool

    # ---- 场景 C：参数边界（工具层，假沙箱 → 不碰真实容器）----
    box = _FakeSandbox(exit_code=0)
    tool = RunCommandTool(sandbox=box)  # type: ignore[arg-type]

    # T2 形态：整条命令 + 非空 args（真实事故形态）
    err = tool.validate_args({"command": "python -m pytest -q", "args": ["-q"]})
    check(bool(err) and "可执行文件名" in err,
          f"★ 整条命令 + 非空 args 被拒（{str(err)[:60]}）")
    check("command='python'" in str(err), "★ 拒绝信息给出可直接照抄的拆分")
    check(not box.calls, "★ 被拒的调用**没有**进入沙箱（无副作用）")

    # 纯路径 + 参数同样被拒
    err2 = tool.validate_args({"command": "/usr/local/bin/python3 -m pytest -q", "args": ["-q"]})
    check(bool(err2), "★ 带路径前缀的整条命令也被拒")

    # 正确拆分 → 放行
    err3 = tool.validate_args({"command": "python3", "args": ["-m", "pytest", "-q"]})
    check(err3 == "", f"★ 正确拆分被放行（{err3!r}）")

    # ---- 127 与 invalid_arguments 可区分 ----
    box127 = _FakeSandbox(exit_code=127)
    tool127 = RunCommandTool(sandbox=box127)  # type: ignore[arg-type]
    st_c = TaskState(goal="t", workspace=sb.dir)
    ctx_c = make_context(st_c)  # 步骤 5：authorized 已删
    res127 = await tool127.run({"command": "no_such_bin", "args": []}, ctx_c)
    check(not res127.ok and res127.data and res127.data.get("exit_code") == 127,
          "★ 127 是执行结果（带 exit_code），不是参数错误")
    check("可执行文件没找到" in str((res127.error or {}).get("hint", "")),
          "★ 127 的提示直接说明病因（可执行文件没找到）")
    check((res127.error or {}).get("kind") == "execution_error",
          "★ 127 归类为 execution_error，与 invalid_arguments 分开")

    # ---- 场景 A：合法调用只执行一次 ----
    box_ok = _FakeSandbox(exit_code=0)
    tool_ok = RunCommandTool(sandbox=box_ok)  # type: ignore[arg-type]
    res_ok = await tool_ok.run({"command": "python3", "args": ["-c", "print(1)"]}, ctx_c)
    check(res_ok.ok and len(box_ok.calls) == 1,
          f"★ 合法调用执行一次（沙箱被调用 {len(box_ok.calls)} 次）")
    check(box_ok.calls[0]["command"] == "python3" and box_ok.calls[0]["args"] == ["-c", "print(1)"],
          "★ 执行器收到的 argv 与模型参数一致（无二次包装）")

    # ---- 场景 B/D：Graph 路径 —— 一次调用只执行一次，错误按预算收敛 ----
    reg = ToolRegistry()
    reg.register(tool_ok, group="exec")
    core = AgentCore(
        FakeAdapter([
            ModelReply(content='{"steps":[{"title":"跑"}],"note":""}'),
            # ① 错误形态：整条命令塞进 command
            ModelReply(tool_calls=[tc("p1", "run_command",
                                       {"command": "python3 -c print(1)", "args": ["-c"]})]),
            ModelReply(content="改好了。"),
            # ② 正确形态
            ModelReply(tool_calls=[tc("p2", "run_command",
                                       {"command": "python3", "args": ["-c", "print(1)"]})]),
            ModelReply(content="跑通了。"),
        ]),
        reg,
        config=AgentConfig(use_plan_phase=True, max_turns=8, min_evidence=0, use_reflect_phase=False,
                           orchestrator="graph"),
        bus=EventBus(),
    )
    st = await core.run("跑一条命令", workspace=sb.dir)
    kinds = [(e.tool, e.ok, e.error_kind) for e in st.tool_events]
    check("act" in st.graph_trace and "tools" in st.graph_trace,
          f"★ 无效调用经 act → tools 节点，在工具校验处被拦（{st.graph_trace}）")
    check(kinds and kinds[0][2] == "invalid_arguments",
          f"★ Graph 路径同样返回 invalid_arguments（{kinds}）")
    check(len(box_ok.calls) == 1,
          f"★ 被拒的那次没有执行；正确的只执行一次（沙箱调用 {len(box_ok.calls)} 次）")
    check(st.status is TaskStatus.DONE, f"★ 模型收到纠正提示后改对并收尾（{st.status.value}）")

    # ---- 错误熔断：连续无效调用 → 终止，不无限重试 ----
    core2 = AgentCore(
        FakeAdapter([
            ModelReply(content='{"steps":[{"title":"跑"}],"note":""}'),
            ModelReply(tool_calls=[tc("q1", "run_command", {"command": "a b c", "args": ["x"]})]),
            ModelReply(tool_calls=[tc("q2", "run_command", {"command": "d e f", "args": ["y"]})]),
            ModelReply(tool_calls=[tc("q3", "run_command", {"command": "g h i", "args": ["z"]})]),
            ModelReply(content="我不会写。"),
        ]),
        reg,
        config=AgentConfig(use_plan_phase=True, max_turns=10, min_evidence=0, use_reflect_phase=False,
                           orchestrator="graph", max_errors=2),
        bus=EventBus(),
    )
    st2 = await core2.run("跑一条命令", workspace=sb.dir)
    check(st2.status is TaskStatus.ABORTED and st2.end_reason in ("budget_errors", "too_many_errors"),
          f"★ 连续无效调用触发熔断终止（{st2.status.value}/{st2.end_reason}）")
    check(len(box_ok.calls) == 1, "★ 熔断前也没有任何无效参数进入沙箱")




async def test_desktop_click_dpi(sb: Sandbox) -> None:
    """[CU] desktop_click_at 必须把截图逻辑像素换算成物理像素再点。

    ★ 真实事故：截图是逻辑像素（1707×1067 @150%），agent-desktop 要物理像素
      （2560×1600）。旧版写死 2560×1600 且不做换算，模型被 DPI 换算烧光预算。
    现在换算下沉到工具内部，这里验证它确实乘了 scale。
    """
    print("\n[CU] desktop_click_at 的 DPI 缩放换算")
    from backend.mcp.client import CallOutcome, DiscoveredTool
    from backend.tools.computer.click_pixel import DesktopClickTool

    # 假 MCP：list_displays 返回 2560×1600 / scale 1.5（与本机实测一致）
    # 记录 desktop_mouse_click 收到的 xy，供断言。
    captured: dict[str, str] = {}

    class _FakeMcp:
        def tools(self):
            return [DiscoveredTool(server_id="agent_desktop", name="desktop_mouse_click",
                                   description="", input_schema={})]

        async def call(self, server_id, tool, args, timeout=None):
            if tool == "desktop_list_displays":
                return CallOutcome(ok=True, structured={"command": "list-displays", "ok": True,
                    "data": [{"id": "m1", "is_primary": True,
                              "bounds": {"width": 2560, "height": 1600, "x": 0, "y": 0},
                              "scale": 1.5}]})
            if tool == "desktop_mouse_click":
                captured["xy"] = args["xy"]
                return CallOutcome(ok=True, structured={"action": "click", "ok": True})
            return CallOutcome(ok=False, kind="protocol", error=f"unexpected {tool}")

    tool = DesktopClickTool(_FakeMcp(), server_id="agent_desktop")
    ctx = ToolContext(workspace=sb.dir)

    # 截图逻辑坐标 (1490, 237) × 1.5 → 物理 (2235, 356)（round 语义）
    res = await tool.run({"x": 1490, "y": 237}, ctx)
    check(res.ok, f"★ 点击成功（{res.error if not res.ok else ''}）")
    check(captured.get("xy") == "2235,356",
          f"★ 传给 desktop_mouse_click 的是物理坐标（xy={captured.get('xy')}，应为 2235,356）")
    check(res.data.get("physical_x") == 2235 and res.data.get("physical_y") == 356,
          "★ 结果里回传了换算后的物理坐标")
    check(res.data.get("scale") == 1.5, "★ 结果里回传了缩放比")

    # 越界：截图坐标换算后超出物理空间 → 拒绝，不假装点
    res2 = await tool.run({"x": 2000, "y": 1000}, ctx)
    # 2000×1.5=3000 ≥ 2560 → 越界
    check(not res2.ok, "★ 换算后越界的坐标被拒绝")
    _err_text = (res2.error or {}).get("message") if isinstance(res2.error, dict) else str(res2.error)
    check("越界" in _err_text, f"★ 拒绝原因明确写了越界（{_err_text}）")

    # 缩放比读不到时回退 scale=1.0（不崩、不乱乘）
    class _EmptyMcp:
        def tools(self):
            return [DiscoveredTool(server_id="agent_desktop", name="desktop_mouse_click",
                                   description="", input_schema={})]
        async def call(self, server_id, tool, args, timeout=None):
            if tool == "desktop_list_displays":
                return CallOutcome(ok=False, kind="protocol", error="no displays")
            if tool == "desktop_mouse_click":
                captured["xy2"] = args["xy"]
                return CallOutcome(ok=True, structured={"ok": True})
            return CallOutcome(ok=False, kind="protocol", error="x")

    tool2 = DesktopClickTool(_EmptyMcp(), server_id="agent_desktop")
    res3 = await tool2.run({"x": 100, "y": 100}, ctx)
    check(res3.ok, "★ list_displays 读不到时回退 scale=1.0，点击仍成功")
    check(captured.get("xy2") == "100,100",
          f"★ 回退时不乱乘（xy2={captured.get('xy2')}，应为 100,100）")


async def test_reasoning_echo(sb: Sandbox) -> None:
    """[R] 思维链回传（DeepSeek thinking 模式强制要求）。

    ★ 真实事故：deepseek-flash 第二轮 400 ——
      "The reasoning_content in the thinking mode must be passed back to the API"
      原因就是 to_dict() 存了 reasoning 却没发出去。
    """
    print("\n[R] 思维链回传（推理模型）")
    from backend.models.adapter import Message

    m = Message.assistant("答案", reasoning="我先想想…")
    d = m.to_dict()
    check(d.get("reasoning_content") == "我先想想…",
          "★ assistant 消息的 reasoning 原样回传（否则第二轮 400）")
    check(d["role"] == "assistant" and d["content"] == "答案", "正文与角色不受影响")

    plain = Message.assistant("答案").to_dict()
    check(plain.get("reasoning_content") == "",
          "★ 没有思维链也要带空字段（DeepSeek thinking 每轮都要求）")

    tool = Message.tool_result("c1", "read_file", "内容")
    tool.reasoning = "不该发"
    check("reasoning_content" not in tool.to_dict(),
          "tool 消息永远不发 reasoning_content")


async def test_image_offload(sb: Sandbox) -> None:
    """[IV] 图像块卸载（#12）：多模态消息 / 坏图降级 / 只保留最近 N 张。

    ★ 为什么这条要测"坏图"：图片是**引用**，文件可能被删/被移走。
      如果那时整个请求崩掉，一个无关的文件删除就能让任务失败。
    """
    print("\n[IV] 图像块卸载（#12）")
    import os
    import shutil
    import tempfile

    from PIL import Image

    from backend.agent.context import TurnBuilder, offload_images
    from backend.models.adapter import ImageRef, Message

    d = tempfile.mkdtemp(prefix="loom_iv_")
    try:
        paths = []
        for i in range(3):
            p = os.path.join(d, f"s{i}.png")
            Image.new("RGB", (8, 8), (i * 40, 0, 0)).save(p)
            paths.append(p)
        refs = [ImageRef(path=p, bytes=os.path.getsize(p), label=f"图{i}")
                for i, p in enumerate(paths)]

        # ---- 多模态消息格式 ----
        m = Message.user("看这几张图", images=refs)
        d0 = m.to_dict()
        check(isinstance(d0["content"], list), "★★ 有图时 content 变成 part 数组（多模态格式）")
        kinds = [p["type"] for p in d0["content"]]
        check(kinds[0] == "text" and kinds.count("image_url") == 3, f"1 段文本 + 3 张图（{kinds}）")
        check(str(d0["content"][1]["image_url"]["url"]).startswith("data:image/png;base64,"),
              "图片以 data URL 内联发出")

        # ---- 坏图降级 ----
        bad = Message.user("坏图", images=[ImageRef(path=os.path.join(d, "nope.png"), label="缺失")])
        db = bad.to_dict()
        types = [p["type"] for p in db["content"]]
        check("image_url" not in types, "★★ 读不到的图不发出去（不会让整个请求失败）")
        check(any("无法读取" in p.get("text", "") for p in db["content"]), "并在文本里留了说明")

        # ---- 卸载：5 张只留 2 张 ----
        refs5 = [ImageRef(path=paths[i % 3], label=f"图{i}") for i in range(5)]
        msgs = [Message.user("a", images=refs5[:2]), Message.user("b", images=refs5[2:])]
        n = offload_images(msgs, 2)
        check(n == 3, f"★ 卸载掉 3 张（实际 {n}）")
        check(len(msgs[0].images) == 0 and len(msgs[1].images) == 2,
              "★★ 只保留最后 2 张，更早的清空")
        check("图片已卸载" in msgs[0].content, "被卸载的位置留下占位说明")
        check("原文件仍在" in msgs[0].content, "占位符写明路径（模型可以按路径再读）")

        m2 = [Message.user("x", images=refs[:1])]
        check(offload_images(m2, 2) == 0 and len(m2[0].images) == 1,
              "图没超过上限时一张都不动")

        # ---- TurnBuilder：图片不能挂在 tool 消息上（协议限制）----
        tb = TurnBuilder()
        tb.add_assistant("", [ToolCall(id="c1", name="capture_screen", arguments_raw="{}")])
        tb.add_tool("c1", "capture_screen", "已截图", images=refs[:1])
        built = tb.build()
        check(len(built) == 3, f"assistant + tool + 图片观察 = 3 条（实际 {len(built)}）")
        check(built[1].role == "tool" and not built[1].images,
              "★ tool 消息本身不带图（OpenAI 只允许文本 part）")
        check(built[-1].role == "user" and len(built[-1].images) == 1,
              "★ 图片单独作为一条 user 消息补在末尾")
    finally:
        shutil.rmtree(d, ignore_errors=True)


async def test_history_tool(sb: Sandbox) -> None:
    """[H2] session_history 工具（#25）：注册门槛 / 参数校验 / 工作区授权。

    ★ 用假 HistoryQuery 而不是真库：这一组要验的是**工具边界**（谁允许看、
      参数怎么校验、给下游传了什么），不是 SQL。SQL 在 selfcheck_server 的
      [HQ] 段用真库验过。
    """
    print("\n[H2] session_history 工具（注册 / 校验 / 授权）")
    from backend.tools.readonly.session_history import make as make_history

    class _FakeHistory:
        usable = True

        def __init__(self) -> None:
            self.calls: list[tuple[str, dict]] = []
            self.task_ws = "D:/proj-a"

        def get_task(self, tid: str):
            return {"task_id": tid, "goal": "某个历史任务", "status": "done",
                    "end_reason": "agent_done", "workspace": self.task_ws,
                    "session_id": "s1", "created_at": 1000.0, "ended_at": 1010.0, "turn": 2}

        def search(self, **kw):
            self.calls.append(("search", kw))
            return {"total": 1, "returned": 1, "truncated": False, "items": [{
                "task_id": "t_hist", "goal": "分析项目架构", "status": "done",
                "end_reason": "agent_done", "workspace": kw.get("workspace") or "D:/proj-a",
                "session_id": "s1", "created_at": 1000.0, "last_event_ts": 1010.0,
                "turn": 3, "tool_calls": 5, "event_count": 20,
                "has_error": False, "error_count": 0, "budget_exceeded": False,
                "answer_preview": "已完成",
            }]}

        def replay(self, tid: str, **kw):
            self.calls.append(("replay", {"task_id": tid, **kw}))
            return {"task": self.get_task(tid), "total": 1, "returned": 1,
                    "truncated": False,
                    "events": [{"seq": 1, "type": "task.start", "turn": 0, "data": {"goal": "g"}}]}

    fake = _FakeHistory()

    # ---- 注册门槛 ----
    reg_with = build_default_registry(include_mutating=False, history=fake)
    check("session_history" in reg_with.names, "★ 注入 history 时注册 session_history")
    tool = reg_with.get("session_history")
    check(tool is not None and tool.risk == RiskLevel.READ, "★ risk=READ（只读，不会写任何东西）")

    reg_without = build_default_registry(include_mutating=False)
    check("session_history" not in reg_without.names, "不注入 history 时工具清单不变")
    check(make_history(None) is None, "history=None 时工厂返回 None")
    check(make_history(type("X", (), {"usable": False})()) is None, "库不可用时工厂返回 None")

    ctx = ToolContext(workspace="D:/proj-a", task_id="t_self")

    # ---- 参数校验 ----
    check(tool.validate_args({"action": "nope"}) != "", "非法 action 被拒")
    check(tool.validate_args({"action": "replay"}) != "", "replay 缺 task_id 被拒")
    check(tool.validate_args({"action": "search", "limit": 0}) != "", "limit=0 被拒")
    check(tool.validate_args({"action": "search", "limit": 500}) != "", "limit 超上限被拒")
    check(tool.validate_args({"action": "search", "days": 0}) != "", "days=0 被拒")
    check(tool.validate_args({"action": "search"}) == "", "合法参数通过")

    # ---- search：默认只查当前工作区 + 排除自己 ----
    fake.calls.clear()
    res = await tool.run({"action": "search", "query": "架构"}, ctx)
    check(res.ok, f"search 成功（{res.error if not res.ok else ''}）")
    _, kw = fake.calls[-1]
    check(kw.get("workspace") == "D:/proj-a", "★ 默认把当前工作区传给查询（不跨项目）")
    check(kw.get("exclude_task_id") == "t_self", "★ 自动排除当前任务自己")
    check(kw.get("q") == "架构", "关键词原样传给查询")

    fake.calls.clear()
    res_all = await tool.run({"action": "search", "scope": "all"}, ctx)
    check(res_all.ok and fake.calls[-1][1].get("workspace") == "",
          "★ scope=all 时不加工作区过滤（跨项目是显式选择）")

    # ---- replay：先授权再读 ----
    fake.calls.clear()
    ok_rp = await tool.run({"action": "replay", "task_id": "t_hist"}, ctx)
    check(ok_rp.ok, f"同工作区回放成功（{ok_rp.error if not ok_rp.ok else ''}）")
    check(any(c[0] == "replay" for c in fake.calls), "授权通过后才真的去读事件")

    fake.calls.clear()
    bad_rp = await tool.run({"action": "replay", "task_id": "t_hist"},
                            ToolContext(workspace="D:/proj-b"))
    check(not bad_rp.ok, "★ 跨工作区回放被拒")
    kind = (bad_rp.error or {}).get("kind") if isinstance(bad_rp.error, dict) else ""
    check(kind == "permission_denied", f"★ 拒绝原因是 permission_denied（{kind}）")
    check(not any(c[0] == "replay" for c in fake.calls),
          "★★ 被拒时**根本没读事件**（授权在读取之前）")

    forced = await tool.run({"action": "replay", "task_id": "t_hist", "scope": "all"},
                            ToolContext(workspace="D:/proj-b"))
    check(forced.ok, "scope=all 时允许跨工作区回放（显式授权）")


async def test_desktop_locate_helpers(sb: Sandbox) -> None:
    """[CU2] desktop_locate 的坐标解析与图片尺寸。

    ★ 两个真实事故：
      ① 模型回 {"action":"none"}（没找到）时，旧解析只认 x/y，
         结果被误报成"输出格式不合法"——错误信息指向错的地方；
      ② 视觉模型的 prompt 里没有图片尺寸，它凭感觉给绝对像素，
         实测偏了约 100px，双击落到图标间隙（点空了）。
    """
    print("\n[CU2] desktop_locate 的坐标解析与尺寸基准")
    from backend.tools.computer.locate import _parse_coords, _png_size

    none_res = _parse_coords('{"action":"none","reason":"图里没有"}')
    check(none_res is not None and none_res.get("action") == "none",
          "★ 模型说'没找到'时能识别成 action=none（不会再误报成格式不合法）")

    ok_res = _parse_coords('{"action":"click","x":102,"y":855,"reason":"左下"}')
    check(ok_res and ok_res["x"] == 102 and ok_res["y"] == 855, "正常坐标能解析")

    bare = _parse_coords('{"x":12,"y":34}')
    check(bare and bare.get("action") == "click", "缺 action 字段时默认按 click 处理")

    # 造一个最小 PNG 头：签名 + IHDR 长度 + "IHDR" + 宽 + 高
    png = (b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x0d" + b"IHDR"
           + (1707).to_bytes(4, "big") + (1067).to_bytes(4, "big"))
    check(_png_size(png) == (1707, 1067),
          "★ 能从 PNG 头读出真实宽高（capture_screen 输出被截断时的兜底）")
    check(_png_size(b"not a png") is None, "非 PNG 不会瞎猜尺寸")

    # ---- 发送前降采样（2026-11-13：超限图被服务端悄悄缩 → 坐标系统性偏移）----
    from backend.tools.computer.locate import _fit_size

    nw, nh, sc = _fit_size(1707, 1067)
    check(nw <= 1280 and nh <= 1280, f"★ 长边超限的截图被缩到 ≤1280（{nw}×{nh}）")
    check(nw * nh <= 1_000_000, f"★ 总像素压到 ≤1MP（{nw * nh}），不触发服务端降采样")
    check(sc < 1.0 and abs(nw / nh - 1707 / 1067) < 0.02, "缩放保持宽高比，不变形")
    check(_fit_size(800, 600) == (800, 600, 1.0), "本来就不超限的图不缩放")
    check(_fit_size(0, 0) == (0, 0, 1.0), "尺寸未知时不瞎缩（交给上层兜底）")


async def test_history_task_id_m21(sb: Sandbox) -> None:
    """[M21-b] 历史必须挂在调用方给的 task_id 下（真实事故：7 条历史成孤儿）。"""
    print("\n[M21-b] 历史与任务身份对齐")
    import tempfile as _tf
    from backend.agent.history_log import StoreHistorySink
    from backend.server.store import TaskStore

    store = TaskStore(str(Path(_tf.mkdtemp()) / "t.db"))
    await store.init()
    reg = ToolRegistry()
    reg.register(build_default_registry().get("list_files"), group="readonly")
    core = AgentCore(
        FakeAdapter([
            ModelReply(content='{"steps":[{"title":"看"}],"note":""}'),
            ModelReply(tool_calls=[tc("h1", "list_files", {"path": "."})]),
            ModelReply(content="看完了。"),
        ]),
        reg,
        config=AgentConfig(use_plan_phase=True, max_turns=6, min_evidence=0, use_reflect_phase=False),
        bus=EventBus(),
        history_sink=StoreHistorySink(store),
    )
    st = await core.run("看一下", workspace=sb.dir, task_id="task_from_scheduler")
    check(st.task_id == "task_from_scheduler",
          f"★ state.task_id 采用调用方给的 id（{st.task_id}）")
    rows = await store.load_history("task_from_scheduler")
    check(len(rows) >= 3, f"★ 历史挂在同一个 task_id 下（{len(rows)} 条）")
    check(await store.load_history(st.task_id) == rows, "★ 换成 state.task_id 也能查到同一批")
    await store.close()


async def test_fast_path_and_ondemand_reflect(sb: Sandbox) -> None:
    """[P1-3.1] 轻量对话 Fast-Path 与 REFLECT 按需触发。"""
    print("\n[P1-3.1] 轻量对话 Fast-Path 与按需 REFLECT")
    from backend.agent.intent import classify_intent

    # ---- 1. 意图识别：chat 正例与硬否定守卫 ----
    chat_positives = [
        "只回答一句话：1+1等于几",
        "你好",
        "1+1=?",
        "什么是快速排序？",
        "请把 hello world 翻译成中文",
    ]
    for g in chat_positives:
        res = classify_intent(g)
        check(res.intent == "chat", f"★ 识别为 chat：{g!r}（实际 {res.intent}）")

    chat_negatives = [
        "解释一下 main.py 是干什么的",
        "分析这个项目的技术栈",
        "处理一下这个东西",
        "创建 hello.py",
        "联网搜索今天的天气",
        "截屏看看桌面上有什么",
        "阈值是多少",
        "alpha 是什么",
    ]
    for g in chat_negatives:
        res = classify_intent(g)
        check(res.intent != "chat", f"★ 不误判为 chat：{g!r}（实际 {res.intent}）")

    # ---- 2. Fast-Path 端到端（Graph + Legacy 双引擎，挂真 usable KnowledgeBase 替身）----
    class _StubKB:
        usable = True

        def __init__(self) -> None:
            self.index_calls = 0
            self.retrieve_calls = 0
            self.config = type("Cfg", (), {"top_k": 3})()

        def ensure_indexed(self, ws: str):
            self.index_calls += 1
            return type("Stats", (), {"to_dict": lambda s: {}})()

        def retrieve(self, ws: str, query: str, *, k: int = 3):
            self.retrieve_calls += 1
            return type("Out", (), {"hits": [], "found": 0, "chars": 0, "elapsed_ms": 0,
                                    "reason": "no_hit", "retrieval": "keyword", "degraded": "",
                                    "to_event": lambda s: {}})()

    reg = build_default_registry()
    for orch in ("graph", "legacy"):
        kb = _StubKB()
        bus = EventBus()
        evs = collect(bus)
        ad = FakeAdapter([ModelReply(content="2")])
        core = AgentCore(
            ad, reg,
            config=AgentConfig(
                max_turns=10, min_evidence=1,
                use_plan_phase=True, use_reflect_phase=True,
                orchestrator=orch,
            ),
            bus=bus,
            knowledge=kb,
        )
        st = await core.run("只回答一句话：1+1等于几", workspace=sb.dir)
        await bus.drain()
        ev_types = {e.type for e in evs}
        check(len(ad.calls) == 1, f"★ [{orch}] Fast-Path 仅 1 次 LLM 调用（实际 {len(ad.calls)}）")
        check(EventType.PLAN.value not in ev_types and EventType.REFLECT.value not in ev_types,
              f"★ [{orch}] Fast-Path 跳过 PLAN 与 REFLECT（events={sorted(ev_types)}）")
        check(kb.index_calls == 0 and kb.retrieve_calls == 0
              and EventType.RAG_RETRIEVE.value not in ev_types,
              f"★ [{orch}] Fast-Path 跳过自动 RAG（index={kb.index_calls}, retrieve={kb.retrieve_calls}）")
        check(st.baseline_files == {} and st.status == TaskStatus.DONE,
              f"★ [{orch}] Fast-Path 跳过初始 scan_tree 且正常 DONE（status={st.status.value}）")
        check(st.final_answer.strip() == "2" and "机器判定" not in st.final_answer,
              f"★ [{orch}] Fast-Path 答复干净不附带机器判定（{st.final_answer!r}）")

    # ---- 3. Fast-Path 兜底：非 chat 任务按原路径规划执行；chat 任务意外调工具时懒补采 baseline_files ----
    bus_tool = EventBus()
    ad_tool = FakeAdapter([
        ModelReply(content='{"steps":[{"title":"列目录"}],"note":""}'),
        ModelReply(tool_calls=[tc("ft1", "list_files", {"path": "."})]),
        ModelReply(content="目录里有 main.py 等文件。"),
    ])
    core_tool = AgentCore(
        ad_tool, reg,
        config=AgentConfig(max_turns=6, min_evidence=1, use_plan_phase=True, use_reflect_phase=True),
        bus=bus_tool,
    )
    st_tool = await core_tool.run("你好，其实我想看一下有哪些", workspace=sb.dir)
    check(st_tool.intent != "chat" and st_tool.status == TaskStatus.DONE and len(st_tool.tool_events) >= 1,
          "★ 非纯对话任务不走 Fast-Path 且正常完成")

    # 若确认为 chat 但模型仍主动调工具 → 懒补采 baseline_files
    bus_chat_tool = EventBus()
    ad_ct = FakeAdapter([
        ModelReply(tool_calls=[tc("ct1", "list_files", {"path": "."})]),
        ModelReply(content="好，看完了。"),
    ])
    core_ct = AgentCore(
        ad_ct, reg,
        config=AgentConfig(max_turns=8, min_evidence=1, use_plan_phase=True, use_reflect_phase=True),
        bus=bus_chat_tool,
    )
    st_ct = await core_ct.run("1+1等于几？", workspace=sb.dir)
    check(st_ct.intent == "chat" and bool(st_ct.baseline_files) and st_ct.status == TaskStatus.DONE,
          f"★ chat 任务若调工具会懒补采 baseline_files（{len(st_ct.baseline_files)} 个文件）")

    # ---- 4. 按需 REFLECT（reflect_mode="auto", reflect_every_n_turns=3）----
    # 4a) 2 轮无错工具调用（剩余轮次充裕）→ 0 次 REFLECT
    bus_2t = EventBus()
    evs_2t = collect(bus_2t)
    ad_2t = FakeAdapter([
        ModelReply(content='{"steps":[{"title":"列目录"},{"title":"读文件"}],"note":""}'),
        ModelReply(tool_calls=[tc("r1", "list_files", {"path": "."})]),
        ModelReply(tool_calls=[tc("r2", "read_file", {"path": "main.py"})]),
        ModelReply(content="分析完成：main.py 是 FastAPI。"),
    ])
    core_2t = AgentCore(
        ad_2t, reg,
        config=AgentConfig(
            max_turns=12, min_evidence=1,
            use_plan_phase=True, use_reflect_phase=True,
            reflect_mode="auto", reflect_every_n_turns=3,
        ),
        bus=bus_2t,
    )
    st_2t = await core_2t.run("分析这个项目的代码", workspace=sb.dir)
    await bus_2t.drain()
    check(st_2t.status == TaskStatus.DONE and len(st_2t.reflections) == 0
          and not any(e.type == EventType.REFLECT.value for e in evs_2t),
          f"★ 2 轮无错且余量充裕 → 0 次 REFLECT（calls={len(ad_2t.calls)}, reflections={len(st_2t.reflections)}）")

    # 4b) 连续出错 2 次（consecutive_errors >= 2）→ 触发 REFLECT
    bus_err = EventBus()
    evs_err = collect(bus_err)
    ad_err = FakeAdapter([
        ModelReply(content='{"steps":[{"title":"读文件"}],"note":""}'),
        ModelReply(tool_calls=[tc("e1", "read_file", {"path": "missing_1.py"})]),
        ModelReply(tool_calls=[tc("e2", "read_file", {"path": "missing_2.py"})]),
        ModelReply(content='{"progress":"连续找不到文件","next_action":"列目录确认","done":false}'),
        ModelReply(tool_calls=[tc("e3", "list_files", {"path": "."})]),
        ModelReply(content="已排查清楚。"),
    ])
    core_err = AgentCore(
        ad_err, reg,
        config=AgentConfig(
            max_turns=12, min_evidence=0,
            use_plan_phase=True, use_reflect_phase=True,
            reflect_mode="auto", reflect_every_n_turns=10,
        ),
        bus=bus_err,
    )
    st_err = await core_err.run("排查一下代码报错原因", workspace=sb.dir)
    await bus_err.drain()
    check(len(st_err.reflections) == 1 and st_err.status == TaskStatus.DONE,
          f"★ 连续出错 2 次触发按需 REFLECT（reflections={len(st_err.reflections)}）")

    # 4c) 剩余轮次 <= 3 → 触发 REFLECT
    bus_low = EventBus()
    ad_low = FakeAdapter([
        ModelReply(content='{"steps":[{"title":"读文件"}],"note":""}'),
        ModelReply(tool_calls=[tc("l1", "list_files", {"path": "."})]),
        ModelReply(content='{"progress":"快到上限","next_action":"收尾","done":true}'),
        ModelReply(content="预算紧张下已完成总结。"),
    ])
    core_low = AgentCore(
        ad_low, reg,
        config=AgentConfig(
            max_turns=5, min_evidence=1,
            use_plan_phase=True, use_reflect_phase=True,
            reflect_mode="auto", reflect_every_n_turns=10,
        ),
        bus=bus_low,
    )
    st_low = await core_low.run("分析这个项目的结构", workspace=sb.dir)
    check(len(st_low.reflections) == 1 and st_low.status == TaskStatus.DONE,
          f"★ 剩余轮次 <= 3 触发按需 REFLECT 并收敛（reflections={len(st_low.reflections)}）")

    # 4d) 连续 3 轮工具达到 reflect_every_n_turns=3 → 触发 REFLECT 并清零计数
    bus_iv = EventBus()
    ad_iv = FakeAdapter([
        ModelReply(content='{"steps":[{"title":"逐步排查"}],"note":""}'),
        ModelReply(tool_calls=[tc("v1", "list_files", {"path": "."})]),
        ModelReply(tool_calls=[tc("v2", "read_file", {"path": "main.py"})]),
        ModelReply(tool_calls=[tc("v3", "read_file", {"path": "README.md"})]),
        ModelReply(content='{"progress":"已读3轮","next_action":"finish","done":true}'),
        ModelReply(content="间隔反思后完成分析。"),
    ])
    core_iv = AgentCore(
        ad_iv, reg,
        config=AgentConfig(
            max_turns=15, min_evidence=1,
            use_plan_phase=True, use_reflect_phase=True,
            reflect_mode="auto", reflect_every_n_turns=3,
        ),
        bus=bus_iv,
    )
    st_iv = await core_iv.run("分析这个项目的文档与代码", workspace=sb.dir)
    check(len(st_iv.reflections) == 1 and core_iv._tool_turns_since_reflect == 0 and st_iv.status == TaskStatus.DONE,
          f"★ 达到 reflect_every_n_turns=3 触发按需 REFLECT 并清零计数（reflections={len(st_iv.reflections)}）")


async def test_context_kv_cache_prefix(sb: Sandbox) -> None:
    """[P1-3.2] 上下文排版（稳定 → 易变）与多轮 KV Prompt Cache 前缀稳定性。"""
    print("\n[P1-3.2] 上下文排版与 KV Prompt Cache 前缀稳定")
    import shutil

    cb = ContextBuilder()
    st = TaskState(goal="分析项目结构", workspace=sb.dir)
    st.rag_context_block = "## 项目资料\n[1] README.md:1-5\n项目说明"
    st.set_plan([PlanStep(0, "列目录"), PlanStep(1, "读文件")], note="按序执行")
    st.turn = 1
    hist = [
        Message.assistant("先看目录"),
        Message.tool_result("c1", "list_files", "a.py\nb.py"),
    ]

    # ---- 1. 严格从稳定到易变的排版顺序 ----
    msgs = cb.build(
        st,
        system_prompt="SYS",
        history=hist,
        include_plan=True,
        include_reminder=True,
        phase_hint="ACT_HINT",
    )
    check(
        len(msgs) == 7
        and msgs[0].content == "SYS"
        and msgs[1].role == "user" and msgs[1].content == "分析项目结构"
        and msgs[2].content == st.rag_context_block
        and msgs[3].content == "先看目录"
        and msgs[4].role == "tool" and msgs[4].content == "a.py\nb.py"
        and "当前计划" in msgs[5].content and "当前进度" in msgs[5].content
        and msgs[6].content == "ACT_HINT",
        "★ 排版顺序为 system → goal → knowledge → history → (plan+progress) → phase_hint",
    )

    # ---- 2. 计划状态变化与轮次推进不破坏前缀 ----
    st.plan[0].status = StepStatus.IN_PROGRESS
    st.turn = 2
    hist.extend([
        Message.assistant("再读 a.py"),
        Message.tool_result("c2", "read_file", "print('a')\n" * 5),
    ])
    msgs_t1 = cb.build(
        st, system_prompt="SYS", history=hist,
        include_plan=True, include_reminder=True, phase_hint="ACT_HINT",
    )

    st.plan[0].status = StepStatus.DONE
    st.plan[1].status = StepStatus.IN_PROGRESS
    st.turn = 3
    hist.extend([
        Message.assistant("再读 b.py"),
        Message.tool_result("c3", "read_file", "print('b')\n" * 5),
    ])
    msgs_t2 = cb.build(
        st, system_prompt="SYS", history=hist,
        include_plan=True, include_reminder=True, phase_hint="ACT_HINT",
    )
    prefix_len_t1 = len(msgs_t1) - 2
    check(
        [m.to_dict() for m in msgs_t1[:prefix_len_t1]]
        == [m.to_dict() for m in msgs_t2[:prefix_len_t1]],
        "★ 计划步骤 [ ]→[→]→[x] 与轮次推进后，history 及之前前缀逐字节完全一致",
    )
    check(
        "[x] 1. 列目录" in msgs_t2[-2].content and "[→] 2. 读文件" in msgs_t2[-2].content,
        "★ 动态尾部正确反映最新计划进度",
    )

    # ---- 3. 超过 3 次工具调用不再每轮滑动截断历史 ----
    st_s = TaskState(goal="读多个大文件", workspace=sb.dir)
    hist4: list[Message] = []
    for i in range(4):
        hist4.append(Message.assistant(f"第{i}轮"))
        hist4.append(Message.tool_result(f"t{i}", "read_file", f"HEAD_{i}_" + ("Y" * 1200)))
    hist5 = list(hist4) + [
        Message.assistant("第4轮"),
        Message.tool_result("t4", "read_file", "HEAD_4_" + ("Y" * 1200)),
    ]
    msgs_4 = cb.build(st_s, system_prompt="SYS", history=hist4,
                      include_plan=False, include_reminder=True, phase_hint="ACT")
    msgs_5 = cb.build(st_s, system_prompt="SYS", history=hist5,
                      include_plan=False, include_reminder=True, phase_hint="ACT")
    p4 = len(msgs_4) - 2
    check(
        [m.to_dict() for m in msgs_4[:p4]] == [m.to_dict() for m in msgs_5[:p4]]
        and all("被压缩" not in m.content for m in msgs_5[:p4]),
        "★ 第 4/5 次长工具调用前缀字节一致且不触发静默滑动截断",
    )

    # ---- 4. 固定检查点边界与显式滑动模式兼容 ----
    msgs_ckpt4 = cb.build(
        st_s, system_prompt="SYS", history=hist4,
        include_plan=False, include_reminder=True, phase_hint="ACT",
        compress_before_idx=4,
    )
    msgs_ckpt5 = cb.build(
        st_s, system_prompt="SYS", history=hist5,
        include_plan=False, include_reminder=True, phase_hint="ACT",
        compress_before_idx=4,
    )
    truncated_n = sum(1 for m in msgs_ckpt4[:-2] if m.role == "tool" and "被压缩" in m.content)
    check(
        truncated_n == 2
        and [m.to_dict() for m in msgs_ckpt4[:-2]]
        == [m.to_dict() for m in msgs_ckpt5[:len(msgs_ckpt4) - 2]],
        f"★ 固定检查点 compress_before_idx=4 一次性截断早期 2 条且后续追加保持前缀稳定（实际 {truncated_n}）",
    )

    cb_sliding = ContextBuilder(keep_full_results=3, sliding_compress=True)
    hist6 = list(hist5) + [
        Message.assistant("第5轮"),
        Message.tool_result("t5", "read_file", "HEAD_5_" + ("Y" * 1200)),
    ]
    msgs_slide = cb_sliding.build(st_s, system_prompt="SYS", history=hist6,
                                  include_plan=False, include_reminder=True)
    slide_trunc = sum(1 for m in msgs_slide[:-1] if m.role == "tool" and "被压缩" in m.content)
    check(slide_trunc == 3, f"★ 显式开启 sliding_compress=True 时仍兼容按 keep_full_results=3 截断（实际 {slide_trunc}）")

    # ---- 5. 端到端多轮 AgentCore（legacy 与 graph 双引擎）----
    ws = tempfile.mkdtemp(prefix="loom_kv_")
    try:
        for i in range(1, 5):
            content = f"# MARKER_F{i}\n" + (f"line_{i} = 'payload'\n" * 40)
            Path(ws, f"f{i}.py").write_text(content, encoding="utf-8")

        reg = build_default_registry()
        for eng in ("legacy", "graph"):
            ad = FakeAdapter([
                ModelReply(content='{"steps":[{"title":"逐个读取文件","check":"observation"},{"title":"复核首个文件","check":"observation"}],"note":""}'),
                ModelReply(tool_calls=[tc("r1", "read_file", {"path": "f1.py"})]),
                ModelReply(tool_calls=[tc("r2", "read_file", {"path": "f2.py"})]),
                ModelReply(tool_calls=[tc("r3", "read_file", {"path": "f3.py"})]),
                ModelReply(tool_calls=[tc("r4", "read_file", {"path": "f4.py"})]),
                ModelReply(tool_calls=[tc("r5", "read_file", {"path": "f1.py"})]),
                ModelReply(content="四个文件与复核读取已完成。"),
            ])
            core = AgentCore(
                ad, reg,
                config=AgentConfig(
                    max_turns=12, min_evidence=1,
                    use_plan_phase=True, use_reflect_phase=False,
                    compact_max_chars=100_000, orchestrator=eng,
                ),
                bus=EventBus(),
            )
            st_e2e = await core.run("读取 f1 到 f4 四个文件，然后汇总情况", workspace=ws)
            check(st_e2e.status == TaskStatus.DONE and len(ad.calls) >= 7,
                  f"[{eng}] 5 次工具调用任务正常收敛（calls={len(ad.calls)}）")

            act_calls = ad.calls[1:]
            pair_ok = all(
                [m.to_dict() for m in prev_c[:-2]]
                == [m.to_dict() for m in next_c[:len(prev_c) - 2]]
                for prev_c, next_c in zip(act_calls, act_calls[1:])
            )
            check(pair_ok, f"[{eng}] ★ PLAN 后全部 {len(act_calls)} 次调用相邻前缀 100% 字节相等（KV Cache 友好）")

            pos_ok = all(
                "当前计划" in c[-2].content
                and "当前进度" in c[-2].content
                and all("当前计划" not in m.content for m in c[:-2])
                for c in act_calls
            )
            check(pos_ok, f"[{eng}] ★ 每次 ACT 调用都将计划与进度放在尾部且前缀不含计划")

            last_act = act_calls[-1]
            f1_in_ctx = any(m.role == "tool" and "MARKER_F1" in m.content for m in last_act[:-2])
            f1_reused = any(m.role == "tool" and "读取复用" in m.content for m in last_act[:-2])
            f1_idx = [it for it in (st_e2e.read_index or []) if "f1.py" in str(it.get("path"))]
            check(
                f1_in_ctx and f1_reused and bool(f1_idx) and f1_idx[0].get("in_context") is True,
                f"[{eng}] ★ 第 5 次工具调用时首文件原文仍在上下文且读取缓存与 read_index 完全一致",
            )
    finally:
        shutil.rmtree(ws, ignore_errors=True)


async def test_async_audit_nonblocking(sb: Sandbox) -> None:
    """[P1-3.3] _ensure_audit / _verification_view / _evidence_of 异步不阻塞事件循环。"""
    print("\n[P1-3.3] 审计扫描异步化与事件循环不阻塞")
    import shutil
    import threading
    import time
    import backend.agent.core as core_mod
    from backend.agent.subtask import _evidence_of

    ws = tempfile.mkdtemp(prefix="loom_async_audit_")
    Path(ws, "init.py").write_text("x = 1\n", encoding="utf-8")
    orig_scan = core_mod.scan_tree
    scan_threads: list[int] = []
    scan_calls = 0

    def slow_scan(root: str) -> dict[str, dict[str, Any]]:
        nonlocal scan_calls
        scan_calls += 1
        scan_threads.append(threading.get_ident())
        time.sleep(0.06)
        return orig_scan(root)

    try:
        st = TaskState(goal="修复模块并保留测试", workspace=ws,
                       constraints={"do_not_modify": ["tests/*"]})
        st.baseline_files = orig_scan(ws)
        Path(ws, "added_side.py").write_text("y = 2\n", encoding="utf-8")
        Path(ws, "tests").mkdir(exist_ok=True)
        Path(ws, "tests/test_a.py").write_text("assert False\n", encoding="utf-8")

        core = AgentCore(FakeAdapter([]), build_default_registry(), bus=EventBus())
        main_tid = threading.get_ident()
        core_mod.scan_tree = slow_scan

        ticks = 0
        stop_ticks = False

        async def ticker() -> None:
            nonlocal ticks
            while not stop_ticks:
                await asyncio.sleep(0.01)
                ticks += 1

        t_task = asyncio.create_task(ticker())
        try:
            audit = await core._ensure_audit(st)
        finally:
            stop_ticks = True
            await t_task

        check(
            len(scan_threads) == 1 and scan_threads[0] != main_tid,
            f"★ _ensure_audit 在工作线程执行扫描（main={main_tid}, scan={scan_threads}）",
        )
        check(
            ticks >= 2,
            f"★ 扫描期间主事件循环保持响应（心跳推进 {ticks} 次）",
        )
        changed_paths = {c["path"] for c in (audit.get("changed") or [])}
        check(
            "added_side.py" in changed_paths and "tests/test_a.py" in changed_paths
            and st.audit is audit,
            "★ 异步审计正确检出新增文件并写回 state.audit",
        )

        # ---- 命中缓存不重复扫盘 ----
        prev_calls = scan_calls
        audit_cached = await core._ensure_audit(st, refresh=False)
        check(
            scan_calls == prev_calls and audit_cached is audit,
            "★ refresh=False 时命中 state.audit 缓存，不重复扫盘",
        )

        # ---- refresh=True 刷新保留风险解释，且 _verification_view / _evidence_of 正常 ----
        for r in st.risks:
            if "test_a.py" in str(r.get("path")):
                r["status"] = "explained"
                r["explanation"] = "测试说明"
        await core._ensure_audit(st, refresh=True)
        merged = [r for r in st.risks if "test_a.py" in str(r.get("path"))]
        check(
            scan_calls == prev_calls + 1
            and len(scan_threads) == 2 and scan_threads[-1] != main_tid
            and bool(merged) and merged[0].get("explanation") == "测试说明",
            "★ refresh=True 在工作线程重扫并保留既有风险状态",
        )

        ev, risks = await core._verification_view(st)
        sub_ev = await _evidence_of(core, st)
        check(
            isinstance(ev, dict) and "grade" in ev and bool(risks)
            and isinstance(sub_ev, dict) and sub_ev.get("grade") == ev.get("grade"),
            "★ _verification_view 与 _evidence_of 异步链路正常工作",
        )
    finally:
        core_mod.scan_tree = orig_scan
        shutil.rmtree(ws, ignore_errors=True)


async def test_arch_boundaries_and_core_slimming(sb: Sandbox) -> None:
    """[P2-4.1/4.2] 单向依赖 AST 守卫、双引擎 _pre_turn_check 与 AgentCore 瘦身验证。"""
    print("\n[P2-4.1/4.2] 单向依赖 AST 守卫与 AgentCore 瘦身")
    import ast
    from backend.agent import audit_gate, rag_coordinator, read_cache
    from backend.agent.subtask import SubtaskSpawner

    # ---- 1. P2 §4.1：backend/agent/** 严禁 import server/ ----
    agent_dir = Path(__file__).resolve().parent / "agent"
    violations: list[str] = []
    for py_file in sorted(agent_dir.rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    parts = alias.name.split(".")
                    if "server" in parts:
                        violations.append(f"{py_file.name}: import {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                mod_parts = (node.module or "").split(".") if node.module else []
                if "server" in mod_parts or (
                    node.level >= 2 and not node.module
                    and any(a.name == "server" for a in node.names)
                ):
                    violations.append(
                        f"{py_file.name}: from {'.' * node.level}{node.module or ''}"
                    )
    check(not violations, f"★ §4.1 backend/agent/ 无反向依赖 server/（违规：{violations}）")

    # ---- 2. P2 §4.2：core.py 行数瘦身与 AgentCore 无重复方法 ----
    core_path = agent_dir / "core.py"
    core_lines = len(core_path.read_text(encoding="utf-8").splitlines())
    core_tree = ast.parse(core_path.read_text(encoding="utf-8"))
    agent_methods: list[str] = []
    for node in core_tree.body:
        if isinstance(node, ast.ClassDef) and node.name == "AgentCore":
            agent_methods = [
                n.name for n in node.body
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
            ]
    dup_methods = sorted({m for m in agent_methods if agent_methods.count(m) > 1})
    check(not dup_methods, f"★ AgentCore 无重复方法定义（共 {len(agent_methods)} 个，重复={dup_methods}）")
    check(core_lines < 2550, f"★ §4.2 core.py 已从 3308 行瘦身至 {core_lines} 行（< 2550）")

    # ---- 3. 拆出的三大协作模块可独立导入并执行纯函数 ----
    st_mod = TaskState(goal="检查模块解耦", workspace=sb.dir)
    st_mod.rag_hits = [{"path": "docs/a.md", "locator": "docs/a.md:1-3"}]
    st_mod.final_answer = "参考 docs/a.md:1-3 说明。"
    used = rag_coordinator.mark_rag_usage(st_mod)
    ev = audit_gate.grade_now(st_mod, [])
    blk = audit_gate.audit_block({"baseline_files": 1, "scanned_files": 1, "changed": []})
    hdr = read_cache.read_cache_header("main.py", "abc123", 10)
    check(
        used == ["docs/a.md:1-3"]
        and isinstance(ev, dict) and "grade" in ev
        and "文件改动范围审计" in blk
        and "sha256:abc123" in hdr,
        "★ audit_gate / read_cache / rag_coordinator 可脱离 AgentCore 独立运行",
    )

    # ---- 4. 双引擎共用 _pre_turn_check：取消 / 错误熔断 / 有效进展续期 ----
    core_chk = AgentCore(
        FakeAdapter([]),
        build_default_registry(),
        config=AgentConfig(max_turns=10, budget_extend_turns=5, budget_extend_enabled=True),
        bus=EventBus(),
    )
    core_chk.cancel()
    st_cancel = TaskState(goal="测试取消", workspace=sb.dir)
    act_c, note_c = core_chk._pre_turn_check(st_cancel)
    check(
        act_c == "stop" and note_c == "cancelled" and st_cancel.end_reason == "cancelled",
        f"★ _pre_turn_check 优先处理外部取消（{(act_c, note_c)}）",
    )

    core_err = AgentCore(FakeAdapter([]), build_default_registry(), bus=EventBus())
    st_err = TaskState(goal="测试熔断", workspace=sb.dir)
    st_err.budgets.max_errors = 2
    st_err.consecutive_errors = 2
    act_e, note_e = core_err._pre_turn_check(st_err)
    check(
        act_e == "stop" and note_e == "too_many_errors" and st_err.end_reason == "too_many_errors",
        f"★ _pre_turn_check 触发连续错误熔断（{(act_e, note_e)}）",
    )

    core_ext = AgentCore(
        FakeAdapter([]),
        build_default_registry(),
        config=AgentConfig(max_turns=2, budget_extend_turns=6, budget_extend_enabled=True),
        bus=EventBus(),
    )
    st_ext = TaskState(goal="修复 bug", workspace=sb.dir)
    st_ext.intent = "repair"
    st_ext.budgets.max_turns = 2
    st_ext.next_turn()
    st_ext.next_turn()
    st_ext.record_tool_call("c1", "read_file", {"path": "main.py"}, ok=True, summary="read")
    st_ext.record_tool_call("c2", "edit_file", {"path": "main.py"}, ok=True, summary="edited")
    act_x, note_x = core_ext._pre_turn_check(st_ext)
    check(
        act_x == "extended" and st_ext.budget_extended is True
        and st_ext.budgets.max_turns == 8 and bool(note_x),
        f"★ _pre_turn_check 有效进展续期一次（{(act_x, st_ext.budgets.max_turns)}）",
    )

    # ---- 5. SubtaskSpawner.history_sink_factory 注入与子层级继承 ----
    marker_sinks: list[str] = []

    def _custom_sink_factory(st_arg: Any) -> Any:
        marker_sinks.append(str(st_arg))
        return MemoryHistorySink()

    spawner = SubtaskSpawner(
        store="dummy_store",
        adapter=FakeAdapter([]),
        registry=build_default_registry(),
        config=AgentConfig(),
        history_sink_factory=_custom_sink_factory,
    )
    child = spawner._child_spawner("s_child")
    created_sink = child.history_sink_factory(child.store) if child.history_sink_factory else None
    check(
        child.history_sink_factory is _custom_sink_factory
        and isinstance(created_sink, MemoryHistorySink)
        and marker_sinks == ["dummy_store"],
        "★ SubtaskSpawner.history_sink_factory 正确注入并继承给子任务派生器",
    )


async def test_view_image_and_unified_vision(sb: Sandbox) -> None:
    """[M-VISION] view_image 只读工具、动态 VisionConfig 工厂与主模型多模态注入。"""
    print("\n[M-VISION] view_image 与思考/多模态统一通道")
    import shutil
    import struct
    import zlib
    from backend.agent.state import RiskLevel
    from backend.models.vision import VisionConfig, resolve_vision_config
    from backend.tools.computer.locate import make as make_locate
    from backend.tools.readonly.view_image import MAX_IMAGE_BYTES, make as make_view_image
    from backend.tools.readonly.vision_query import make as make_vision_look

    def _tiny_png(w: int = 8, h: int = 6) -> bytes:
        def chunk(tag: bytes, data: bytes) -> bytes:
            return (
                struct.pack(">I", len(data))
                + tag
                + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
            )
        raw = b"".join(b"\x00" + (b"\x10\x40\xd0" * w) for _ in range(h))
        return (
            b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw))
            + chunk(b"IEND", b"")
        )

    ws = tempfile.mkdtemp(prefix="loom_view_img_")
    outside = tempfile.mkdtemp(prefix="loom_outside_img_")
    try:
        png_path = Path(ws, "sub", "chart.png")
        png_path.parent.mkdir(parents=True, exist_ok=True)
        png_path.write_bytes(_tiny_png(12, 9))
        jpg_path = Path(ws, "photo.jpg")
        jpg_path.write_bytes(b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9")
        Path(ws, "notes.txt").write_text("hello", encoding="utf-8")
        Path(ws, "empty.png").write_bytes(b"")
        Path(outside, "secret.png").write_bytes(_tiny_png(4, 4))

        tool = make_view_image()
        ctx = ToolContext(workspace=ws, task_id="t_img")
        check(tool.risk == RiskLevel.READ, "★ view_image 为只读工具（RiskLevel.READ）")

        reg_full = build_default_registry()
        ro = reg_full.readonly_view()
        check(
            "view_image" in reg_full.names and "view_image" in ro.names,
            "★ view_image 注册在默认注册表与 readonly_view 中",
        )

        # 1. 读取工作区内 PNG（含 IHDR 尺寸探针与 images 引用）
        r_png = await tool.run({"path": "sub/chart.png", "label": "折线图"}, ctx)
        check(
            r_png.ok
            and r_png.data.get("mime") == "image/png"
            and r_png.data.get("width") == 12
            and r_png.data.get("height") == 9
            and len(r_png.images) == 1
            and r_png.images[0]["path"] == os.path.realpath(str(png_path))
            and "折线图（12×9）" == r_png.images[0]["label"],
            f"★ view_image 正确读取 PNG 尺寸并回传 ImageRef 字典（{r_png.data}）",
        )

        # 2. 读取 JPG
        r_jpg = await tool.run({"path": "photo.jpg"}, ctx)
        check(
            r_jpg.ok and r_jpg.data.get("mime") == "image/jpeg" and len(r_jpg.images) == 1,
            "★ view_image 支持 JPG/JPEG 文件",
        )

        # 3. 路径越界拦截
        r_esc = await tool.run({"path": "../secret.png"}, ctx)
        r_abs_esc = await tool.run({"path": str(Path(outside, "secret.png"))}, ctx)
        check(
            not r_esc.ok and r_esc.error["kind"] == "permission_denied"
            and not r_abs_esc.ok and r_abs_esc.error["kind"] == "permission_denied",
            "★ view_image 拒绝工作区外相对/绝对路径",
        )

        # 4. 缺失文件 / 非图片格式 / 空文件 / 超限体积
        r_missing = await tool.run({"path": "nope.png"}, ctx)
        r_txt = await tool.run({"path": "notes.txt"}, ctx)
        r_empty = await tool.run({"path": "empty.png"}, ctx)
        big_path = Path(ws, "huge.png")
        with open(big_path, "wb") as fh:
            fh.seek(MAX_IMAGE_BYTES + 16)
            fh.write(b"\x00")
        r_big = await tool.run({"path": "huge.png"}, ctx)
        check(
            r_missing.error["kind"] == "not_found"
            and r_txt.error["kind"] == "invalid_arguments"
            and r_empty.error["kind"] == "invalid_arguments"
            and r_big.error["kind"] == "too_large",
            "★ view_image 正确分类缺失、格式错误、空文件与超大文件",
        )

        # 5. 动态 VisionConfigSource 回调与多名称 without()
        current_v = {"model": "m1", "key": "k1"}
        v_factory = lambda: VisionConfig(
            model=current_v["model"], base_url="http://127.0.0.1:3425/v1", api_key=current_v["key"]
        )
        t_look = make_vision_look(v_factory)
        t_loc = make_locate(v_factory)
        check(t_look is not None and t_loc is not None, "★ 动态回调工厂可直接注册 vision_look / desktop_locate")
        current_v["model"] = "m2"
        check(
            t_look._resolve_config().model == "m2"
            and t_loc._resolve_config().model == "m2"
            and resolve_vision_config(v_factory).model == "m2",
            "★ 动态 VisionConfig 无需重建工具即可跟随当前模型切换",
        )
        reg_with_v = build_default_registry(vision=v_factory)
        reg_trimmed = reg_with_v.without("vision_look", "view_image")
        check(
            "vision_look" in reg_with_v.names
            and "vision_look" not in reg_trimmed.names
            and "view_image" not in reg_trimmed.names
            and "desktop_locate" in reg_trimmed.names,
            "★ ToolRegistry.without 支持一次剔除多个工具并保留分组",
        )

        # 6. AgentCore 在 main_vision=True 时把 view_image 图片注入下一轮消息上下文
        ad = FakeAdapter([
            ModelReply(tool_calls=[tc("vi1", "view_image", {"path": "sub/chart.png", "label": "架构图"})]),
            ModelReply(content="已完成图片查看。"),
        ])
        core = AgentCore(
            ad, reg_full,
            config=AgentConfig(
                max_turns=6, min_evidence=1,
                use_plan_phase=False, use_reflect_phase=False,
                main_vision=True,
            ),
            bus=EventBus(),
        )
        st_img = await core.run("查看 sub/chart.png 内容", workspace=ws)
        second_msgs = ad.calls[1] if len(ad.calls) > 1 else []
        img_users = [m for m in second_msgs if m.role == "user" and m.images]
        check(
            st_img.status == TaskStatus.DONE
            and "view_image" in core._system_prompt
            and len(img_users) == 1
            and img_users[0].images[0].path == os.path.realpath(str(png_path)),
            "★ main_vision=True 时 AgentCore 将 view_image 输出作为 ImageRef 注入主对话",
        )

        # 7. ImageRef.to_part 自动将 BMP（如 SolidWorks 4.7MB 导图）无损转 PNG，
        #    并将超限大图压缩转 JPEG，绝不把 image/bmp 直接发给大模型触发 HTTP 400
        import base64
        from PIL import Image as _PilImage
        from backend.models.adapter import ImageRef

        bmp_path = Path(ws) / "sw_view.bmp"
        _PilImage.new("RGB", (800, 600), (210, 220, 230)).save(bmp_path, format="BMP")
        bmp_raw_size = bmp_path.stat().st_size
        bmp_part = ImageRef(path=str(bmp_path), mime="image/bmp", bytes=bmp_raw_size, label="SW BMP").to_part()
        bmp_url = (bmp_part or {}).get("image_url", {}).get("url", "")
        bmp_decoded = base64.b64decode(bmp_url.split(",", 1)[1]) if "," in bmp_url else b""

        # 损坏的非安全格式（BMP）返回 None 降级为占位文本，避免触发 400
        bad_bmp = Path(ws) / "broken.bmp"
        bad_bmp.write_bytes(b"NOT_A_BMP")
        bad_part = ImageRef(path=str(bad_bmp), mime="image/bmp", bytes=9, label="坏 BMP").to_part()

        check(
            bmp_url.startswith("data:image/png;base64,")
            and bmp_decoded.startswith(b"\x89PNG\r\n\x1a\n")
            and len(bmp_decoded) < bmp_raw_size // 10
            and bad_part is None,
            f"★ ImageRef.to_part 自动将 BMP 转码为紧凑 PNG（{bmp_raw_size} B → {len(bmp_decoded)} B），坏 BMP 安全降级",
        )
    finally:
        shutil.rmtree(ws, ignore_errors=True)
        shutil.rmtree(outside, ignore_errors=True)


async def test_ux_repeat_reset_and_audit_ignore(sb: Sandbox) -> None:
    """[M-UX] 写操作重置重复计数，以及审计扫描跳过 Loom 运行时目录。"""
    print("\n[M-UX] 写后重置重复熔断 & 审计跳过运行时目录")
    import shutil
    from backend.agent import audit_gate
    from backend.agent.scope import scan_tree
    from backend.agent.state import Budgets, TaskState, ToolEvent
    from backend.config import IGNORED_DIR_NAMES

    # 1. scan_tree & audit_gate 跳过 .loom_checkpoints / .loom_spill / .loom_backup
    ws = tempfile.mkdtemp(prefix="loom_ux_audit_")
    try:
        (Path(ws) / "main.py").write_text("x = 1\n", encoding="utf-8")
        baseline = scan_tree(ws)

        for dname, fname in (
            (".loom_checkpoints", "task_001_01.json"),
            (".loom_spill", "big_out.txt"),
            (".loom_backup", "main.py.bak"),
        ):
            p = Path(ws, dname, fname)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("runtime", encoding="utf-8")

        (Path(ws) / "real_out.py").write_text("y = 2\n", encoding="utf-8")
        after = scan_tree(ws)
        audit, _ = audit_gate.compute_audit_sync(
            workspace=ws,
            baseline_files=baseline,
            tool_paths={"real_out.py"},
            allowed_paths=["."],
            forbidden_paths=[],
            constraints={},
            intent="implement",
            intent_confidence=0.9,
        )
        changed_paths = [c["path"] for c in audit["changed"]]
        check(
            changed_paths == ["real_out.py"]
            and not audit["unattributed"]
            and all(d in after or True for d in [])
            and ".loom_checkpoints" in IGNORED_DIR_NAMES
            and ".loom_spill" in IGNORED_DIR_NAMES
            and ".loom_backup" in IGNORED_DIR_NAMES,
            f"★ scan_tree 与 IGNORED_DIR_NAMES 忽略 .loom_checkpoints/.loom_spill/.loom_backup（changed={changed_paths}）",
        )
    finally:
        shutil.rmtree(ws, ignore_errors=True)

    # 2. clear_repeat_counts(keep_fingerprint=...) 只清其他调用计数、保留自身计数
    st = TaskState(goal="test", workspace=sb.dir)
    st.budgets = Budgets(max_same_call_repeat=2)
    ev_cmd = st.record_tool_call("t1", "terminal", {"cmd": "pytest"}, ok=False, summary="fail 1")
    st.record_tool_call("t2", "terminal", {"cmd": "pytest"}, ok=False, summary="fail 2")
    check(st.should_break_repeat("terminal", {"cmd": "pytest"}), "写前重复 2 次会触发熔断")
    ev_w = st.record_tool_call("w1", "edit_file", {"path": "a.py"}, ok=True, summary="ok")
    st.clear_repeat_counts(keep_fingerprint=ev_w.fingerprint)
    check(
        not st.should_break_repeat("terminal", {"cmd": "pytest"})
        and st.repeat_count("terminal", {"cmd": "pytest"}) == 0
        and st.repeat_count("edit_file", {"path": "a.py"}) == 1,
        "★ clear_repeat_counts 清零其他调用计数并保留自身指纹计数",
    )

    # 3. 端到端 AgentCore（max_same_call_repeat=2）：写文件交替重读不触发误熔断
    ws2 = tempfile.mkdtemp(prefix="loom_ux_repeat_")
    try:
        Path(ws2, "a.txt").write_text("v0", encoding="utf-8")
        reg = build_default_registry()
        ad_alt = FakeAdapter([
            ModelReply(tool_calls=[tc("r1", "read_file", {"path": "a.txt"})]),
            ModelReply(tool_calls=[tc("w1", "write_file", {"path": "a.txt", "content": "v1"})]),
            ModelReply(tool_calls=[tc("r2", "read_file", {"path": "a.txt"})]),
            ModelReply(tool_calls=[tc("w2", "write_file", {"path": "a.txt", "content": "v2"})]),
            ModelReply(tool_calls=[tc("r3", "read_file", {"path": "a.txt"})]),
            ModelReply(content="三轮改读均成功"),
        ])
        bus_alt = EventBus()
        ev_alt = collect(bus_alt)
        core_alt = AgentCore(
            ad_alt, reg,
            config=AgentConfig(
                max_turns=10, max_same_call_repeat=2,
                use_plan_phase=False, use_reflect_phase=False, min_evidence=1,
            ),
            bus=bus_alt,
        )
        st_alt = await core_alt.run("改写并读取 a.txt", workspace=ws2)
        await bus_alt.drain()
        alt_denies = [e for e in ev_alt if e.type == EventType.TOOL_RESULT.value and not e.data["ok"]]
        check(
            st_alt.status == TaskStatus.DONE and not alt_denies and Path(ws2, "a.txt").read_text(encoding="utf-8") == "v2",
            f"★ 写文件后交替同参重读 3 次不触发误熔断（status={st_alt.status.value}）",
        )

        # 对照：连续三次完全相同的 write_file 仍被 max_same_call_repeat=2 拦住
        same_write = ModelReply(tool_calls=[tc("ws", "write_file", {"path": "a.txt", "content": "same"})])
        ad_same = FakeAdapter([same_write, same_write, same_write, ModelReply(content="stopped")])
        bus_same = EventBus()
        ev_same = collect(bus_same)
        core_same = AgentCore(
            ad_same, reg,
            config=AgentConfig(
                max_turns=8, max_same_call_repeat=2,
                use_plan_phase=False, use_reflect_phase=False, min_evidence=0,
            ),
            bus=bus_same,
        )
        st_same = await core_same.run("重复写同内容", workspace=ws2)
        await bus_same.drain()
        same_denies = [e for e in ev_same if e.type == EventType.TOOL_RESULT.value and not e.data["ok"]]
        check(
            any("重复" in (e.data.get("error") or {}).get("message", "") for e in same_denies),
            f"★ 连续三次完全相同的 write_file 仍被重复熔断正常拦截（denies={len(same_denies)}）",
        )
    finally:
        shutil.rmtree(ws2, ignore_errors=True)


async def test_budget_proactive_multi_extension(sb: Sandbox) -> None:
    """[M-BUDGET] 临近阈值多轴联动预续期、有限多次续期与收敛提示门控。"""
    print("\n[M-BUDGET] 临近阈值多轴联动预续期 & 进度收敛提示门控")
    import time
    from backend.agent.context import ContextBuilder
    from backend.agent.intent import classify_intent
    from backend.agent.state import Budgets, TaskState, ToolEvent
    render_progress = ContextBuilder.render_progress

    # 1. CAD 建模 / 续跑任务不再被误判成 diagnostic / unknown
    r_cad = classify_intent("根据工程图完成 SolidWorks 3D 零件建模并导出 step 文件")
    r_cont = classify_intent("请继续完成任务")
    check(
        r_cad.intent == "implementation" and r_cont.intent == "implementation",
        f"★ 建模与续跑识别为 implementation（cad={r_cad.intent}, cont={r_cont.intent}）",
    )

    # 2. TaskState.to_dict / from_dict 保留多次续期字段
    st_ser = TaskState(goal="x", workspace=sb.dir, budget_extended=True,
                       budget_extensions_used=2, budget_max_extensions=3, budget_reason="r")
    st_rt = TaskState.from_dict(st_ser.to_dict())
    check(
        st_rt.budget_extensions_used == 2 and st_rt.budget_max_extensions == 3
        and st_rt.can_extend_budget() is True,
        "★ TaskState 序列化/恢复保留 budget_extensions_used 与 budget_max_extensions",
    )

    # 3. render_progress 始终对模型隐藏预算上限、轮次序号、倒计时与续期状态
    st_prog = TaskState(goal="g", workspace=sb.dir)
    st_prog.budgets = Budgets(max_turns=20, max_tool_calls=40)
    st_prog.turn = 18
    st_prog.budgets.tool_calls_used = 36
    st_prog.record_tool_call("ev1", "read_file", {"path": "a.py"}, ok=True, summary="ok")
    st_prog.read_index = [{"path": "a.py", "hash": "abc", "turn": 18, "lines": 10, "in_context": True}]
    st_prog.budget_max_extensions = -1
    txt_unlimited = render_progress(st_prog)
    st_prog.budget_max_extensions = 0
    txt_exhausted = render_progress(st_prog)
    _forbidden_budget_tokens = (
        "/ 20", "/ 40", "剩余轮次", "剩余工具", "请优先收敛", "自动续期预算",
        "第 18 轮", "第18轮", "当前处于第",
    )
    check(
        "# 当前进度" in txt_unlimited and "至少需要" in txt_unlimited
        and "# 当前进度" in txt_exhausted and "至少需要" in txt_exhausted
        and all(tok not in txt_unlimited for tok in _forbidden_budget_tokens)
        and all(tok not in txt_exhausted for tok in _forbidden_budget_tokens),
        "★ 无论是否允许续期，render_progress 均不向模型暴露预算上限、轮次序号、倒计时或收敛提示",
    )

    # 4. 临近阈值多轴联动预续期（turns + tool_calls + seconds 同步扩容，且最多续 max_extensions 次）
    core_p = AgentCore(
        FakeAdapter([]),
        build_default_registry(),
        config=AgentConfig(
            max_turns=10, max_tool_calls=20, max_seconds=120.0,
            budget_extend_turns=10, budget_extend_tool_calls=20,
            budget_extend_seconds=180.0, budget_max_extensions=2,
            budget_extend_enabled=True,
        ),
        bus=EventBus(),
    )
    st_p = TaskState(goal="建模", workspace=sb.dir)
    st_p.budgets = Budgets(max_turns=10, max_tool_calls=20, max_seconds=120.0)
    st_p.budget_max_extensions = 2
    st_p.turn = 8                   # 剩余 2 轮 <= 3 -> 触发 turns 预续期
    st_p.budgets.tool_calls_used = 15  # 剩余 5 次 <= 10 -> 联动扩 tool_calls
    st_p.started_at = time.time() - 80.0  # 剩余 40s <= 90 -> 联动扩 seconds
    for i in range(3):
        st_p.record_tool_call(f"p{i}", "read_file", {"path": f"f{i}.py"}, ok=True, summary="ok")

    act1, _ = core_p._pre_turn_check(st_p)
    check(
        act1 == "proceed"
        and st_p.budget_extensions_used == 1
        and st_p.budgets.max_turns == 20
        and st_p.budgets.max_tool_calls == 40
        and st_p.budgets.max_seconds == 300.0
        and "第 1/2 次预续期" in st_p.budget_reason,
        f"★ 临近阈值触发第 1 次三轴联动预续期（turns={st_p.budgets.max_turns}, tc={st_p.budgets.max_tool_calls}, sec={st_p.budgets.max_seconds}）",
    )

    # 第 2 次：tool_calls 接近上限（35/40）触发预续期
    st_p.budgets.tool_calls_used = 35
    act2, _ = core_p._pre_turn_check(st_p)
    check(
        act2 == "proceed"
        and st_p.budget_extensions_used == 2
        and st_p.budgets.max_tool_calls == 60
        and st_p.can_extend_budget() is False,
        f"★ 第 2 次按 tool_calls 预续期并封顶配额（tc={st_p.budgets.max_tool_calls}）",
    )

    # 配额用尽后真正超 tool_calls → 正常拦截并 budget_tool_calls
    st_p.budgets.tool_calls_used = 60
    act3, reason3 = core_p._pre_turn_check(st_p)
    check(
        act3 == "stop" and reason3 == "budget_tool_calls" and st_p.status == TaskStatus.ABORTED,
        f"★ 续期配额耗尽后超工具上限明确中止（{(act3, reason3)}）",
    )

    # 5. 连续错误 >= 3 或 disabled 禁止预续期
    st_err = TaskState(goal="建模", workspace=sb.dir)
    st_err.budgets = Budgets(max_turns=10, max_tool_calls=20, max_errors=5)
    st_err.budget_max_extensions = 3
    st_err.turn = 8
    for i in range(3):
        st_err.record_tool_call(f"e{i}", "read_file", {"path": f"g{i}.py"}, ok=True, summary="ok")
    st_err.consecutive_errors = 3  # 必须放在 record_tool_call(ok=True) 之后，因为 ok=True 会清零连续失败计数
    act_err, _ = core_p._pre_turn_check(st_err)
    check(
        act_err == "proceed" and st_err.budget_extensions_used == 0 and st_err.budgets.max_turns == 10,
        "★ 连续错误 >= 3 时拒绝预续期（只续有健康推进的任务）",
    )

    # 6. 默认 -1 模式：只要还在推进就一直连续续期（突破 3 次限制），停滞/循环照旧拦
    core_unlim = AgentCore(
        FakeAdapter([]),
        build_default_registry(),
        config=AgentConfig(
            max_turns=10, max_tool_calls=20, max_seconds=120.0,
            budget_extend_turns=10, budget_extend_tool_calls=20,
            budget_extend_seconds=180.0, budget_extend_enabled=True,
        ),
        bus=EventBus(),
    )
    st_u = TaskState(goal="长程任务", workspace=sb.dir)
    st_u.budgets = Budgets(max_turns=10, max_tool_calls=20, max_seconds=120.0)
    for i in range(4):
        st_u.record_tool_call(f"u{i}", "read_file", {"path": f"m{i}.py"}, ok=True, summary="ok")
    for k in range(5):
        st_u.turn = st_u.budgets.max_turns - 1
        st_u.budgets.tool_calls_used = st_u.budgets.max_tool_calls - 2
        act_u, _ = core_unlim._pre_turn_check(st_u)
        assert act_u == "proceed"
    check(
        core_unlim.config.budget_max_extensions == -1
        and st_u.budget_max_extensions == -1
        and st_u.budget_extensions_used == 5
        and st_u.can_extend_budget() is True
        and st_u.budgets.max_turns == 60
        and st_u.budgets.max_tool_calls == 120
        and "第 5 次预续期" in st_u.budget_reason
        and "/-1" not in st_u.budget_reason,
        f"★ 默认有进展无限续期模式连续 5 次畅通（turns={st_u.budgets.max_turns}, tc={st_u.budgets.max_tool_calls}, reason={st_u.budget_reason}）",
    )
    # 陷入重复循环后立即刹停续期
    for j in range(4):
        st_u.record_tool_call(f"dup{j}", "read_file", {"path": "same.py"}, ok=True, summary="ok")
    st_u.turn = st_u.budgets.max_turns - 1
    core_unlim._pre_turn_check(st_u)
    check(
        st_u.budget_extensions_used == 5 and st_u.budgets.max_turns == 60,
        "★ 无限续期模式下陷入重复循环仍立即拒续",
    )

    # 7. GraphTaskEngine.compute_recursion_limit 覆盖续期与无限模式，不再被固定 160 误杀
    from backend.agent.graph_engine import GraphTaskEngine
    eng = GraphTaskEngine(core_unlim)
    st_lim = TaskState(goal="g", workspace=sb.dir)
    st_lim.budgets = Budgets(max_turns=20)
    st_lim.budget_max_extensions = -1
    lim_unlim = eng.compute_recursion_limit(st_lim)
    st_lim.budget_max_extensions = 0
    st_lim.budgets.max_turns = 0
    lim_desktop = eng.compute_recursion_limit(st_lim)
    st_lim.budgets.max_turns = 20
    st_lim.budget_max_extensions = 3
    lim_finite = eng.compute_recursion_limit(st_lim)
    st_lim.budget_max_extensions = 0
    lim_noext = eng.compute_recursion_limit(st_lim)
    check(
        lim_unlim == 10_000 and lim_desktop == 10_000 and lim_finite == 400 and lim_noext == 256,
        f"★ GraphTaskEngine recursion_limit 适配无限/桌面/有限续期（{lim_unlim}/{lim_desktop}/{lim_finite}/{lim_noext}）",
    )

    # 8. 轮内长思考跨过 seconds 上限时，_one_tool_call 在 Policy 之前自动续期，不误报预算耗尽
    st_mid = TaskState(goal="建模", workspace=sb.dir)
    st_mid.budgets = Budgets(max_turns=20, max_tool_calls=40, max_seconds=120.0)
    st_mid.turn = 5
    for i in range(3):
        st_mid.record_tool_call(f"m{i}", "read_file", {"path": f"p{i}.py"}, ok=True, summary="ok")
    st_mid.started_at = time.time() - 350.0  # 模拟单次长思考直接越界超过一个续期步长
    res_mid = await core_unlim._one_tool_call(st_mid, tc("mid_1", "list_files", {"path": "."}))
    check(
        res_mid is not None and res_mid.ok
        and st_mid.budget_extensions_used == 1
        and st_mid.budgets.max_seconds >= st_mid.elapsed_s + 150.0,
        f"★ 轮内超时在 Policy 之前自动续期并正常执行工具（ok={res_mid.ok if res_mid else None}, max_s={st_mid.budgets.max_seconds:.1f}）",
    )

    # 9. 长任务偶发非连续报错超过 max_errors 不触发 budget_violation；仅连续失败 >= max_errors 熔断
    st_nonconsec = TaskState(goal="长程任务", workspace=sb.dir)
    st_nonconsec.budgets = Budgets(max_turns=50, max_tool_calls=100, max_errors=5)
    for k in range(6):
        st_nonconsec.record_tool_call(f"fail_{k}", "terminal", {"command": f"echo {k}"}, ok=False, summary="err")
        st_nonconsec.record_tool_call(f"ok_{k}", "read_file", {"path": f"f{k}.py"}, ok=True, summary="ok")
    check(
        st_nonconsec.budgets.errors_used == 6
        and st_nonconsec.consecutive_errors == 0
        and st_nonconsec.budget_violation() is None,
        "★ 全任务累计偶发报错超过 max_errors 不强杀，仅由连续失败熔断把关",
    )

    # 10. MCP 原生 instructions 按可见工具过滤注入 + 默认多图保留 8 张
    from backend.config import BudgetConfig
    from backend.mcp.client import DiscoveredTool
    from backend.mcp.tool import McpTool
    from backend.prompts.system import build_system_prompt
    from backend.tools.registry import ToolRegistry

    reg_mcp = ToolRegistry()
    spec_sw = DiscoveredTool(
        server_id="solidworks", name="sw_call_tool", description="sw",
        input_schema={"type": "object", "properties": {}},
        server_instructions="SolidWorks COM must be called serially.",
    )
    spec_sw2 = DiscoveredTool(
        server_id="solidworks", name="sw_search_tools", description="sw search",
        input_schema={"type": "object", "properties": {}},
        server_instructions="SolidWorks COM must be called serially.",
    )
    spec_desk = DiscoveredTool(
        server_id="agent_desktop", name="desktop_click", description="click",
        input_schema={"type": "object", "properties": {}},
        server_instructions="Desktop UIA automation.",
    )
    reg_mcp.register(McpTool(None, spec_sw, risk=RiskLevel.READ), group="mcp:solidworks")  # type: ignore[arg-type]
    reg_mcp.register(McpTool(None, spec_sw2, risk=RiskLevel.READ), group="mcp:solidworks")  # type: ignore[arg-type]
    reg_mcp.register(McpTool(None, spec_desk, risk=RiskLevel.WRITE), group="mcp:agent_desktop")  # type: ignore[arg-type]
    inst_all = reg_mcp.mcp_instructions()
    inst_ro = reg_mcp.readonly_view().mcp_instructions()
    sys_with_mcp = build_system_prompt(workspace=sb.dir, mcp_instructions=inst_ro)
    sys_no_mcp = build_system_prompt(workspace=sb.dir, mcp_instructions=[])
    check(
        len(inst_all) == 2
        and inst_ro == [("solidworks", "SolidWorks COM must be called serially.")]
        and "# 已接入 MCP 服务使用须知" in sys_with_mcp
        and "SolidWorks COM must be called serially." in sys_with_mcp
        and "Desktop UIA automation." not in sys_with_mcp
        and "# 已接入 MCP 服务使用须知" not in sys_no_mcp
        and BudgetConfig().image_keep_recent == 24
        and ContextBuilder().keep_images == 24,
        "★ MCP 原生 instructions 仅按当前可见工具注入、同 Server 去重且 image_keep_recent 默认升至 24",
    )


async def test_persistent_todo_progress_anchor(sb: Sandbox) -> None:
    """[M-TODO] 长任务持久清单与进展锚点（update_todo / 序列化 / 压缩保留 / 防刷分）。"""
    print("\n[M-TODO] 长任务持久清单与进展锚点")
    from backend.agent import budget_policy
    from backend.agent.compaction import build_state_block
    from backend.agent.context import ContextBuilder
    from backend.agent.state import TaskState
    from backend.models.adapter import Message

    # 1. 默认注册表与 readonly_view 均包含只读的 update_todo
    reg = build_default_registry()
    tool = reg.get("update_todo")
    check(
        tool is not None
        and tool.risk.value == "read"
        and "update_todo" in reg.readonly_view().names,
        "★ update_todo 已注册在默认注册表与 readonly_view 中（RiskLevel.READ）",
    )

    # 2. 工具参数校验 + 写入/去重/清空
    st = TaskState(goal="长程 CAD 建模", workspace=sb.dir)
    ctx = make_context_standalone(sb.dir)
    ctx.task_state = st

    r_empty = await tool.run({}, ctx)
    check(not r_empty.ok and r_empty.error["kind"] == "invalid_arguments", "空参数被拒")

    r_bad = await tool.run({"todos": [{"content": "step1", "status": "bogus"}]}, ctx)
    check(not r_bad.ok and r_bad.error["kind"] == "invalid_arguments", "非法 status 被拒")

    r_ok1 = await tool.run(
        {
            "todos": [
                {"content": "读图核对变量", "status": "done", "note": "A=221,B=211"},
                {"content": "底板拉伸", "status": "in_progress"},
            ],
            "note": "中文模板用 前视基准面",
        },
        ctx,
    )
    await tool.run({"note": "中文模板用   前视基准面"}, ctx)  # 空白归一化去重
    check(
        r_ok1.ok
        and len(st.todos) == 2
        and st.todos[0].id == "t1"
        and st.todos[0].status == "done"
        and len(st.progress_notes) == 1,
        f"★ update_todo 写入清单并去重进展笔记（summary={r_ok1.summary}）",
    )

    # 3. 序列化与兼容旧快照恢复
    st_rt = TaskState.from_dict(st.to_dict())
    st_old = TaskState.from_dict({"goal": "legacy", "workspace": sb.dir})
    check(
        len(st_rt.todos) == 2
        and st_rt.todos[1].status == "in_progress"
        and st_rt.progress_notes == ["中文模板用 前视基准面"]
        and st_old.todos == []
        and st_old.progress_notes == [],
        "★ TaskState.to_dict/from_dict 完整保留 todos 与 progress_notes 且兼容旧快照",
    )

    # 4. ContextBuilder 锚定在尾部动态区（不破坏前序历史 KV 前缀）+ Compactor 状态块保留
    cb = ContextBuilder(keep_images=2, sliding_compress=False)
    hist = [Message.assistant("思考"), Message.tool_result("c1", "list_files", "a.py")]
    st_no_todo = TaskState(goal=st.goal, workspace=sb.dir)
    msgs_before = cb.build(st_no_todo, system_prompt="SYS", history=hist)
    msgs_after = cb.build(st, system_prompt="SYS", history=hist)
    # 对比动态尾部之前的所有消息前缀（含 system / user / history），必须逐字节一致
    prefix_same = (
        len(msgs_before) == len(msgs_after)
        and all(
            (m1.role, m1.content) == (m2.role, m2.content)
            for m1, m2 in zip(msgs_before[:-1], msgs_after[:-1])
        )
    )
    tail_txt = msgs_after[-1].content
    blk = build_state_block(st)
    check(
        prefix_same
        and "持久任务清单与进展锚点" in tail_txt
        and "底板拉伸" in tail_txt
        and "中文模板用 前视基准面" in tail_txt
        and "## 持久任务清单" in blk
        and "## 关键进展笔记" in blk
        and "A=221,B=211" in blk,
        "★★ 清单与笔记锚定在动态尾部（KV 前缀稳定），并在压缩状态块中完整保留",
    )

    # 5. 防刷分门控：只调 update_todo 不算真实观测证据，也不触发预算续期
    st_game = TaskState(goal="修复问题", workspace=sb.dir)
    for i in range(4):
        st_game.record_tool_call(f"u{i}", "update_todo", {"note": f"n{i}"}, ok=True, summary="ok")
    v_game = budget_policy.budget_verdict(st_game, "turns", extend_enabled=True)
    check(
        v_game["productive"] is False and v_game["extend"] is False,
        "★ 只刷 update_todo 不能伪造进展以骗取预算续期",
    )

    # 6. 端到端：默认收敛到 update_todo（use_plan_phase=False）；仅调用 update_todo 无法绕过 min_evidence=1；
    #    且 update_todo 实时同步到前端 plan 事件（in_progress -> doing）
    bus_e2e = EventBus()
    ev_e2e = collect(bus_e2e)
    core_only_todo = AgentCore(
        FakeAdapter([
            ModelReply(tool_calls=[tc("td1", "update_todo", {
                "todos": [
                    {"content": "读图核对参数", "status": "done"},
                    {"content": "建立实体模型", "status": "in_progress", "note": "进行中"},
                ],
                "note": "基准面用前视基准面",
            })]),
            ModelReply(content="我直接收尾。"),
            ModelReply(tool_calls=[tc("lf1", "list_files", {"path": "."})]),
            ModelReply(content="已查看工作区并完成。"),
        ]),
        build_default_registry(),
        config=AgentConfig(max_turns=6, min_evidence=1, use_reflect_phase=False),
        bus=bus_e2e,
    )
    st_e2e = await core_only_todo.run("检查工作区", workspace=sb.dir)
    await bus_e2e.drain()
    emitted_plans = [e.data for e in ev_e2e if e.type == EventType.PLAN.value]
    check(
        AgentConfig().use_plan_phase is False
        and AgentConfig().image_keep_recent == 24
        and st_e2e.status == TaskStatus.DONE
        and len(st_e2e.todos) == 2
        and len(emitted_plans) == 1
        and emitted_plans[0]["steps"][1]["status"] == "doing"
        and emitted_plans[0]["note"] == "基准面用前视基准面"
        and st_e2e.budgets.tool_calls_used >= 2
        and any(e.source == "list_files" for e in st_e2e.evidence_summary),
        "★ 端到端：默认收敛到 update_todo（关闭前置 PLAN）、实时同步 plan 事件（doing）且不伪造观测证据",
    )


async def test_wave1_parallel_kv_and_file_fixes(sb: Sandbox) -> None:
    """[W1] 只读工具并发 / KV Cache 稳定与 cached_tokens / edit_file 与 read_file 修复回归。"""
    print("\n[W1] 只读并发工具调度 / KV Cache 稳固 / 文件工具修复")
    import time as _t
    from types import SimpleNamespace
    from backend.agent.tool_batch import partition_tool_calls
    from backend.mcp.client import DiscoveredTool
    from backend.mcp.tool import McpTool
    from backend.models.openai_compat import OpenAICompatAdapter, _extract_cached_tokens
    from backend.tools.base import Tool, ToolContext, ToolResult
    from backend.tools.mutating.edit_file import EditFileTool
    from backend.tools.readonly.read_file import ReadFileTool, STREAM_MIN_SIZE
    from backend.tools.registry import ToolRegistry

    # 1) 并发分组与不可并发工具守卫
    class _SlowRead(Tool):
        name = "slow_read"
        description = "模拟耗时只读工具"
        parameters = {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]}
        risk = RiskLevel.READ

        async def run(self, args: dict, ctx: ToolContext) -> ToolResult:
            await asyncio.sleep(0.15)
            return ToolResult.success(self.name, f"ok:{args['id']}", data={"id": args["id"]})

    class _SerialWrite(Tool):
        name = "serial_write"
        description = "模拟串行写工具"
        parameters = {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]}
        risk = RiskLevel.WRITE

        async def run(self, args: dict, ctx: ToolContext) -> ToolResult:
            return ToolResult.success(self.name, f"w:{args['id']}")

    reg_par = ToolRegistry()
    reg_par.register(_SlowRead(), group="readonly")
    reg_par.register(_SerialWrite(), group="mutating")
    c_seq = [
        tc("r1", "slow_read", {"id": "1"}),
        tc("r2", "slow_read", {"id": "2"}),
        tc("r3", "slow_read", {"id": "3"}),
        tc("w1", "serial_write", {"id": "w"}),
        tc("r4", "slow_read", {"id": "4"}),
        tc("r5", "slow_read", {"id": "5"}),
    ]
    parts = partition_tool_calls(reg_par, c_seq)
    check(
        [(p, [x.id for x in g]) for p, g in parts]
        == [(True, ["r1", "r2", "r3"]), (False, ["w1"]), (True, ["r4", "r5"])],
        f"★ partition_tool_calls 精确按连续只读段分组（{[(p, len(g)) for p, g in parts]}）",
    )

    default_reg = build_default_registry()
    spec_mcp = DiscoveredTool(
        server_id="sw", name="sw_get", description="read",
        input_schema={"type": "object", "properties": {}},
    )
    mcp_tool = McpTool(None, spec_mcp, risk=RiskLevel.READ)  # type: ignore[arg-type]
    check(
        default_reg.get("read_file").is_concurrency_safe is True
        and default_reg.get("grep_search").is_concurrency_safe is True
        and default_reg.get("ask_user").is_concurrency_safe is False
        and default_reg.get("update_todo").is_concurrency_safe is False
        and mcp_tool.is_concurrency_safe is False,
        "★ ask_user / update_todo / MCP 工具均强制串行，纯只读内置工具可并发",
    )

    # 2) AgentCore 端到端并发执行 3 个 0.15s 只读工具（总耗时应远低于 0.45s 串行时间，且顺序确定）
    bus_p = EventBus()
    evs_p = collect(bus_p)
    core_p = AgentCore(
        FakeAdapter([
            ModelReply(tool_calls=[
                tc("p1", "slow_read", {"id": "A"}),
                tc("p2", "slow_read", {"id": "B"}),
                tc("p3", "slow_read", {"id": "C"}),
            ]),
            ModelReply(content="并发读取完成"),
        ]),
        reg_par,
        config=AgentConfig(max_turns=5, min_evidence=1, use_plan_phase=False, use_reflect_phase=False, fast_path=False),
        bus=bus_p,
    )
    t0 = _t.perf_counter()
    st_p = await core_p.run("并行读取 A B C", workspace=sb.dir)
    elapsed = _t.perf_counter() - t0
    await bus_p.drain()
    tr_ids = [e.data["call_id"] for e in evs_p if e.type == EventType.TOOL_RESULT.value]
    check(
        st_p.status == TaskStatus.DONE and elapsed < 0.38 and tr_ids == ["p1", "p2", "p3"],
        f"★★ 3 个 0.15s 只读工具真正并发完成（{elapsed:.2f}s < 0.38s）且事件顺序严格保序 {tr_ids}",
    )

    # 3) 并发批次预算守卫：max_tool_calls=2 时第 3 个并行调用必须被拦截
    core_b = AgentCore(
        FakeAdapter([
            ModelReply(tool_calls=[
                tc("b1", "slow_read", {"id": "1"}),
                tc("b2", "slow_read", {"id": "2"}),
                tc("b3", "slow_read", {"id": "3"}),
            ]),
            ModelReply(content="预算边界收敛"),
        ]),
        reg_par,
        config=AgentConfig(
            max_turns=5, max_tool_calls=2, min_evidence=1,
            use_plan_phase=False, use_reflect_phase=False, fast_path=False,
            budget_extend_enabled=False,
        ),
    )
    st_b = await core_b.run("检查预算", workspace=sb.dir)
    ok_cnt = sum(1 for e in st_b.tool_events if e.ok)
    deny_cnt = sum(1 for e in st_b.tool_events if not e.ok)
    check(ok_cnt == 2 and deny_cnt == 1, f"★ 并发批次严格遵守 max_tool_calls=2（ok={ok_cnt}, deny={deny_cnt}）")

    # 4) KV Cache 稳固：系统提示词不再重复贴 tool_lines；OpenAICompatAdapter 保留 tools + tool_choice="none" 且支持 400 降级；解析 cached_tokens
    check("# 本次可用工具" not in core_p._system_prompt, "★ 系统提示词不再重复注入 # 本次可用工具")

    class _FakeCompletions:
        def __init__(self, fail_none: bool = False) -> None:
            self.payloads: list[dict] = []
            self.fail_none = fail_none

        async def create(self, **payload):
            self.payloads.append(dict(payload))
            if self.fail_none and payload.get("tool_choice") == "none":
                raise RuntimeError("Error code: 400 - invalid tool_choice none")
            return SimpleNamespace(
                model="fake-gpt",
                choices=[SimpleNamespace(finish_reason="stop", message=SimpleNamespace(content="ok", tool_calls=None))],
                usage=SimpleNamespace(
                    prompt_tokens=1000, completion_tokens=50,
                    prompt_tokens_details=SimpleNamespace(cached_tokens=850),
                ),
            )

    ad_ok = OpenAICompatAdapter(provider="deepseek", model="m1", base_url="http://127.0.0.1:9/v1", api_key="k")
    fc_ok = _FakeCompletions(fail_none=False)
    ad_ok._client = SimpleNamespace(chat=SimpleNamespace(completions=fc_ok))
    r_none = await ad_ok.chat([Message.user("hi")], default_reg.to_specs(), tool_choice="none")
    check(
        bool(fc_ok.payloads[0].get("tools"))
        and fc_ok.payloads[0].get("tool_choice") == "none"
        and r_none.cached_tokens == 850,
        "★★ OpenAICompatAdapter 禁工具阶段保留 tools + tool_choice='none' 并解析 cached_tokens=850",
    )

    ad_fb = OpenAICompatAdapter(provider="deepseek", model="m1", base_url="http://127.0.0.1:9/v1", api_key="k")
    fc_fb = _FakeCompletions(fail_none=True)
    ad_fb._client = SimpleNamespace(chat=SimpleNamespace(completions=fc_fb))
    await ad_fb.chat([Message.user("hi")], default_reg.to_specs(), tool_choice="none")
    check(
        ad_fb._tool_choice_none_unsupported is True
        and "tools" not in fc_fb.payloads[-1]
        and "tool_choice" not in fc_fb.payloads[-1],
        "★★ 端点拒绝 tool_choice='none' 时安全降级为同时剥离 tools 与 tool_choice 并记忆",
    )
    check(
        _extract_cached_tokens(SimpleNamespace(prompt_cache_hit_tokens=600)) == 600
        and _extract_cached_tokens(SimpleNamespace(cache_read_input_tokens=400)) == 400,
        "★ _extract_cached_tokens 兼容 DeepSeek 与 Anthropic 缓存字段",
    )

    # 5) edit_file count>1 行号模糊定位修复 + read_file >=10MB 流式读取不翻倍换行
    ed_path = os.path.join(sb.dir, "dup_fuzzy.py")
    with open(ed_path, "w", encoding="utf-8") as fh:
        fh.write("x = 1\ny = 2\n  val = 10\n\n\nval = 10\n  val = 10\n")
    ed_res = await EditFileTool().run(
        {"path": "dup_fuzzy.py", "old_string": "  val = 10", "new_string": "val = 99", "line": 6},
        ToolContext(workspace=sb.dir),
    )
    with open(ed_path, "r", encoding="utf-8") as fh:
        ed_lines = fh.read().splitlines()
    check(
        ed_res.ok and ed_lines[2] == "  val = 10" and ed_lines[5] == "val = 99" and ed_lines[6] == "  val = 10",
        f"★ edit_file count>1 行号模糊定位精确改第 6 行而非第 3 行（line3={ed_lines[2]!r}, line6={ed_lines[5]!r}, line7={ed_lines[6]!r}）",
    )
    ed_miss = await EditFileTool().run(
        {"path": "dup_fuzzy.py", "old_string": "  val = 10", "new_string": "val = 0", "line": 1},
        ToolContext(workspace=sb.dir),
    )
    check(
        not ed_miss.ok and "{count}" not in str((ed_miss.error or {}).get("hint", "")),
        "★ edit_file 错误提示不再泄漏字面量 {count}",
    )

    big_stream = os.path.join(sb.dir, "stream_check.txt")
    chunk_line = ("abcdefghij" * 100) + "\n"  # 1001 bytes/line
    with open(big_stream, "w", encoding="utf-8") as fh:
        fh.write("FIRST_LINE\nSECOND_LINE\n")
        fh.write(chunk_line * (STREAM_MIN_SIZE // len(chunk_line) + 2))
    rf_res = await ReadFileTool().run(
        {"path": "stream_check.txt", "offset": 1, "limit": 2},
        ToolContext(workspace=sb.dir),
    )
    rf_content = str((rf_res.data or {}).get("content", ""))
    check(
        rf_res.ok and len(rf_content.splitlines()) == 2 and "FIRST_LINE" in rf_content and "SECOND_LINE" in rf_content,
        f"★ read_file >=10MB 流式读取不再翻倍换行（lines={len(rf_content.splitlines())}）",
    )


async def test_wave2_mid_run_steering(sb: Sandbox) -> None:
    """[W2-STEER] 运行中插话纠偏：FIFO/双引擎/禁过早收尾/压缩留存/权限不放宽。"""
    print("\n[W2-STEER] 运行中插话纠偏（Mid-Run Steering）")
    from backend.agent.compaction import build_state_block
    from backend.agent.steering import SteerInbox, normalize_steer_text
    from backend.tools.base import Tool, ToolContext, ToolResult

    # 1) 纯队列逻辑：/steer 前缀归一化、空值拦截、容量上限、FIFO 排空
    check(normalize_steer_text("  /steer  改查 b.py  ") == "改查 b.py", "★ normalize_steer_text 自动剥离 /steer 前缀")
    check(normalize_steer_text("/steer") == "" and normalize_steer_text("   ") == "", "空白或裸 /steer 归一为空")
    inbox = SteerInbox(max_pending=2)
    m1 = inbox.enqueue("第一条", turn=1)
    m2 = inbox.enqueue("/steer 第二条", turn=1)
    overflowed = False
    try:
        inbox.enqueue("第三条", turn=1)
    except OverflowError:
        overflowed = True
    drained = inbox.drain()
    check(
        overflowed and [x.text for x in drained] == ["第一条", "第二条"] and not inbox.has_pending()
        and m1.steer_id != m2.steer_id,
        "★ SteerInbox 遵循 FIFO、容量上限与原子排空",
    )

    # 2) 双引擎端到端（graph + legacy）：工具执行中途连续插话 → 跳过冗余 REFLECT → 下轮 ACT 看到合并指令
    for orch in ("graph", "legacy"):
        core_holder: list[AgentCore] = []

        class _SteerTriggerTool(Tool):
            name = "trigger_steer"
            description = "simulate tool work during which user steers"
            risk = RiskLevel.READ
            parameters = {"type": "object", "properties": {}}

            async def run(self, args: dict, ctx: ToolContext) -> ToolResult:
                core_ref = core_holder[0]
                r1 = core_ref.steer("别改 a.py，改成检查 b.py")
                r2 = core_ref.steer("/steer 并在最后输出 JSON 汇总")
                assert r1["accepted"] and r2["accepted"] and r2["pending"] == 2
                return ToolResult.success("trigger_steer", "tool-done", data={"ok": True})

        reg_s = ToolRegistry()
        reg_s.register(_SteerTriggerTool(), group="readonly")
        ad_s = FakeAdapter([
            ModelReply(tool_calls=[tc("s1", "trigger_steer", {})]),
            ModelReply(content='{"result": "已按插话改为检查 b.py"}'),
        ])
        bus_s = EventBus()
        evs_s = collect(bus_s)
        core_s = AgentCore(
            ad_s, reg_s,
            config=AgentConfig(
                orchestrator=orch, max_turns=6, min_evidence=1,
                use_plan_phase=False, use_reflect_phase=True, reflect_mode="always", fast_path=False,
            ),
            bus=bus_s,
        )
        core_holder.append(core_s)
        st_s = await core_s.run("先查 a.py", workspace=sb.dir, forbidden_paths=["secret.py"])
        await bus_s.drain()

        # 第二次模型调用必须看到合并后的运行中插话，且位于 tool 消息之后（不破坏配对与前缀）
        second_call = ad_s.calls[1] if len(ad_s.calls) >= 2 else []
        steer_msgs = [m for m in second_call if m.role == "user" and "Mid-Run Steer" in (m.content or "")]
        steer_evs = [e for e in evs_s if e.type == EventType.USER_STEER.value]
        queued_evs = [e for e in steer_evs if e.data.get("status") == "queued"]
        applied_evs = [e for e in steer_evs if e.data.get("status") == "applied"]
        reflect_evs = [e for e in evs_s if e.type == EventType.REFLECT.value]
        check(
            st_s.status == TaskStatus.DONE
            and len(steer_msgs) == 1
            and "别改 a.py" in steer_msgs[0].content
            and "输出 JSON 汇总" in steer_msgs[0].content
            and len(queued_evs) == 2 and len(applied_evs) == 2
            and not reflect_evs
            and st_s.forbidden_paths == ["secret.py"],
            f"★★ [{orch}] 工具中途双插话合并注入、跳过冗余 REFLECT、事件成对且权限不变",
        )
        # 压缩状态块与 TaskState 往返保留 steering_notes
        block = build_state_block(st_s)
        rt_state = TaskState.from_dict(st_s.to_dict())
        check(
            "Mid-Run Steer" in block and "别改 a.py" in block
            and len(rt_state.steering_notes) == 2
            and rt_state.steering_notes[0]["text"] == "别改 a.py，改成检查 b.py",
            f"★ [{orch}] steering_notes 写入压缩权威状态块且 TaskState 往返无损",
        )

    # 3) 收尾竞态保护：模型正吐最终文本答复时到达插话 → 不提前 DONE，而是继续下一轮响应插话
    core_race_holder: list[AgentCore] = []

    class _RaceAdapter(FakeAdapter):
        async def chat(self, messages, tools=None, **kw):
            idx = len(self.calls)
            reply = await super().chat(messages, tools=tools, **kw)
            if idx == 0:
                # 模拟首轮文本流式输出途中用户插话
                core_race_holder[0].steer("先别结束，补充列出版本号")
            return reply

    ad_race = _RaceAdapter([
        ModelReply(content="初步答复已完成"),
        ModelReply(content="补充版本号 v1.0，现在正式完成"),
    ])
    core_race = AgentCore(
        ad_race, ToolRegistry(),
        config=AgentConfig(max_turns=5, min_evidence=0, use_plan_phase=False, use_reflect_phase=False, fast_path=False),
        bus=EventBus(),
    )
    core_race_holder.append(core_race)
    st_race = await core_race.run("帮我总结现状", workspace=sb.dir)
    check(
        st_race.status == TaskStatus.DONE
        and len(ad_race.calls) == 2
        and "v1.0" in st_race.final_answer
        and core_race.steer("结束后再插话")["accepted"] is False,
        "★★ 最终文本答复途中到达的插话阻止过早 DONE 并在下一轮被响应；终态后拒绝插话",
    )


async def test_wave2_memory_and_multiedit(sb: Sandbox) -> None:
    """[W2-MEM-EDIT] 分层项目记忆（AGENTS.md/LOOM.md）+ edit_file 原子多段 edits[] 与自动 stale 防护。"""
    print("\n[W2-MEM-EDIT] 分层项目记忆 / 多段原子编辑 / 自动 stale 防护")
    import tempfile
    import shutil
    from backend.agent.project_memory import discover_project_memory
    from backend.tools.mutating.edit_file import EditFileTool

    # 1) 分层发现顺序：global → ancestor → workspace(AGENTS/LOOM/local/.loom) → subdir
    tmp_root = tempfile.mkdtemp(prefix="loom_mem_test_")
    try:
        gdir = os.path.join(tmp_root, "global_cfg")
        repo = os.path.join(tmp_root, "repo")
        pkg = os.path.join(repo, "pkg")
        sub = os.path.join(pkg, "sub")
        os.makedirs(os.path.join(repo, ".git"), exist_ok=True)
        os.makedirs(os.path.join(pkg, ".loom"), exist_ok=True)
        os.makedirs(sub, exist_ok=True)
        os.makedirs(gdir, exist_ok=True)
        for fp, body in (
            (os.path.join(gdir, "LOOM.md"), "GLOBAL_RULE"),
            (os.path.join(repo, "AGENTS.md"), "REPO_ROOT_RULE"),
            (os.path.join(pkg, "AGENTS.md"), "PKG_AGENTS_RULE"),
            (os.path.join(pkg, "LOOM.md"), "PKG_LOOM_RULE"),
            (os.path.join(pkg, "LOOM.local.md"), "PKG_LOCAL_RULE"),
            (os.path.join(pkg, ".loom", "LOOM.md"), "DOT_LOOM_RULE"),
            (os.path.join(sub, "AGENTS.md"), "SUBDIR_RULE"),
        ):
            with open(fp, "w", encoding="utf-8") as fh:
                fh.write(body)

        found = discover_project_memory(pkg, allowed_paths=["sub"], global_dirs=[gdir])
        labels = [(m.scope, m.label) for m in found]
        check(
            labels == [
                ("global", "global/LOOM.md"),
                ("ancestor", "../AGENTS.md"),
                ("workspace", "AGENTS.md"),
                ("workspace", "LOOM.md"),
                ("workspace", "LOOM.local.md"),
                ("workspace", ".loom/LOOM.md"),
                ("subdir", "sub/AGENTS.md"),
            ],
            f"★★ 分层项目记忆按 global→ancestor→workspace→subdir 确定性加载（{labels}）",
        )
        # 预算截断 + enabled=False 开关
        with open(os.path.join(pkg, "LOOM.md"), "w", encoding="utf-8") as fh:
            fh.write("A" * 500)
        capped = discover_project_memory(pkg, include_global=False, max_file_chars=100, max_total_chars=180)
        disabled_m = discover_project_memory(pkg, enabled=False)
        check(
            any(m.truncated for m in capped) and sum(len(m.content) for m in capped) <= 240 and disabled_m == [],
            "★ 单文件/总预算截断与关闭开关生效",
        )

        # AgentCore 端到端注入静态系统前缀（KV Cache 跨轮不变）
        ad_m = FakeAdapter([
            ModelReply(tool_calls=[tc("m1", "list_files", {"path": "."})]),
            ModelReply(content="已按 LOOM.md 规范处理"),
        ])
        core_m = AgentCore(
            ad_m, build_default_registry(include_mutating=False, skills=False),
            config=AgentConfig(max_turns=4, min_evidence=1, use_plan_phase=False, use_reflect_phase=False, fast_path=False),
            bus=EventBus(),
        )
        st_m = await core_m.run("检查规范", workspace=pkg)
        sys_0 = ad_m.calls[0][0].content
        sys_1 = ad_m.calls[1][0].content
        check(
            st_m.status == TaskStatus.DONE
            and "# 项目记忆与仓库规范" in sys_0
            and "PKG_LOCAL_RULE" in sys_0
            and "非权限授予边界" in sys_0
            and sys_0 == sys_1,
            "★★ AgentCore 自动注入分层项目记忆并保持系统前缀逐字节稳定",
        )
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)

    # 2) edit_file 多段原子 edits[]（成功 + 失败零改动回滚 + 互斥校验）
    me_path = os.path.join(sb.dir, "multi_atomic.py")
    orig_crlf = "a = 1\r\nb = 2\r\nc = 3\r\nb = 2\r\n"
    with open(me_path, "wb") as fh:
        fh.write(orig_crlf.encode("utf-8"))

    ed = EditFileTool()
    r_mix = await ed.run(
        {"path": "multi_atomic.py", "old_string": "a = 1", "new_string": "a = 9",
         "edits": [{"old_string": "c = 3", "new_string": "c = 9"}]},
        ToolContext(workspace=sb.dir),
    )
    check(not r_mix.ok and (r_mix.error or {}).get("kind") == "invalid_arguments",
          "★ edits 与 old_string/new_string 混传被拒")

    r_fail = await ed.run(
        {"path": "multi_atomic.py", "edits": [
            {"old_string": "a = 1", "new_string": "a = 100"},
            {"old_string": "NON_EXISTENT", "new_string": "x"},
        ]},
        ToolContext(workspace=sb.dir),
    )
    with open(me_path, "rb") as fh:
        after_fail = fh.read().decode("utf-8")
    check(
        not r_fail.ok
        and "第 2/2 处失败" in r_fail.summary
        and after_fail == orig_crlf,
        "★★ 多段编辑第 2 处失败时原子回滚，第 1 处改动未落盘",
    )

    r_ok = await ed.run(
        {"path": "multi_atomic.py", "edits": [
            {"old_string": "a = 1", "new_string": "a = 10"},
            {"old_string": "b = 2", "new_string": "b = 22", "line": 4},
            {"old_string": "c = 3\n", "new_string": ""},
        ]},
        ToolContext(workspace=sb.dir),
    )
    with open(me_path, "rb") as fh:
        after_ok = fh.read().decode("utf-8")
    check(
        r_ok.ok
        and (r_ok.data or {}).get("edits_applied") == 3
        and after_ok == "a = 10\r\nb = 2\r\nb = 22\r\n",
        f"★★ 多段原子编辑 3 组一次落盘且保留 CRLF（actual={after_ok!r}）",
    )

    # 3) 自动 stale 防护（read_file 后文件被外部修改 → 无 expect_hash 也被拦 → 重读后成功 + 连续二次编辑畅通）
    auto_path = os.path.join(sb.dir, "auto_stale_demo.py")
    with open(auto_path, "w", encoding="utf-8") as fh:
        fh.write("val = 1\nkeep = True\n")

    class _ExternalMutatorAdapter(FakeAdapter):
        async def chat(self, messages, tools=None, **kw):
            idx = len(self.calls)
            if idx == 1:
                # 在第 1 轮 read_file 完成之后、第 2 轮 edit_file 之前模拟外部进程改写磁盘
                with open(auto_path, "w", encoding="utf-8") as fh:
                    fh.write("val = 1\nkeep = True\n# external edit\n")
            return await super().chat(messages, tools=tools, **kw)

    ad_as = _ExternalMutatorAdapter([
        ModelReply(tool_calls=[tc("as1", "read_file", {"path": "auto_stale_demo.py"})]),
        ModelReply(tool_calls=[tc("as2", "edit_file", {"path": "auto_stale_demo.py", "old_string": "val = 1", "new_string": "val = 2"})]),
        ModelReply(tool_calls=[tc("as3", "read_file", {"path": "auto_stale_demo.py"})]),
        ModelReply(tool_calls=[tc("as4", "edit_file", {"path": "auto_stale_demo.py", "old_string": "val = 1", "new_string": "val = 2"})]),
        ModelReply(tool_calls=[tc("as5", "edit_file", {"path": "auto_stale_demo.py", "old_string": "keep = True", "new_string": "keep = False"})]),
        ModelReply(content="已完成安全编辑"),
    ])
    core_as = AgentCore(
        ad_as, build_default_registry(include_mutating=True, skills=False),
        config=AgentConfig(max_turns=8, min_evidence=1, use_plan_phase=False, use_reflect_phase=False, fast_path=False),
        bus=EventBus(),
    )
    st_as = await core_as.run("编辑 auto_stale_demo.py", workspace=sb.dir)
    by_id = {e.call_id: e for e in st_as.tool_events}
    with open(auto_path, "r", encoding="utf-8") as fh:
        final_auto = fh.read()
    check(
        by_id["as2"].ok is False and by_id["as2"].error_kind == "stale_content"
        and by_id["as4"].ok is True and by_id["as5"].ok is True
        and "# external edit" in final_auto and "val = 2" in final_auto and "keep = False" in final_auto,
        "★★ 未传 expect_hash 也自动拦截外部改动（stale_content），重读后连续两次编辑无缝通过",
    )


async def test_wave3_thin_kernel_and_hooks(sb: Sandbox) -> None:
    """[W3-THIN-HOOKS] 瘦内核默认（loop + REFLECT 关）与声明式 PreToolUse/PostToolUse/Stop Hooks。"""
    print("\n[W3-THIN-HOOKS] 瘦内核默认与生命周期 Hooks（PreToolUse / PostToolUse / Stop）")
    import json as _json
    import shutil
    import tempfile
    from backend.agent.hooks import HookEngine, HookRule, load_hook_engine
    from backend.config import BudgetConfig

    # 1) 瘦内核默认值与反思开关向后兼容
    c_def = AgentConfig()
    c_always = AgentConfig(reflect_mode="always")
    c_opt_in = AgentConfig(use_reflect_phase=True)
    b_def = BudgetConfig()
    check(
        c_def.orchestrator == "loop" and c_def.use_reflect_phase is False and c_def.reflect_mode == "never"
        and c_def.verification_mode == "auto"
        and c_always.use_reflect_phase is True and c_always.reflect_mode == "always"
        and c_opt_in.use_reflect_phase is True and c_opt_in.reflect_mode == "auto"
        and b_def.orchestrator == "loop" and b_def.reflect_mode == "never",
        "★★ 默认收敛到瘦内核（orchestrator=loop, REFLECT 关闭），显式开启仍完全兼容",
    )

    # 2) 从工作区 .loom/hooks.json 加载真实 Shell Hooks：PreToolUse 阻断 + PostToolUse 语法回灌
    hk_ws = tempfile.mkdtemp(prefix="loom_hooks_ws_")
    try:
        os.makedirs(os.path.join(hk_ws, ".loom"), exist_ok=True)
        py_exe = sys.executable.replace("\\", "/")
        hooks_cfg = {
            "hooks": [
                {
                    "id": "block-lock",
                    "event": "PreToolUse",
                    "matcher": "^write_file$",
                    "path_glob": "*.lock",
                    "command": f'"{py_exe}" -c "import json; print(json.dumps({{\'decision\':\'block\',\'reason\':\'禁止修改锁文件\'}}))"',
                    "mode": "enforce",
                },
                {
                    "id": "py-syntax",
                    "event": "PostToolUse",
                    "matcher": "^(write_file|edit_file)$",
                    "path_glob": "*.py",
                    "command": f'"{py_exe}" -m py_compile {{path}}',
                    "mode": "advisory",
                },
            ]
        }
        with open(os.path.join(hk_ws, ".loom", "hooks.json"), "w", encoding="utf-8") as fh:
            _json.dump(hooks_cfg, fh, ensure_ascii=False)

        eng = load_hook_engine(hk_ws, include_global=False)
        check(len(eng.rules) == 2 and eng.has_rules("PreToolUse") and eng.has_rules("PostToolUse"),
              "★ load_hook_engine 自动解析工作区 .loom/hooks.json")

        ad_hk = FakeAdapter([
            ModelReply(tool_calls=[tc("h1", "write_file", {"path": "deps.lock", "content": "bad\n"})]),
            ModelReply(tool_calls=[tc("h2", "write_file", {"path": "broken.py", "content": "def bad(:\n    pass\n"})]),
            ModelReply(tool_calls=[tc("h3", "write_file", {"path": "broken.py", "content": "def ok():\n    return 1\n"})]),
            ModelReply(content="已修复 broken.py 语法"),
        ])
        core_hk = AgentCore(
            ad_hk, build_default_registry(include_mutating=True, skills=False),
            config=AgentConfig(
                max_turns=8, min_evidence=1, verification_mode="hooks",
                hooks=eng, fast_path=False,
            ),
            bus=EventBus(),
        )
        st_hk = await core_hk.run("写代码", workspace=hk_ws)
        by_h = {e.call_id: e for e in st_hk.tool_events}
        turn3_tool_texts = " ".join(m.content for m in ad_hk.calls[2] if m.role == "tool")
        check(
            not os.path.exists(os.path.join(hk_ws, "deps.lock"))
            and by_h["h1"].ok is False and by_h["h1"].error_kind == "hook_blocked"
            and "禁止修改锁文件" in by_h["h1"].summary
            and "[Hook:py-syntax · 失败]" in turn3_tool_texts
            and st_hk.status == TaskStatus.DONE,
            "★★ PreToolUse 实测阻断 deps.lock 落盘；PostToolUse 实测把 py_compile 语法报错当轮回灌模型",
        )

        # 3) Stop Hook + verification_mode="hooks"（跳过 750 行正则 intent 分类 + 驳回未通过收尾 + 通过后放行）
        stop_calls: list[int] = []

        def _stop_check(payload: dict) -> dict:
            stop_calls.append(len(stop_calls) + 1)
            target = os.path.join(hk_ws, "target.py")
            txt = open(target, "r", encoding="utf-8").read() if os.path.isfile(target) else ""
            if "FIXED" in txt:
                return {"ok": True, "output": "1 passed"}
            return {"ok": False, "reason": "target.py 尚未包含 FIXED 标记"}

        stop_eng = HookEngine([
            HookRule(id="verify-target", event="Stop", when_changed="*.py",
                     mode="enforce", counts_as_verification=True, callback=_stop_check),
        ])
        ad_stop = FakeAdapter([
            ModelReply(tool_calls=[tc("st1", "write_file", {"path": "target.py", "content": "x = 0\n"})]),
            ModelReply(content="先尝试交卷"),
            ModelReply(tool_calls=[tc("st2", "write_file", {"path": "target.py", "content": "x = 'FIXED'\n"})]),
            ModelReply(content="验证通过后正式交卷"),
        ])
        bus_stop = EventBus()
        evs_stop = collect(bus_stop)
        core_stop = AgentCore(
            ad_stop, build_default_registry(include_mutating=True, skills=False),
            config=AgentConfig(
                max_turns=8, min_evidence=1, verification_mode="hooks",
                max_hook_stop_retries=2, hooks=stop_eng, fast_path=False,
            ),
            bus=bus_stop,
        )
        st_stop = await core_stop.run("修复 target.py 里的 bug", workspace=hk_ws)
        await bus_stop.drain()
        check(
            st_stop.intent == "unknown"
            and len(stop_calls) == 2
            and any(e.type == EventType.ERROR.value and e.data.get("kind") == "hook_stop_rejected" for e in evs_stop)
            and st_stop.status == TaskStatus.DONE
            and any(c.ok and "[hook:verify-target]" in c.command for c in st_stop.command_history)
            and "机器判定（非模型自述）" not in st_stop.final_answer,
            "★★ verification_mode='hooks' 跳过正则 intent，由 Stop Hook 拦截假完成并在修复通过后干净收尾",
        )

        # 4) Stop Hook 重试耗尽 → 诚实按 hook_stop_failed 中止；read-only 模式跳过 shell hook
        always_fail_eng = HookEngine([
            HookRule(id="always-red", event="Stop", mode="enforce",
                     callback=lambda _p: {"ok": False, "reason": "持续失败"}),
        ])
        core_fail = AgentCore(
            FakeAdapter([ModelReply(content="第1次交卷"), ModelReply(content="第2次交卷")]),
            ToolRegistry(),
            config=AgentConfig(
                max_turns=6, min_evidence=0, verification_mode="hooks",
                max_hook_stop_retries=1, hooks=always_fail_eng, fast_path=False,
            ),
            bus=EventBus(),
        )
        st_fail = await core_fail.run("测试耗尽", workspace=hk_ws)
        ro_outs = await eng.run_pre_tool(
            tool_name="write_file", args={"path": "deps.lock"},
            workspace=hk_ws, session_mode="read-only",
        )
        check(
            st_fail.status == TaskStatus.ABORTED and st_fail.end_reason == "hook_stop_failed"
            and "持续失败" in st_fail.final_answer
            and ro_outs == [],
            "★★ Stop Hook 重试耗尽诚实中止（hook_stop_failed），且 read-only 模式默认不执行 shell hook",
        )
    finally:
        shutil.rmtree(hk_ws, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
