"""
FastAPI 应用

★ 职责边界
────────────────────────────────────────────────────────────────
  这一层**只做协议转换**：HTTP / JSON / SSE ↔ Python 对象。
  不含任何 Agent 逻辑、不判断权限、不碰工具。

★ SSE 的两层 id（复习）
────────────────────────────────────────────────────────────────
  `id:` 行        → hub 的全局递增号，浏览器重连时自动放进 Last-Event-ID
  `data.event.seq` → 任务内序号，前端用它排序 / 去重
  两者都要给，职责不同。

★ 慢客户端
────────────────────────────────────────────────────────────────
  每个订阅者独立队列（`Subscriber`），发布方用 `put_nowait` —— **永不阻塞 Agent**。
  队列满了丢最旧的、保留最新的，并置 `need_gap`；
  生成器下一轮先推 `stream.gap`，明确告诉客户端"中间丢了"。绝不静默。
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import time
import uuid
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

from fastapi import Body, FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from ..config import LOOM_PHASE, LOOM_VERSION
from .archive import EventArchive
from .hub import EventHub
from .llm_settings import LlmSettingsError
from .scheduler import TaskScheduler
from .store import StoreError, TaskStore

log = logging.getLogger("loom.server.app")

SSE_KEEPALIVE_S = 15.0

# ★ 显式全匹配锚定本机/Tauri Origin（P2 §4.3）：防局部正则匹配回归（如 localhost.evil.com）
LOCAL_ORIGIN_REGEX = (
    r"^(https?://(localhost|127\.0\.0\.1|tauri\.localhost)(:\d+)?"
    r"|tauri://localhost)$"
)


# --------------------------------------------------------------------------- #
# 请求体
# --------------------------------------------------------------------------- #
class CreateSessionBody(BaseModel):
    title: str = ""
    workspace: str = ""


class UpdateSessionBody(BaseModel):
    """PATCH /api/sessions/{id}：只允许改标题，以及**还没有任务时**改工作目录。"""

    title: str | None = None
    workspace: str | None = None


class CreateTaskBody(BaseModel):
    goal: str = Field(min_length=1)
    session_id: str
    workspace: str = ""
    # 改动范围声明（可选，相对工作区）。默认只允许整个工作区、不禁任何路径。
    # forbidden 里的路径会在 Policy 层直接拦下；allowed 只在事后审计里标记。
    allowed_paths: list[str] = Field(default_factory=list)
    forbidden_paths: list[str] = Field(default_factory=list)
    # 步骤 6：权限模式（read-only / workspace-write / full-access / desktop）
    # desktop = 可操控桌面模式（完整权限 + 桌面工具 + 桌面操作协议）
    # 空 = 默认 workspace-write；非法值在 core.run 里抛 ValueError → 任务 failed
    mode: str = ""
    # 对比表 #21：联网搜索开关。True = 该任务允许 Agent 调用 web_search 工具；
    # False（默认）= 注册表里不注册 web_search，模型看不到、也调不到（服务端真强制）。
    web_search: bool = False
    # ★ 2026-12-13：本任务用哪个模型。空 = 用当前全局配置（/api/settings/llm 或 .env）。
    #   非空 = 前端在输入框右下角选的那个模型，会顶到该供应商候选列表第一位。
    model: str = ""


class BranchTaskBody(BaseModel):
    """从旧任务的某个消息边界派生新任务（#57 P1）。"""

    source_task_id: str
    from_seq: int = Field(ge=1, description="从源任务的第几条消息开始截断（含）")
    session_id: str
    goal: str = Field(min_length=1)
    workspace: str = ""
    label: str = ""
    allowed_paths: list[str] = Field(default_factory=list)
    forbidden_paths: list[str] = Field(default_factory=list)
    mode: str = ""
    web_search: bool = False
    # P3：是否调模型总结被放弃的路径。false = 更快，但不带经验过去
    with_summary: bool = True
    # ★ 2026-12-13：空 = 沿用源任务的模型
    model: str = ""


class DeleteSessionBody(BaseModel):
    """删除会话的请求体。

    ★ `confirm` 不是可选项：删除不可逆，强制调用方把会话标题回显一遍，
      挡掉"脚本写错 id 一把清空"这类事故。
    """

    with_artifacts: bool = False
    confirm: str = ""


class ApprovalBody(BaseModel):
    task_id: str
    decision: str = Field(pattern="^(approved|rejected)$")
    reason: str = ""


class SteerTaskBody(BaseModel):
    """`POST /api/tasks/{task_id}/steer`：运行中插话纠偏请求体。"""

    message: str = ""
    text: str = ""


class LlmSettingsBody(BaseModel):
    """`PUT /api/settings/llm` 的请求体。

    ★ 必须定义在模块层：`from __future__ import annotations` 会把函数内的
      注解变成字符串，FastAPI 拿不到真实类型，就会把 body 当成查询参数，
      前端收到的会是 422 "query.body required"。
    """

    provider: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    model: str | None = None
    # 单独一个开关而不是"传空字符串清空"：前端密码框里空值 = 没改，
    # 否则每次只改模型都会把 key 抹掉。
    clear_api_key: bool = False
    main_vision: bool | None = None
    context_window: int | None = None


# --------------------------------------------------------------------------- #
# SSE 帧
# --------------------------------------------------------------------------- #
def _norm_ws(raw: str | None) -> str:
    """
    比较"两个工作目录是不是同一个"用的规范化键。

    ★ 只处理分隔符 / 尾部分隔符 / 大小写 —— **不解析符号链接、不要求目录存在**。
      这里判的是"两次请求指的是不是同一个目录"，不是安全边界；
      真正的路径安全在 `tools/path_safety.resolve_in_workspace`。
    """
    s = (raw or "").strip().replace("/", "\\")
    if len(s) > 3:          # 保留 `C:\` 这种盘符根
        s = s.rstrip("\\")
    return s.lower()


def sse_frame(event_type: str, data: dict[str, Any], *, eid: int | None = None) -> str:
    """
    拼一个 SSE 帧。

    `eid=None` 时不写 `id:` 行 —— 用于 stream.gap 这类控制帧，
    避免污染浏览器的 Last-Event-ID（否则重连会从 gap 帧的位置开始补发）。
    """
    payload = json.dumps(data, ensure_ascii=False, default=str)
    head = f"id: {eid}\n" if eid is not None else ""
    return f"{head}event: {event_type}\ndata: {payload}\n\n"


# --------------------------------------------------------------------------- #
# 应用工厂
# --------------------------------------------------------------------------- #
def _sandbox_info(sandbox: Any) -> dict[str, Any] | None:
    """
    沙箱状态（给 /api/health 用）。

    用鸭子类型而不是 import SandboxManager：这一层只做协议转换，
    不该依赖具体实现。没装配沙箱时返回 None。
    """
    if sandbox is None:
        return None
    status = sandbox.cached_status() if hasattr(sandbox, "cached_status") else None
    return status.to_dict() if status is not None else None


