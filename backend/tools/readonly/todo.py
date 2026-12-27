"""持久任务清单与关键进展笔记工具（update_todo）。

★ 为什么是内部状态工具而不是在工作区写 PROGRESS.md：
  1. 不污染用户的代码仓库或 CAD 盲测工作区（read-only 会话也能用，不触发范围审计噪音）；
  2. 直接写入 TaskState 并由 ContextBuilder 固定锚定在尾部 + ContextCompactor 保留进状态块，
     即使长任务经过多轮上下文压缩或断点恢复，关键目标、子步骤与已验证约束也绝不丢失。
"""

from __future__ import annotations

from typing import Any

from ...agent.state import RiskLevel, VALID_TODO_STATUSES
from ..base import ErrorKind, Tool, ToolContext, ToolResult


class UpdateTodoTool(Tool):
    name = "update_todo"
    description = (
        "更新并持久化当前长任务的显式工作清单（todos）或追加一条已验证的关键进展/参数笔记（note）。"
        "信息会保留在任务状态与上下文锚点中，不受上下文压缩或长对话历史裁剪影响；"
        "只在复杂多步任务中用于跟踪进度和记录关键结论，简单一问一答不要调用。"
    )
    risk = RiskLevel.READ
    concurrency_safe = False  # 直接改写 TaskState.todos/progress_notes，保持顺序确定性
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            "todos": {
                "type": "array",
                "description": (
                    "完整替换当前的任务清单（每项含 content 与 status）。"
                    f"status 必须是 {' / '.join(VALID_TODO_STATUSES)}。"
                ),
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string", "description": "可选短编号，如 t1 / step1"},
                        "content": {"type": "string", "description": "具体可执行的子任务描述"},
                        "status": {
                            "type": "string",
                            "enum": list(VALID_TODO_STATUSES),
                            "description": "当前状态：pending / in_progress / done / blocked",
                        },
                        "note": {"type": "string", "description": "可选补充：产物路径、实测值或阻塞原因"},
                    },
                    "required": ["content", "status"],
                },
            },
            "note": {
                "type": "string",
                "description": "追加一条简洁的关键进展笔记（如已验证参数、几何/接口结论或待避开的坑）",
            },
            "clear_notes": {
                "type": "boolean",
                "description": "是否在追加前清空已有进展笔记（默认 false）",
            },
        },
        "required": [],
    }

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        state = getattr(ctx, "task_state", None)
        if state is None:
            return ToolResult.failure(
                self.name,
                ErrorKind.EXECUTION_ERROR,
                "当前执行上下文未挂载 task_state，无法更新持久任务清单",
                retryable=False,
            )

        todos_arg = args.get("todos")
        note_arg = args.get("note")
        clear_notes = bool(args.get("clear_notes", False))

        if todos_arg is None and (note_arg is None or not str(note_arg).strip()) and not clear_notes:
            return ToolResult.failure(
                self.name,
                ErrorKind.INVALID_ARGUMENTS,
                "至少需要提供 todos、note 或 clear_notes=true 之一",
                hint="示例：{\"todos\": [{\"id\": \"t1\", \"content\": \"读图确认参数\", \"status\": \"done\"}], \"note\": \"基准面使用前视基准面\"}",
            )

        if todos_arg is not None:
            if not isinstance(todos_arg, list):
                return ToolResult.failure(
                    self.name,
                    ErrorKind.INVALID_ARGUMENTS,
                    f"todos 必须是数组，收到 {type(todos_arg).__name__}",
                )
            for idx, item in enumerate(todos_arg, 1):
                if not isinstance(item, dict):
                    return ToolResult.failure(
                        self.name,
                        ErrorKind.INVALID_ARGUMENTS,
                        f"todos[{idx - 1}] 必须是对象",
                    )
                if not str(item.get("content") or "").strip():
                    return ToolResult.failure(
                        self.name,
                        ErrorKind.INVALID_ARGUMENTS,
                        f"todos[{idx - 1}] 缺少非空 content",
                    )
                st = str(item.get("status") or "").strip().lower()
                if st not in VALID_TODO_STATUSES:
                    return ToolResult.failure(
                        self.name,
                        ErrorKind.INVALID_ARGUMENTS,
                        f"todos[{idx - 1}].status={st!r} 非法，必须是 {VALID_TODO_STATUSES} 之一",
                    )
            state.set_todos(todos_arg)

        if clear_notes:
            state.progress_notes.clear()
        if note_arg is not None and str(note_arg).strip():
            state.append_progress_note(str(note_arg))

        done_cnt = sum(1 for t in state.todos if t.status == "done")
        in_prog = [t.content for t in state.todos if t.status == "in_progress"]
        parts: list[str] = []
        if state.todos:
            cur_hint = f"（进行中：{in_prog[0][:30]}）" if in_prog else ""
            parts.append(f"清单 {done_cnt}/{len(state.todos)} 完成{cur_hint}")
        if state.progress_notes:
            parts.append(f"进展笔记 {len(state.progress_notes)} 条")
        elif clear_notes:
            parts.append("进展笔记已清空")

        summary = "已更新持久进度锚点：" + ("；".join(parts) if parts else "无内容")
        return ToolResult.success(
            self.name,
            summary,
            data={
                "todos": [t.to_dict() for t in state.todos],
                "progress_notes": list(state.progress_notes),
            },
        )


def make() -> UpdateTodoTool:
    return UpdateTodoTool()
