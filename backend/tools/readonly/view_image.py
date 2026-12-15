"""
view_image —— 只读查看工作区内的本地图片，并作为多模态上下文传给主模型。

★ 适用场景：
  · 主模型支持直接看图（main_vision=True）时，模型可主动查看工作区内的
    PNG / JPG / WEBP / GIF / BMP 图片（如截图、设计稿、渲染图、报错截屏）；
  · 复用 Loom 的引用式图片协议（ImageRef + ContextBuilder.offload_images），
    不在工具结果/落库事件里塞进数 MB 的 base64 字符串。

★ 安全边界：
  · 纯只读（RiskLevel.READ），在 read-only 模式下同样可用；
  · 路径经过 resolve_in_workspace（realpath 前缀校验 + 符号链接防逃逸）；
  · 仅允许常见图片扩展名，限制单文件最大体积（20 MB）。
"""

from __future__ import annotations

import os
from typing import Any

from ..base import ErrorKind, Tool, ToolContext, ToolResult, timed
from ..path_safety import PathViolation, resolve_in_workspace
from ...agent.state import RiskLevel

MAX_IMAGE_BYTES = 20 * 1024 * 1024

ALLOWED_IMAGE_MIMES: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".bmp": "image/bmp",
}


def _probe_image_size(path: str, ext: str) -> tuple[int, int]:
    """尽力读取图片像素尺寸（标准库 PNG IHDR 优先，可选 Pillow 兜底）。"""
    try:
        if ext == ".png":
            with open(path, "rb") as fh:
                head = fh.read(24)
            if len(head) >= 24 and head[:8] == b"\x89PNG\r\n\x1a\n" and head[12:16] == b"IHDR":
                return (
                    int.from_bytes(head[16:20], "big"),
                    int.from_bytes(head[20:24], "big"),
                )
    except OSError:
        return 0, 0

    try:
        from PIL import Image

        with Image.open(path) as im:
            return int(im.width), int(im.height)
    except Exception:  # noqa: BLE001 —— Pillow 不可用或非标准图时静默跳过
        return 0, 0


class ViewImageTool(Tool):
    name = "view_image"
    description = (
        "只读查看工作区内的本地图片（PNG/JPG/WEBP/GIF/BMP），把图片加载进当前对话上下文。"
        "适合检查工作区里已有的截图、渲染图、设计图或报错图片（无需再经过 vision_look 中转）。"
        "若是文本/代码文件，请用 read_file。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "工作区内图片路径（相对工作区或工作区内的绝对路径）。",
            },
            "label": {
                "type": "string",
                "description": "可选：图片简短标签说明，用于上下文标记。",
            },
        },
        "required": ["path"],
    }
    risk = RiskLevel.READ

    def validate_args(self, args: dict[str, Any]) -> str:
        err = super().validate_args(args)
        if err:
            return err
        if not str((args or {}).get("path") or "").strip():
            return "path 不能为空"
        return ""

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        with timed() as t:
            workspace = getattr(ctx, "workspace", "") or os.getcwd()
            raw_path = str((args or {}).get("path") or "").strip()

            try:
                resolved = resolve_in_workspace(workspace, raw_path)
            except PathViolation as exc:
                return ToolResult.failure(
                    self.name,
                    ErrorKind.PERMISSION_DENIED,
                    str(exc),
                    hint="图片路径必须位于当前工作区内；如在工作区外，请先将其放入工作区。",
                    duration_ms=t.ms,
                )

            if not os.path.isfile(resolved.absolute):
                return ToolResult.failure(
                    self.name,
                    ErrorKind.NOT_FOUND,
                    f"图片文件不存在：{raw_path}",
                    hint="用 list_files 确认文件名和路径是否正确。",
                    duration_ms=t.ms,
                )

            ext = os.path.splitext(resolved.absolute)[1].lower()
            mime = ALLOWED_IMAGE_MIMES.get(ext)
            if not mime:
                supported = ", ".join(sorted(ALLOWED_IMAGE_MIMES))
                return ToolResult.failure(
                    self.name,
                    ErrorKind.INVALID_ARGUMENTS,
                    f"不支持的图片格式「{ext or '(无扩展名)'}」；仅支持 {supported}",
                    hint="如果是文本或代码文件，请改用 read_file。",
                    duration_ms=t.ms,
                )

            try:
                size = os.path.getsize(resolved.absolute)
            except OSError as exc:
                return ToolResult.failure(
                    self.name,
                    ErrorKind.EXECUTION_ERROR,
                    f"读取图片大小失败：{type(exc).__name__}",
                    duration_ms=t.ms,
                )

            if size <= 0:
                return ToolResult.failure(
                    self.name,
                    ErrorKind.INVALID_ARGUMENTS,
                    f"图片文件为空（0 字节）：{resolved.relative or raw_path}",
                    duration_ms=t.ms,
                )

            if size > MAX_IMAGE_BYTES:
                return ToolResult.failure(
                    self.name,
                    ErrorKind.TOO_LARGE,
                    f"图片过大（{size} 字节 > 上限 {MAX_IMAGE_BYTES} 字节）",
                    hint="请先压缩或裁剪图片后再查看。",
                    duration_ms=t.ms,
                )

            width, height = _probe_image_size(resolved.absolute, ext)
            rel_display = resolved.relative or resolved.absolute
            custom_label = str((args or {}).get("label") or "").strip()
            base_label = custom_label or f"图片 {rel_display}"
            label = f"{base_label}（{width}×{height}）" if width and height else base_label

            size_kb = max(1, size // 1024) if size else 0
            dim = f"，{width}×{height}" if width and height else ""
            summary = f"已加载图片：{rel_display}（{mime}，{size_kb} KB{dim}），绝对路径 {resolved.absolute}"

            return ToolResult.success(
                self.name,
                summary,
                data={
                    "path": resolved.absolute,
                    "relative": resolved.relative,
                    "mime": mime,
                    "bytes": size,
                    "width": width,
                    "height": height,
                    "label": label,
                },
                duration_ms=t.ms,
                images=[
                    {
                        "path": resolved.absolute,
                        "mime": mime,
                        "bytes": size,
                        "label": label,
                    }
                ],
            )


def make() -> Tool:
    return ViewImageTool()