def create_app(
    *,
    store: TaskStore,
    hub: EventHub,
    scheduler: TaskScheduler,
    provider: str = "",
    model: str = "",
    sandbox: Any = None,
    rag: dict[str, Any] | None = None,
    mcp: dict[str, Any] | None = None,
    mcp_manager: Any = None,
    workflow_store: Any = None,
    workflow_info: dict[str, Any] | None = None,
    web_search: dict[str, Any] | None = None,
    skills: dict[str, Any] | None = None,
    skills_cfg: Any = None,
    archive: EventArchive | None = None,
    retention_days: int = 0,
    history: Any = None,
    llm_settings: Any = None,
    api_token: str = "",
) -> FastAPI:
    """
    ★ `archive` / `retention_days`（对比表 #49）：
      传了就把事件流落盘能力接上 —— lifespan 里启动后台刷盘、退出前 flush；
      `/api/tasks/{id}/events` 改成"内存优先、磁盘兜底"。
      传 None 时行为完全回到改造前（自检里就有这么用的用例）。

    ★ `llm_settings`（2026-12-13）：
      传了 = 支持在界面上改「供应商 / base_url / API Key / 模型」，
      `/api/settings/llm` 可用、health 报的是**当前**配置；
      传 None = 只读 `.env`，`/api/settings/llm` 明确返回 501。
    """
    # 保留期在闭包里先落成局部值：下面的 prune 接口参数会遮蔽同名变量
    default_retention = int(retention_days or 0)

    @asynccontextmanager
    async def _lifespan(_app: FastAPI):
        # ★ 必须在这里 start：后台刷盘 task 要绑在**真正 serving 的那个 loop** 上。
        #   在 __main__ 里 asyncio.create_task 出来的 task，uvicorn 一换 loop 就废了。
        if archive is not None:
            await archive.start()
        try:
            yield
        finally:
            if archive is not None:
                # 正常退出路径：把队列里剩下的写完（kill -9 除外，见 archive.py）
                try:
                    await archive.stop()
                except Exception:  # noqa: BLE001 —— 退出阶段别再抛
                    log.exception("事件归档停止失败")

    app = FastAPI(title="Loom Agent Server", version="0.1.0", lifespan=_lifespan)

    # 前端从 Vite 的 5173 访问 8765，需要 CORS。
    # ★ 只放开本机来源 —— 这是本机 Agent，不该让任意网页调用。
    #
    # ★ 为什么要带 tauri.localhost（2026-11-11 补）：
    #   打包成桌面应用后，WebView 的 origin **不再是 localhost:5173**，而是
    #   Tauri 自定义协议域 —— Windows 上是 `http://tauri.localhost`
    #   （开了 `app.useHttpsScheme` 则是 https；v1 时代还有 `tauri://localhost`）。
    #   少了这一条，`tauri dev` 一切正常（origin 是 5173），但**一打包就连不上后端**：
    #   所有 /api 请求和 SSE 都会被 Chromium 当跨域拦掉，界面表现为"后端未启动"。
    #
    # ★ 这为什么没放宽安全边界：浏览器里网页**无法伪造** Origin 头，
    #   恶意站点仍然是 `https://evil.com` → 照旧被拒。能发出 `tauri.localhost`
    #   的只有本机的 Tauri 应用，而本机进程本来就能直连 127.0.0.1:8765。
    # ---- 本机访问令牌校验（P2 §4.3）-------------------------------------
    # ★ 必须**先于** CORSMiddleware 注册（Starlette 后注册的在最外层）：
    #   这样 401 响应对合法本机 Origin 依然携带 Access-Control-Allow-Origin，
    #   前端能收到明确的 401 而不是被浏览器拦截成无详情的网络错误。
    expected_token = (api_token or "").strip()
    if expected_token:
        @app.middleware("http")
        async def _require_api_token(request: Request, call_next):  # noqa: ANN001
            if request.method == "OPTIONS" or not request.url.path.startswith("/api/"):
                return await call_next(request)
            auth = request.headers.get("authorization") or ""
            provided = ""
            if len(auth) >= 7 and auth[:7].lower() == "bearer ":
                provided = auth[7:].strip()
            if not provided or not hmac.compare_digest(provided, expected_token):
                return JSONResponse(
                    status_code=401,
                    content={"detail": "未授权：缺少或无效的本机访问令牌"},
                )
            return await call_next(request)

    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=LOCAL_ORIGIN_REGEX,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["*"],
    )

    app.state.store = store
    app.state.hub = hub
    app.state.scheduler = scheduler

    # ===================================================================== #
    # 健康检查
    # ===================================================================== #
    def _llm_now() -> dict[str, Any]:
        """当前生效的模型配置（永不包含 API Key 明文）。"""
        if llm_settings is None:
            return {}
        try:
            return llm_settings.describe()
        except Exception:  # noqa: BLE001 —— health 不能因为读配置失败而整体挂掉
            log.exception("读取当前模型配置失败")
            return {}

    def _mcp_now() -> dict[str, Any] | None:
        if mcp_manager is None:
            return mcp
        try:
            return {**mcp_manager.status(), "enabled": True}
        except Exception:  # noqa: BLE001
            log.exception("读取 MCP 运行状态失败")
            return mcp

    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        """
        前端启动时先打这个：
          200 → 真实模式
          失败 → 演示模式（前端保留 mock 并提示"后端未启动"）
        """
        return {
            "ok": True,
            "version": LOOM_VERSION,
            # 开发阶段标识（与 backend/config.py 同源；前端仅作展示，不做分支判断）
            "phase": LOOM_PHASE,
            # ★ 2026-12-13：界面上能改模型了，health 必须报**此刻**的配置，
            #   否则前端一刷新就退回 .env 里的旧模型，看起来像"设置没保存"。
            "provider": (_llm_now().get("provider") or provider),
            "model": (_llm_now().get("model") or model),
            "main_vision": bool(_llm_now().get("main_vision", False)),
            "time": time.time(),
            "scheduler": scheduler.stats(),
            "hub": hub.stats(),
            # 命令沙箱状态：available=false 时 run_command 会被明确拒绝
            # （不会降级到宿主机执行）。null 表示当前进程没有装配沙箱。
            "sandbox": _sandbox_info(sandbox),
            # M3：项目知识检索（enabled/available/db/method）—— 前端据此提示"检索不可用"
            "rag": rag,
            # M4.1：MCP Server 状态（id/state/tools/error）—— 优先实时读取 mcp_manager，不含 env 值
            "mcp": _mcp_now(),
            # M6：异步工作流（enabled / 恢复摘要）
            "workflow": workflow_info or {"enabled": False},
            # 对比表 #21：联网搜索（enabled=总开关 / available=真的能搜）。
            # 前端据此决定"联网搜索"开关是否可点 —— 不能让用户勾了却什么都搜不到。
            "web_search": web_search or {"enabled": False, "available": False},
            # 对比表 #24：技能。count 只算**全局层**（用户级/自定义/内置），
            # 项目级 `.loom/skills` 是每个工作区自己的，随任务加载、不在这里汇总。
            "skills": skills or {"enabled": False},
            # 对比表 #49：事件落盘。written/failed/pending 让"有没有在正常落盘"
            # 一眼可见 —— 写失败必须能看出来，不能默默少一半历史。
            "events": {
                **(archive.stats() if archive is not None else {"enabled": False}),
                "retention_days": retention_days,
            },
            # #51：会话投影。count 让"投影表有没有在维护"一眼可见。
            "projections": {
                "count": await store.projections_count(),
            },
        }

    # ===================================================================== #
    # 模型配置（2026-12-13）
    #
    # 为什么放在服务端而不是前端 localStorage：
    #   API Key 是要真正拿去发请求的，只有后端拿着才有用；而且前端永远拿不到
    #   明文（只回 api_key_set 布尔）—— 把 key 存浏览器里既没用又更容易漏。
    #   代价是配置随进程走：重启回到 .env。这对"把 Loom 发给别人、让他们填
    #   自己的 key"正好够用，也不需要往磁盘写密钥。
    # ===================================================================== #
    @app.get("/api/settings/llm")
    async def get_llm_settings() -> dict[str, Any]:
        """当前模型配置 + 可选供应商目录（含各自预设模型列表；本地网关自动探测 /v1/models）。"""
        if llm_settings is None:
            raise HTTPException(501, "本服务未启用运行时模型配置（只读 .env）")
        await asyncio.to_thread(llm_settings.refresh_local_models)
        return llm_settings.public()

    @app.put("/api/settings/llm")
    async def update_llm_settings(body: LlmSettingsBody) -> dict[str, Any]:
        """
        改供应商 / base_url / key / 模型。

        ★ 立刻生效：下一次 `createTask` 建 adapter 时就会用新配置
          （scheduler._adapter_for），不用重启服务。
        ★ 正在跑的任务不受影响：它们的 adapter 在启动时已经拿到手了，
          中途换 key 不应该让一个跑了半小时的任务半路换脑子。
        """
        if llm_settings is None:
            raise HTTPException(501, "本服务未启用运行时模型配置（只读 .env）")
        try:
            llm_settings.update(
                provider=body.provider,
                base_url=body.base_url,
                api_key=body.api_key,
                model=body.model,
                clear_api_key=body.clear_api_key,
                main_vision=body.main_vision,
                context_window=body.context_window,
            )
        except LlmSettingsError as exc:
            # 400 + 结构化 detail：前端要把"哪个字段错了"标在对应输入框上，
            # 不能只弹一句"保存失败"。
            raise HTTPException(400, detail=exc.to_dict()) from exc
        return llm_settings.public()

    @app.post("/api/settings/llm/reset")
    async def reset_llm_settings() -> dict[str, Any]:
        """恢复成启动时 `.env` 里的那份配置。"""
        if llm_settings is None:
            raise HTTPException(501, "本服务未启用运行时模型配置（只读 .env）")
        llm_settings.reset()
        return llm_settings.public()

    # ===================================================================== #
    # MCP 状态与故障按需重启（P3 §5.2）
    # ===================================================================== #
    @app.get("/api/mcp")
    async def get_mcp_status() -> dict[str, Any]:
        """实时查看 MCP Server 连接状态与暴露工具列表。"""
        return _mcp_now() or {"enabled": False, "servers": [], "tools": 0}

    @app.post("/api/mcp/{server_id}/restart")
    async def restart_mcp_server(server_id: str) -> dict[str, Any]:
        """按 server_id 显式重启 MCP Server，重新发现工具并刷新调度器注册表。"""
        if mcp_manager is None:
            raise HTTPException(503, "MCP 未启用或未装配")
        servers_cfg = getattr(getattr(mcp_manager, "config", None), "servers", None) or []
        if not any(getattr(s, "server_id", "") == server_id for s in servers_cfg):
            raise HTTPException(404, f"未知 MCP Server：{server_id}")

        await mcp_manager.restart(server_id)
        reg_report = (
            scheduler.refresh_mcp_tools(mcp_manager, server_id=server_id)
            if hasattr(scheduler, "refresh_mcp_tools")
            else {"registered": []}
        )
        live = _mcp_now() or {"enabled": True, "servers": [], "tools": 0}
        srv = next(
            (s for s in (live.get("servers") or []) if s.get("id") == server_id),
            {"id": server_id, "state": "unknown", "tools": [], "error": ""},
        )
        return {
            "ok": srv.get("state") == "ready",
            "server": srv,
            "registered": reg_report.get("registered", []),
            "mcp": live,
        }

    # ===================================================================== #
    # 技能目录（/api/skills · 前端斜杠 `/` 菜单与按工作区刷新用）
    # ===================================================================== #
    @app.get("/api/skills")
    async def list_skills(workspace: str = Query(default="")) -> dict[str, Any]:
        """按工作区实时扫描可用技能，供前端 `/` 斜杠选择器与诊断面板使用。"""
        if skills_cfg is not None and not getattr(skills_cfg, "enabled", True):
            return {
                "enabled": False,
                "workspace": workspace,
                "skills": [],
                "roots": [],
                "skipped": [],
            }
        from ..skills import SkillLibrary

        lib = SkillLibrary.from_config(skills_cfg, workspace=workspace)
        items = [
            {
                "name": s.name,
                "description": s.description,
                "source": s.source,
                "root": s.root,
                "chars": s.chars,
                "files_count": len(s.files),
            }
            for s in sorted(lib.skills.values(), key=lambda x: x.name.lower())
        ]
        return {
            "enabled": True,
            "workspace": workspace,
            "skills": items,
            "roots": [{"path": r.path, "label": r.label} for r in lib.roots],
            "skipped": list(lib.skipped),
        }

    # ===================================================================== #
    # Session
    # ===================================================================== #
    @app.get("/api/sessions")
    async def list_sessions() -> dict[str, Any]:
        rows = await store.list_sessions()
        return {"sessions": rows}

    @app.post("/api/sessions")
    async def create_session(body: CreateSessionBody) -> dict[str, Any]:
        now = time.time()
        # ★ 会话身份必须独立生成。
        #   旧实现是 `s_{毫秒}_{会话数}`：两个请求落在同一毫秒、且都读到同样的
        #   会话数时，会算出**同一个 id**；upsert 的 ON CONFLICT 会把先建的那个
        #   会话的标题/工作目录覆盖掉 —— 这就是"会话串线"的一个入口。
        sid = f"s_{uuid.uuid4().hex[:12]}"
        row = {
            "session_id": sid,
            "title": body.title or "新建会话",
            "workspace": body.workspace,
            "created_at": now,
            "updated_at": now,
        }
        await store.upsert_session(row)
        return row

    @app.patch("/api/sessions/{session_id}")
    async def update_session(session_id: str, body: UpdateSessionBody) -> dict[str, Any]:
        """
        改会话的标题 / 工作目录。

        ★ 工作目录只有在**该会话还没有任何任务**时才允许改。
          理由：会话归属是历史事实。允许事后改挂目录，就会让同一个会话里
          混着两个项目的内容（真实踩过的坑），而历史任务无法判断该信哪个目录。
          要换目录 → 新建会话。
        """
        sess = await store.get_session(session_id)
        if sess is None:
            raise HTTPException(404, f"会话不存在：{session_id}")

        new_ws = sess["workspace"]
        if body.workspace is not None and _norm_ws(body.workspace) != _norm_ws(sess["workspace"]):
            n = await store.count_tasks(session_id)
            if n > 0:
                raise HTTPException(
                    409,
                    detail={
                        "accepted": False,
                        "reason": "session_has_tasks",
                        "note": (
                            f"该会话已有 {n} 个任务，工作目录固定为 {sess['workspace'] or '（未设置）'}，"
                            "不能再改。要换目录请新建会话。"
                        ),
                        "session_workspace": sess["workspace"],
                    },
                )
            new_ws = body.workspace

        row = {
            **sess,
            "title": sess["title"] if body.title is None else body.title,
            "workspace": new_ws,
            "updated_at": time.time(),
        }
        await store.upsert_session(row)
        return row

    # ------------------------------------------------------------------ #
    # 删除会话（两级：仅会话 / 连产物一起）
    # ------------------------------------------------------------------ #
    @app.get("/api/sessions/{session_id}/delete-preview")
    async def session_delete_preview(session_id: str) -> dict[str, Any]:
        """
        删除预案（只读）：将删多少任务/事件、哪些文件会被删、哪些"看着像但不能删"。

        ★ 为什么必须有这一步：删除不可逆。让用户先看到清单再点确认，
          比事后解释"为什么你的文件没了"便宜得多。
        ★ 预览和实际删除共用 `build_plan` —— 保证"看到的就是会删的"。
        """
        from .session_delete import build_plan

        plan = await asyncio.to_thread(build_plan, store, session_id)
        if plan is None:
            raise HTTPException(404, f"会话不存在：{session_id}")
        return {"ok": True, **plan}

    @app.post("/api/sessions/{session_id}/delete")
    async def session_delete(
        session_id: str,
        body: DeleteSessionBody,
    ) -> dict[str, Any]:
        """
        删除会话。

        `with_artifacts=false` → 只清库（会话/任务/事件/投影/历史），文件一个不动。
        `with_artifacts=true`  → 额外删除「本会话创建、且内容未变」的文件（先备份）。

        ★ 必须带 `confirm`，且等于会话标题（标题为空时等于 session_id）——
          防止脚本/误操作一把清空。
        ★ 删除前会再查一次会话是否存在：并发删除时给个明确的 404，而不是静默成功。
        """
        from .session_delete import build_plan, execute_plan

        plan = await asyncio.to_thread(build_plan, store, session_id)
        if plan is None:
            raise HTTPException(404, f"会话不存在：{session_id}")

        expect = str(plan.get("confirm_text") or session_id)
        if (body.confirm or "").strip() != expect:
            raise HTTPException(
                400,
                detail={
                    "accepted": False,
                    "reason": "confirm_mismatch",
                    "note": f"请输入会话标题确认：{expect}",
                },
            )

        # 正在跑的任务不能删 —— 否则删完事件流还在往里写，产生孤儿数据
        for t in await store.list_tasks(session_id):
            if str(t.get("status") or "") in ("running", "queued", "created"):
                raise HTTPException(
                    409,
                    detail={
                        "accepted": False,
                        "reason": "session_busy",
                        "note": f"会话里还有未结束的任务（{t['task_id']}），先停下来再删。",
                    },
                )

        res = await asyncio.to_thread(
            execute_plan, store, session_id, with_artifacts=bool(body.with_artifacts)
        )
        return {"ok": True, **res}

    @app.get("/api/sessions/{session_id}/messages")
    async def session_messages(session_id: str) -> dict[str, Any]:
        """
        完整可读对话：从该会话的所有任务派生。

        每个任务两条：user(goal) + assistant(result)。
        ★ 不是只给最后一个 final_answer —— 多轮对话要能整段还原。
        """
        tasks = await store.list_tasks(session_id)
        steers_by_task = await store.list_session_steers(session_id)
        msgs: list[dict[str, Any]] = []
        for t in tasks:
            msgs.append(
                {
                    "message_id": f"m_{t['task_id']}_user",
                    "session_id": session_id,
                    "task_id": t["task_id"],
                    "role": "user",
                    "content": t["goal"],
                    "created_at": t["started_at"] or t["created_at"],
                }
            )
            for idx, st_item in enumerate(steers_by_task.get(t["task_id"], []), 1):
                sid = str(st_item.get("id") or f"s{idx}")
                msgs.append(
                    {
                        "message_id": f"m_{t['task_id']}_steer_{sid}",
                        "session_id": session_id,
                        "task_id": t["task_id"],
                        "role": "user",
                        "kind": "steer",
                        "content": str(st_item.get("text") or ""),
                        "created_at": float(st_item.get("ts") or t["started_at"] or t["created_at"]),
                    }
                )
            if t.get("result"):
                msgs.append(
                    {
                        "message_id": f"m_{t['task_id']}_ai",
                        "session_id": session_id,
                        "task_id": t["task_id"],
                        "role": "assistant",
                        "content": t["result"],
                        "created_at": t.get("ended_at") or t["created_at"],
                    }
                )
        return {"session_id": session_id, "messages": msgs}

    # ------------------------------------------------------------------ #
    # 领域工件可视化验收（Domain Artifact Viewer）
    # ------------------------------------------------------------------ #
    @app.get("/api/sessions/{session_id}/artifacts")
    async def session_artifacts(session_id: str) -> dict[str, Any]:
        """
        枚举会话产出的与工作区内的领域工程工件（3D STL/OBJ、渲染图、PDF、公差核验表、CAD 原件等）。
        严格只读，且路径被约束在会话绑定工作区内并过滤密钥文件。
        """
        from .artifacts import list_session_artifacts

        res = await asyncio.to_thread(list_session_artifacts, store, session_id)
        if res is None:
            raise HTTPException(404, f"会话不存在：{session_id}")
        return res

    @app.get("/api/sessions/{session_id}/artifacts/raw")
    async def session_artifact_raw(
        session_id: str,
        path: str = Query(..., description="相对会话工作区的工件路径"),
    ) -> FileResponse:
        """
        安全流式返回工作区内的单个工件原文件（严格校验工作区边界、禁越界、禁密钥文件）。
        """
        from .artifacts import MAX_RAW_BYTES, classify_artifact, resolve_session_file

        sess = await store.get_session(session_id)
        if sess is None:
            raise HTTPException(404, f"会话不存在：{session_id}")
        workspace = str(sess.get("workspace") or "")
        try:
            abs_path, rel_norm = resolve_session_file(workspace, path)
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc

        import os

        if os.path.getsize(abs_path) > MAX_RAW_BYTES:
            raise HTTPException(413, "工件体积超过 32 MiB 在线预览上限")

        _, mime, _ = classify_artifact(rel_norm)
        return FileResponse(
            abs_path,
            media_type=mime,
            headers={
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )

    # ===================================================================== #
    # Governance（能力分级门禁 + 领域验证器闭环）
    # ===================================================================== #
    @app.get("/api/sessions/{session_id}/governance")
    async def session_governance(session_id: str) -> dict[str, Any]:
        """
        查询会话绑定工作区生效的能力分级矩阵（capabilities.yaml）与领域验证器清单（verifiers）。
        """
        from ..agent.capability_guard import load_capability_guard
        from ..agent.domain_verifier import load_domain_verifiers
        from ..agent.solidworks_cap_map import find_installed_skill_capabilities

        sess = await store.get_session(session_id)
        if sess is None:
            raise HTTPException(404, f"会话不存在：{session_id}")
        workspace = str(sess.get("workspace") or "")
        cad_available = bool(mcp_manager is not None or find_installed_skill_capabilities())

        def _load() -> dict[str, Any]:
            guard = load_capability_guard(workspace, include_user_global=True)
            runner = load_domain_verifiers(workspace, include_builtin_cad=cad_available)
            return {
                "session_id": session_id,
                "workspace": workspace,
                "capabilities": guard.summary_dict(),
                "verifiers": runner.summary_dict(),
            }

        return await asyncio.to_thread(_load)

    @app.post("/api/sessions/{session_id}/verify")
    async def run_session_verifiers(session_id: str) -> dict[str, Any]:
        """
        按需触发会话工作区的全部确定性领域验证器（tolerance_spec / stl_mesh_integrity / artifact_exists / cad_model_health / command）。
        """
        from ..agent.domain_verifier import load_domain_verifiers
        from ..agent.solidworks_cap_map import find_installed_skill_capabilities

        sess = await store.get_session(session_id)
        if sess is None:
            raise HTTPException(404, f"会话不存在：{session_id}")
        workspace = str(sess.get("workspace") or "")
        cad_available = bool(mcp_manager is not None or find_installed_skill_capabilities())
        runner = await asyncio.to_thread(
            load_domain_verifiers, workspace, include_builtin_cad=cad_available,
        )
        outcomes = await runner.run_all(
            workspace,
            session_mode="workspace-write",
            registry=getattr(scheduler, "_registry", None),
        )
        passed = sum(1 for o in outcomes if o.ok and not o.skipped)
        failed = sum(1 for o in outcomes if not o.ok and not o.skipped)
        skipped = sum(1 for o in outcomes if o.skipped)
        return {
            "ok": failed == 0,
            "session_id": session_id,
            "workspace": workspace,
            "total": len(outcomes),
            "passed": passed,
            "failed": failed,
            "skipped": skipped,
            "outcomes": [o.to_dict() for o in outcomes],
        }

    # ===================================================================== #
    # Task
    # ===================================================================== #
    @app.get("/api/tasks")
    async def list_tasks(session_id: str | None = Query(default=None)) -> dict[str, Any]:
        return {"tasks": await scheduler.list_tasks(session_id)}

    @app.post("/api/tasks")
    async def create_task(
        body: CreateTaskBody,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
        x_request_id: str | None = Header(default=None, alias="X-Request-Id"),
    ) -> dict[str, Any]:
        """
        创建任务。

        ★ 幂等键：优先 `Idempotency-Key`，其次 `X-Request-Id`，
          再其次 body 里没有就没法幂等（老客户端）。
          命中 → 返回原任务，`idempotent_replay=true`。

        ★ 工作目录**以会话为准**：任务不允许跑到会话之外的目录去。
          旧前端把"切换工作目录"实现成只改本地字段，于是同一个会话里
          混进了两个项目的任务 —— 用户在界面上看到的就是"串线"。
        """
        sess = await store.get_session(body.session_id)
        if sess is None:
            raise HTTPException(404, f"会话不存在：{body.session_id}")

        session_ws = sess["workspace"] or ""
        if session_ws and body.workspace and _norm_ws(session_ws) != _norm_ws(body.workspace):
            raise HTTPException(
                409,
                detail={
                    "accepted": False,
                    "reason": "workspace_mismatch",
                    "note": (
                        f"会话已绑定工作目录 {session_ws}，不能在这里用 {body.workspace} 建任务。"
                        "要换目录请新建会话。"
                    ),
                    "session_workspace": session_ws,
                },
            )
        workspace = session_ws or body.workspace
        if not session_ws and body.workspace:
            # 老数据兼容：会话还没绑目录（历史上允许空），首次建任务时补绑，
            # 之后它就固定下来了 —— 不静默改写已有归属。
            await store.upsert_session({**sess, "workspace": body.workspace, "updated_at": time.time()})

        key = idempotency_key or x_request_id or ""
        snap = await scheduler.submit(
            session_id=body.session_id,
            goal=body.goal,
            workspace=workspace,
            idem_key=key,
            allowed_paths=body.allowed_paths or None,
            forbidden_paths=body.forbidden_paths or None,
            mode=body.mode,
            web_search=body.web_search,
            model=body.model,
        )
        return snap

    @app.post("/api/tasks/branch")
    async def branch_task(body: BranchTaskBody) -> dict[str, Any]:
        """
        从旧任务的某个轮次边界派生新任务（#57 P1）。

        ★ 旧任务一动不动；新任务全新状态（预算/计划/checkpoint/审计都从零）。
          只有消息前缀被复制过去 —— 那代表"当时模型看到了什么"。
        ★ 截断会自动退到最近的完整轮次边界，不会切在 tool_calls 和结果之间。
        """
        workspace = body.workspace
        if not workspace:
            sess = await store.get_session(body.session_id)
            workspace = str((sess or {}).get("workspace") or "")
        try:
            return await scheduler.submit_branch(
                source_task_id=body.source_task_id,
                from_seq=body.from_seq,
                goal=body.goal,
                session_id=body.session_id,
                workspace=workspace,
                label=body.label,
                allowed_paths=body.allowed_paths or None,
                forbidden_paths=body.forbidden_paths or None,
                mode=body.mode,
                web_search=body.web_search,
                model=body.model,
                with_summary=body.with_summary,
            )
        except Exception as exc:  # SchedulerError / StoreError 都要变成 4xx
            raise HTTPException(400, str(exc)) from exc

    @app.get("/api/sessions/{session_id}/branches")
    async def list_branches(session_id: str) -> dict[str, Any]:
        """会话内的分支关系（节点列表），给前端画树用。"""
        return {"branches": await store.list_branches(session_id)}

    @app.get("/api/tasks/{task_id}/branch")
    async def get_task_branch(task_id: str) -> dict[str, Any]:
        """某个任务对应的分支节点；不是分支任务则返回 null。"""
        return {"branch": await store.get_branch(task_id)}

    @app.get("/api/tasks/{task_id}")
    async def get_task(task_id: str) -> dict[str, Any]:
        snap = await scheduler.describe(task_id)
        if snap is None:
            raise HTTPException(404, f"任务不存在：{task_id}")
        return snap

    @app.get("/api/workflows/{workflow_id}")
    async def get_workflow(workflow_id: str) -> dict[str, Any]:
        """工作流快照（步骤/依赖/状态）。前端时间线是主视图，这个接口用于刷新与排障。"""
        if workflow_store is None:
            raise HTTPException(status_code=503, detail="workflow 未启用")
        view = workflow_store.get(workflow_id)
        if view is None:
            raise HTTPException(status_code=404, detail=f"没有这个工作流：{workflow_id}")
        return {"ok": True, **view.to_dict()}

    @app.get("/api/tasks/{task_id}/events")
    async def task_events(
        task_id: str,
        since: int | None = Query(default=None, description="只返回 id 大于它的记录"),
    ) -> dict[str, Any]:
        """
        任务的事件历史（HTTP 拉取，非 SSE）。

        ★ 从 2026-11-11（对比表 #49）起，事件是**落盘**的：
          内存缓冲优先（最新、未被截断）→ 磁盘兜底（重启后、被淘汰后）。
          两侧按全局 id 合并去重，所以「实时 + 历史」不会重也不会缺。

        ★ 「不可用」必须说清是哪一种，前端据此显示不同文案：
            available=false, reason=pruned   → 过了保留期被清掉了
            available=false, reason=empty    → 这个任务从来没落过盘（老库 / 关闭了归档）
            available=true,  source=memory|disk|hybrid
          绝不把"拿不到"说成"没有"。
        """
        snap = await scheduler.describe(task_id)
        if snap is None:
            raise HTTPException(404, f"任务不存在：{task_id}")

        # ---- ① 内存：最近的热数据 ----
        mem = hub.buffered_for_task(task_id)
        if since is not None:
            mem = [r for r in mem if r["id"] > since]

        # ---- ② 磁盘：冷数据 ----
        disk: list[dict[str, Any]] = []
        archived = 0
        if archive is not None:
            try:
                # 读之前先刷一次：刚发生的事件可能还在队列里（最多晚 250ms）
                await archive.flush()
                events = await store.load_events(task_id, since_id=since)
            except Exception:  # noqa: BLE001 —— 磁盘读失败不能让实时历史也拿不到
                log.exception("读取落盘事件失败：%s", task_id)
                events = []
            archived = len(events)
            session_id = str(snap.get("session_id") or "")
            disk = [
                {
                    "id": e["id"],
                    "task_id": e["task_id"],
                    "session_id": session_id,
                    "size": e.get("size", 0),
                    "event": {
                        "seq": e["seq"],
                        "ts": e["ts"],
                        "task_id": e["task_id"],
                        "turn": e["turn"],
                        "type": e["type"],
                        "data": e["data"],
                    },
                }
                for e in events
            ]

        # ---- ③ 合并：同 id 以内存为准（内存里是完整 data，磁盘只是副本）----
        merged: dict[int, dict[str, Any]] = {r["id"]: r for r in disk}
        for r in mem:
            merged[r["id"]] = r
        recs = [merged[k] for k in sorted(merged)]

        if not recs:
            if since is not None:
                # 客户端只是"没有更新的事件"，不是"历史丢了"
                return {"task_id": task_id, "available": True, "reason": "",
                        "source": "none", "events": [], "note": "没有更新的事件"}
            reason = "empty"
            note = "这个任务没有落盘的事件（老库未迁移，或 LOOM_EVENTS=0 关闭了归档）。"
            if archive is not None and archive.enabled and retention_days > 0:
                created = float(snap.get("created_at") or 0)
                if created and created < time.time() - retention_days * 86400:
                    reason = "pruned"
                    note = f"事件已超过保留期（{retention_days} 天）被清理；任务结论仍在快照里。"
            return {"task_id": task_id, "available": False, "reason": reason,
                    "source": "none", "note": note, "events": []}

        source = "memory" if not disk else ("disk" if not mem else "hybrid")
        return {
            "task_id": task_id,
            "available": True,
            "reason": "",
            "source": source,
            "archived": archived,
            "events": recs,
        }

    # ===================================================================== #
    # 导出 / 导入 / 保留策略（对比表 #49）
    # ===================================================================== #
    @app.get("/api/tasks/{task_id}/export")
    async def export_task(task_id: str) -> dict[str, Any]:
        """
        导出一个任务的全套材料（行 + 状态快照 + 消息历史 + 事件流）。

        ★ 用途：把一次失败的运行原样发给别人复现 —— 光有结论没有过程是没用的。
        ★ 文件里带 `format`，导入端据此拒绝不认识的格式。
        """
        data = await store.export_task(task_id)
        if data is None:
            raise HTTPException(404, f"任务不存在：{task_id}")
        return data

    @app.post("/api/tasks/import")
    async def import_task(
        payload: dict[str, Any] = Body(...),
        task_id: str = Query(default="", description="指定新 id（默认沿用导出文件里的）"),
    ) -> dict[str, Any]:
        """
        导入 `GET /api/tasks/{id}/export` 的产物。

        ★ task_id 撞车时自动改名（导入不是覆盖），返回里的 `renamed` 会说清楚。
        ★ 事件 id 会重新编号 —— 它是**全局**游标，两个库混一起时旧 id 可能重复。
        """
        try:
            return await store.import_task(payload, task_id=task_id)
        except StoreError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post("/api/maintenance/prune")
    async def prune_events(
        days: int | None = Query(default=None, description="留几天，0=不删"),
    ) -> dict[str, Any]:
        """
        手动触发事件清理（服务启动时也会按配置自动跑一次）。

        ★ 只删"已终态且创建时间早于截止点"的任务的事件：
          运行中/排队中的任务事件还要用（续跑要接 seq）。
        ★ 参数名不能叫 retention_days —— 会遮蔽外层闭包里的同名配置值，
          于是"不传参数"永远落进 None 分支（这里踩过）。
        """
        keep = default_retention if days is None else int(days)
        if keep <= 0:
            return {"deleted": 0, "retention_days": 0,
                    "note": "保留期为 0（永不清理），没有删除任何事件"}
        cutoff = time.time() - keep * 86400
        deleted = await store.prune_events(cutoff)
        return {"deleted": deleted, "retention_days": keep, "cutoff": cutoff}

    # ------------------------------------------------------------------ #
    # 会话投影（#51）：从事件流派生的可重建查询表
    # ------------------------------------------------------------------ #
    # ★ 投影 ≠ 事实档案：task_events 是"发生了什么"的事实，
    #   投影是"从事实推导出来的查询视图"。删掉投影表随时能从事件流重建，
    #   重建后逐行一致（rebuilt_at 除外，它是元数据）。
    #   这些接口让前端/外部不用扫事件流就能按状态/工具数等条件筛任务。

    @app.get("/api/tasks/{task_id}/projection")
    async def task_projection(task_id: str) -> dict[str, Any]:
        """单个任务的投影行。任务不存在或没有事件时返回 404。"""
        p = await store.get_projection(task_id)
        if p is None:
            raise HTTPException(404, f"任务无投影行（可能没有事件或未重建）：{task_id}")
        return {"ok": True, **p}

    @app.get("/api/projections")
    async def list_projections(
        status: str = Query(default="", description="按状态过滤，如 done/failed/aborted"),
        session_id: str = Query(default="", description="按会话过滤"),
        has_final_answer: int | None = Query(
            default=None, description="1=只看有最终答复的，0=只看没有的"
        ),
        order: str = Query(default="desc", description="按 last_ts 排序方向"),
        limit: int = Query(default=100, ge=1, le=1000),
        offset: int = Query(default=0, ge=0),
    ) -> dict[str, Any]:
        """
        按条件查投影表（列表/统计接口）。

        ★ 这是投影存在的意义：不用扫 task_events 全量重放，
          直接走索引查派生字段，O(1) 拿到筛选结果。
        """
        rows = await store.list_projections(
            status=status,
            session_id=session_id,
            has_final_answer=has_final_answer,
            order=order,
            limit=limit,
            offset=offset,
        )
        total = await store.projections_count()
        return {"ok": True, "total": total, "items": rows}

    @app.get("/api/stats")
    async def history_stats(
        days: int = Query(default=30, ge=1, le=3650, description="统计最近多少天"),
        workspace: str = Query(default="", description="按工作区过滤；空=全部"),
    ) -> dict[str, Any]:
        """
        聚合统计（对比表 #52）：任务量 / 成功率 / token / 工具调用 / 按天趋势。

        ★ 数据来自投影表（#51/#4），一次 GROUP BY 出结果，不扫事件流。
        ★ 成功率的分母是**该窗口内的全部任务**（含 running）；
          前端展示时要标明口径，别把"正在跑"算成失败。
        """
        if history is None or not getattr(history, "usable", False):
            raise HTTPException(503, "统计不可用（库不存在或未装配 history）")
        res = await asyncio.to_thread(history.stats, days=days, workspace=workspace)
        return {"ok": True, **res}

    # ------------------------------------------------------------------ #
    # 会话历史（对比表 #25）：按条件翻历史任务 + 回放某次任务的事件
    # ------------------------------------------------------------------ #
    @app.get("/api/history")
    async def search_history(
        q: str = Query(default="", description="关键词，匹配任务目标与最终答复"),
        status: str = Query(default="", description="done / failed / aborted / cancelled"),
        workspace: str = Query(default="", description="按工作区精确过滤"),
        session_id: str = Query(default=""),
        since: float | None = Query(default=None, description="时间下限（epoch 秒）"),
        until: float | None = Query(default=None, description="时间上限（epoch 秒）"),
        has_error: int | None = Query(default=None, description="1=只看报过错的"),
        budget_exceeded: int | None = Query(default=None, description="1=只看预算耗尽的"),
        exclude_task_id: str = Query(default="", description="排除某个任务（通常是当前任务）"),
        order: str = Query(default="desc", description="按最后事件时间排序"),
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
    ) -> dict[str, Any]:
        """
        按条件查历史任务。

        ★ 数据来源是 task_projections JOIN tasks（#51 的投影 + 任务行），
          不是扫事件流 —— 这就是投影做出来之后"顺势加查询"的地方。
        ★ 同步 SQLite 查询放 to_thread：快是快，但别拿它堵事件循环。
        """
        if history is None or not getattr(history, "usable", False):
            raise HTTPException(503, "历史查询不可用（库不存在或未装配 history）")
        res = await asyncio.to_thread(
            history.search,
            q=q, status=status, workspace=workspace, session_id=session_id,
            since=since, until=until, has_error=has_error,
            budget_exceeded=budget_exceeded, exclude_task_id=exclude_task_id,
            order=order, limit=limit, offset=offset,
        )
        return {"ok": True, **res}

    @app.get("/api/tasks/{task_id}/replay")
    async def replay_task(
        task_id: str,
        kinds: str = Query(default="", description="逗号分隔的事件类型；空=除 thinking 外全部"),
        from_turn: int | None = Query(default=None),
        to_turn: int | None = Query(default=None),
        limit: int = Query(default=100, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
    ) -> dict[str, Any]:
        """
        回放一个任务的事件时间线（按类型/轮次过滤）。

        ★ 与 `/api/tasks/{id}/events` 的区别：那个是给前端的原始事件流
          （含内存缓冲、按全局 id 增量拉取）；这个是给"翻历史"场景的
          **按条件切片**（轮次区间、事件类型），并带任务摘要。
        """
        if history is None or not getattr(history, "usable", False):
            raise HTTPException(503, "历史查询不可用（库不存在或未装配 history）")
        wanted = [k.strip() for k in (kinds or "").split(",") if k.strip()]
        res = await asyncio.to_thread(
            history.replay, task_id,
            kinds=wanted or None, from_turn=from_turn, to_turn=to_turn,
            limit=limit, offset=offset,
        )
        if res is None:
            raise HTTPException(404, f"任务不存在：{task_id}")
        return {"ok": True, **res}

    @app.post("/api/maintenance/rebuild-projections")
    async def rebuild_projections() -> dict[str, Any]:
        """
        全量重建投影表：从 task_events 重放，逐任务推导派生字段。

        ★ 验收入口：删掉投影表后调这个，重建结果与删除前逐行一致
          （rebuilt_at 除外）。启动时也会自动跑一次，保证投影与事实同步。
        """
        count = await store.rebuild_projections()
        return {"ok": True, "rebuilt": count}

    @app.post("/api/tasks/{task_id}/rebuild-projection")
    async def rebuild_single_projection(task_id: str) -> dict[str, Any]:
        """重建单个任务的投影行（任务结束时会自动维护，此接口用于手动修复）。"""
        p = await store.rebuild_projection(task_id)
        if p is None:
            raise HTTPException(404, f"任务无事件可重建投影：{task_id}")
        return {"ok": True, **p}

    @app.post("/api/tasks/{task_id}/cancel")
    async def cancel_task(task_id: str) -> dict[str, Any]:
        """
        请求取消。

        ★ `accepted=true` 只代表**请求被接受**，任务还没停。
          最终是否停下要看 `status` 是否变成 `aborted`。
        """
        return await scheduler.cancel(task_id)

    @app.post("/api/tasks/{task_id}/steer")
    async def steer_task(task_id: str, body: SteerTaskBody) -> dict[str, Any]:
        """
        运行中插话纠偏（Mid-Run Steering · Wave 2）。

        ★ 不中断任务、不破坏 KV Cache 前缀：插话按 FIFO 暂存，在当前步骤完成后
          以用户消息追加注入上下文；任务若已终态则返回 409，不存在返回 404。
        """
        content = (body.message or body.text or "").strip()
        if not content:
            raise HTTPException(
                400,
                detail={"accepted": False, "reason": "empty_message", "note": "插话内容不能为空"},
            )
        result = await scheduler.steer(task_id, content)
        if not result.get("accepted"):
            code = 404 if result.get("reason") == "task_not_found" else 409
            raise HTTPException(code, detail=result)
        return result

    # ===================================================================== #
    # Checkpoint 恢复（2026-11-11）
    # ===================================================================== #
    @app.get("/api/tasks/{task_id}/resume-check")
    async def resume_check(task_id: str) -> dict[str, Any]:
        """
        只读探测：这个任务能不能续跑？（不改状态、不入队）

        返回 `report`：safe_to_resume 由真实判据得出 ——
        checkpoint 是否存在、工作区是否一致、历史有没有工具结果缺口、
        预算是否耗尽、快照是否过旧。
        """
        plan, report = await scheduler.inspect_resume(task_id)
        out = report.to_dict()
        out["resumable"] = plan is not None
        return out

    @app.post("/api/tasks/{task_id}/resume")
    async def resume_task(task_id: str) -> dict[str, Any]:
        """
        从最近 checkpoint 续跑。

        ★ `accepted=true` 只代表"已排入恢复队列"，不代表已跑完；
          最终结果看后续事件与任务状态。
        """
        return await scheduler.resume(task_id)

    # ===================================================================== #
    # 审批
    # ===================================================================== #
    @app.post("/api/approvals/{approval_id}/decision")
    async def approval_decision(approval_id: str, body: ApprovalBody) -> dict[str, Any]:
        """
        提交审批决策。

        ★ 必须带 `task_id` —— 两个任务可能同时在等审批，
          只靠 approval_id 无法保证投到正确的任务上（虽然 id 唯一，
          但显式校验能挡住前端状态错乱导致的误投）。
        """
        result = await scheduler.resolve_approval(
            task_id=body.task_id,
            approval_id=approval_id,
            decision=body.decision,
            reason=body.reason,
        )
        if not result["accepted"]:
            # 409：状态冲突（已决策 / 已超时 / 不属于该任务）
            raise HTTPException(409, detail=result)
        return result

    # ===================================================================== #
    # 询问用户（ask_user）
    # ===================================================================== #
    @app.post("/api/tasks/{task_id}/user-input")
    async def user_input_answer(task_id: str, body: dict[str, Any]) -> dict[str, Any]:
        """
        提交用户对 ask_user 问题的回答。

        body（新）: {"ask_id": "...", "answers": [{"id": "...", "selected": ["A"], "custom": ""}]}
        body（旧）: {"ask_id": "...", "answer": "一段自由文本"}   ← 兼容，转成 custom

        ★ `selected` 为空且没有 `custom` = 用户明确跳过该问题（不是没提交）。
        """
        ask_id = str(body.get("ask_id") or "").strip()
        if not ask_id:
            raise HTTPException(400, detail={"reason": "ask_id_required"})

        raw_answers = body.get("answers")
        answers: list[dict[str, Any]] = []

        if isinstance(raw_answers, list) and raw_answers:
            for item in raw_answers:
                if not isinstance(item, dict):
                    raise HTTPException(400, detail={"reason": "answers_item_must_be_object"})
                qid = str(item.get("id") or "").strip()
                if not qid:
                    raise HTTPException(400, detail={"reason": "answers_item_id_required"})
                selected = item.get("selected") or []
                if not isinstance(selected, list):
                    raise HTTPException(400, detail={"reason": "selected_must_be_array"})
                answer_item: dict[str, Any] = {
                    "id": qid,
                    "selected": [str(s) for s in selected],
                }
                custom = str(item.get("custom") or "").strip()
                if custom:
                    answer_item["custom"] = custom
                answers.append(answer_item)
        else:
            # ---- 旧格式：单个自由文本回答 ----
            text = str(body.get("answer") or "").strip()
            if not text:
                raise HTTPException(400, detail={"reason": "answer_required"})
            answers = [{"id": str(body.get("question_id") or "q1"),
                        "selected": [], "custom": text}]

        result = await scheduler.resolve_user_input(
            task_id=task_id, ask_id=ask_id, answers=answers,
        )
        if not result["accepted"]:
            raise HTTPException(409, detail=result)
        return result

    # ===================================================================== #
    # SSE
    # ===================================================================== #
    @app.get("/api/stream")
    async def stream(
        request: Request,
        since: int | None = Query(default=None),
        last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
    ) -> StreamingResponse:
        """
        全局事件流。

        补发优先级：`?since=` > `Last-Event-ID` 头 > 不补发。

        ★ 不补发（全新连接）时客户端应自己调 `/api/tasks` 拉快照 ——
          比从 1 开始补发更快，也不会被"已淘汰"卡住。
        """
        cursor: int | None
        if since is not None:
            cursor = since
        elif last_event_id:
            try:
                cursor = int(last_event_id)
            except ValueError:
                cursor = None
        else:
            cursor = None

        sub = hub.subscribe()

        async def gen() -> AsyncIterator[str]:
            try:
                # ---- 1. 补发 ----
                replay, gap = hub.replay(cursor)
                if gap is not None:
                    yield sse_frame("stream.gap", gap["data"])

                for rec in replay:
                    yield sse_frame(
                        rec["event"]["type"], rec, eid=rec["id"]
                    )

                # ---- 2. 实时 ----
                while True:
                    if await request.is_disconnected():
                        break

                    # 慢客户端丢过事件 → 先明确告知
                    if sub.need_gap:
                        sub.need_gap = False
                        yield sse_frame(
                            "stream.gap",
                            {
                                "type": "stream.gap",
                                "data": {
                                    "reason": "slow_client",
                                    "dropped": sub.dropped,
                                    "latest": hub.latest_id,
                                    "note": "客户端消费过慢，中间事件已被丢弃；"
                                            "请调快照接口重新同步。",
                                },
                            },
                        )

                    try:
                        payload = await asyncio.wait_for(
                            sub.queue.get(), timeout=SSE_KEEPALIVE_S
                        )
                    except asyncio.TimeoutError:
                        # 心跳注释帧：防止中间层把空闲连接掐掉
                        yield ": keepalive\n\n"
                        continue

                    yield sse_frame(
                        payload["event"]["type"], payload, eid=payload["id"]
                    )

            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 —— 断连是常态，不该刷异常栈
                log.debug("SSE 流结束", exc_info=True)
            finally:
                hub.unsubscribe(sub)

        return StreamingResponse(
            gen(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",     # 让 nginx 之类不要缓冲
            },
        )

    return app
