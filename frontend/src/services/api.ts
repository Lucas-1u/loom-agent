/**
 * 后端 HTTP 客户端
 *
 * ★ 三条纪律
────────────────────────────────────────────────────────────────
  ① **组件里不许拼 URL**。所有请求走这里，URL 从 `config.ts` 取。
  ② **错误必须能被区分**。网络断 / 超时 / HTTP 4xx / 响应格式不对，
     是四类完全不同的问题，UI 该给四种提示。
  ③ **后端字段 ≠ 前端字段**。后端叫 `workspace`，前端叫 `workspace_path`
     （从 Phase 2 就定了的名字）。映射只在这一层做，不污染组件。

★ 后端错误有两种形状（这是实测出来的）
────────────────────────────────────────────────────────────────
    404 / 422  →  {"detail": "会话不存在：s_xxx"}          ← 字符串
    409        →  {"detail": {"accepted": false, "reason": "..."}}  ← 对象

  一律 `detail.slice()` 会拿到 "[object Object]"。这里统一提取出可读文案。
 */

import { ENDPOINTS, authHeaders, url } from "./config";
import type { EventEnvelope, SessionMode, TaskStatus, UserInputAnswer } from "../types/events";
import type { Message, Session, Task } from "../features/session/types";

// --------------------------------------------------------------------------- //
// 错误
// --------------------------------------------------------------------------- //
export type ApiErrorKind = "network" | "timeout" | "http" | "invalid";

export class ApiError extends Error {
  readonly kind: ApiErrorKind;
  readonly status: number;
  /** 后端原始 detail（可能是对象） */
  readonly detail: unknown;

  constructor(kind: ApiErrorKind, status: number, message: string, detail?: unknown) {
    super(message);
    this.name = "ApiError";
    this.kind = kind;
    this.status = status;
    this.detail = detail;
  }

  /** 给人看的一句话，UI 可以直接显示 */
  get note(): string {
    switch (this.kind) {
      case "network":
        return "连不上后端服务，请确认它已经启动（python -m backend.server）";
      case "timeout":
        return "后端响应超时，它可能正忙或已经卡住";
      case "invalid":
        return "后端返回的格式不符合预期，可能是版本不匹配";
      case "http":
        return this.message;
    }
  }
}

// --------------------------------------------------------------------------- //
// 底层 fetch
// --------------------------------------------------------------------------- //
const DEFAULT_TIMEOUT_MS = 15_000;
const CREATE_TASK_TIMEOUT_MS = 60_000;

interface RequestOpts {
  method?: "GET" | "POST" | "PATCH" | "PUT";
  body?: unknown;
  headers?: Record<string, string>;
  timeoutMs?: number;
}

async function request<T>(path: string, opts: RequestOpts = {}): Promise<T> {
  const { method = "GET", body, headers = {}, timeoutMs = DEFAULT_TIMEOUT_MS } = opts;

  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeoutMs);

  let res: Response;
  try {
    res = await fetch(url(path), {
      method,
      headers: {
        ...authHeaders(),
        ...(body !== undefined ? { "Content-Type": "application/json" } : {}),
        ...headers,
      },
      body: body !== undefined ? JSON.stringify(body) : undefined,
      signal: ctrl.signal,
    });
  } catch (exc) {
    clearTimeout(timer);
    if (exc instanceof DOMException && exc.name === "AbortError") {
      throw new ApiError("timeout", 0, `请求超时（${timeoutMs}ms）：${path}`);
    }
    throw new ApiError("network", 0, `网络请求失败：${path}`, exc);
  }
  clearTimeout(timer);

  // ---- 解析响应 ----
  let payload: unknown = null;
  const text = await res.text();
  if (text) {
    try {
      payload = JSON.parse(text);
    } catch {
      if (!res.ok) {
        throw new ApiError("http", res.status, `HTTP ${res.status}：${text.slice(0, 120)}`);
      }
      throw new ApiError("invalid", res.status, `响应不是合法 JSON：${text.slice(0, 120)}`);
    }
  }

  if (!res.ok) {
    throw new ApiError("http", res.status, extractDetail(payload, res.status), payload);
  }

  return payload as T;
}

/**
 * 从 FastAPI 的错误体里抠出可读文案。
 *
 * 覆盖三种形状：
 *   {"detail": "字符串"}
 *   {"detail": {"note": "...", "reason": "..."}}
 *   {"detail": [{msg: "...", loc: [...]}]}   ← 422 校验错误
 */
function extractDetail(payload: unknown, status: number): string {
  const d = (payload as { detail?: unknown } | null)?.detail;

  if (typeof d === "string") return d;

  if (d && typeof d === "object" && !Array.isArray(d)) {
    const o = d as Record<string, unknown>;
    if (typeof o.note === "string" && o.note) return o.note;
    if (typeof o.reason === "string" && o.reason) return o.reason;
    return JSON.stringify(o).slice(0, 160);
  }

  if (Array.isArray(d)) {
    const first = d[0] as { msg?: string; loc?: unknown[] } | undefined;
    if (first?.msg) return `${first.msg}（${JSON.stringify(first.loc ?? [])}）`;
  }

  return `HTTP ${status}`;
}

// --------------------------------------------------------------------------- //
// 健康检查
// --------------------------------------------------------------------------- //
export interface HealthInfo {
  ok: boolean;
  version: string;
  phase: string;
  provider: string;
  model: string;
  main_vision?: boolean;
  scheduler: {
    max_global: number;
    running: number;
    queued: number;
    known_runtimes: number;
  };
  hub: {
    latest_id: number;
    oldest_id: number;
    buffered: number;
    bytes: number;
    evicted: number;
    dropped: number;
    subscribers: number;
  };
  /**
   * 对比表 #21：联网搜索能力。
   * `available=false` 表示后端没配搜索密钥 → web_search 工具根本没注册，
   * 此时前端开关不可点（不能让用户勾了却什么都搜不到）。
   */
  web_search?: { enabled: boolean; available: boolean; base_url?: string };
}

export function health(): Promise<HealthInfo> {
  // 健康检查要快 —— 3 秒连不上就当后端没起
  return request<HealthInfo>(ENDPOINTS.health, { timeoutMs: 3_000 });
}

// --------------------------------------------------------------------------- //
// Session
// --------------------------------------------------------------------------- //
interface RawSession {
  session_id: string;
  title: string;
  workspace: string;      // ★ 后端叫 workspace
  created_at: number;
  updated_at: number;
}

function toSession(r: RawSession): Session {
  return {
    session_id: r.session_id,
    title: r.title,
    workspace_path: r.workspace,   // ★ 映射成前端的字段名
    created_at: r.created_at,
    updated_at: r.updated_at,
  };
}

export async function listSessions(): Promise<Session[]> {
  const r = await request<{ sessions: RawSession[] }>(ENDPOINTS.sessions);
  return (r.sessions ?? []).map(toSession);
}

export async function createSession(b: {
  title?: string;
  workspace?: string;
}): Promise<Session> {
  const r = await request<RawSession>(ENDPOINTS.sessions, {
    method: "POST",
    body: { title: b.title ?? "", workspace: b.workspace ?? "" },
  });
  return toSession(r);
}

/**
 * 改会话（标题 / 工作目录）。
 *
 * ★ 后端只在「该会话还没有任务」时允许改工作目录，否则 409。
 *   这不是前端能绕过的限制 —— 会话归属是历史事实，改了就串线。
 */
export async function updateSession(
  sessionId: string,
  b: { title?: string; workspace?: string },
): Promise<Session> {
  const r = await request<RawSession>(ENDPOINTS.session(sessionId), {
    method: "PATCH",
    body: b,
  });
  return toSession(r);
}

export async function sessionMessages(sessionId: string): Promise<Message[]> {
  const r = await request<{ session_id: string; messages: Message[] }>(
    ENDPOINTS.sessionMessages(sessionId),
  );
  return r.messages ?? [];
}

// --------------------------------------------------------------------------- //
// Task
// --------------------------------------------------------------------------- //
/** 后端任务摘要（列表用，没有 state） */
export interface RawTask {
  task_id: string;
  session_id: string;
  goal: string;
  status: TaskStatus;
  model: string;
  workspace: string;
  created_at: number;
  started_at: number | null;
  ended_at: number | null;
  end_reason: string;
  result: string;
  turn: number;
  queued: boolean;
  events_available: boolean;
  /** M5 父子关系（后端 tasks.parent_task_id；根任务为 null） */
  parent_task_id: string | null;
}

function toTask(r: RawTask): Task {
  return {
    task_id: r.task_id,
    session_id: r.session_id,
    goal: r.goal,
    status: r.status,
    // 排队中 started_at 为 null —— 用 created_at 兜底，避免 UI 显示 NaN
    started_at: r.started_at ?? r.created_at,
    ended_at: r.ended_at ?? undefined,
    end_reason: r.end_reason || undefined,
    result: r.result || undefined,
    turn: r.turn,
    workspace: r.workspace,
    parent_task_id: r.parent_task_id ?? null,
  };
}

export async function listTasks(sessionId?: string): Promise<RawTask[]> {
  const q = sessionId ? `?session_id=${encodeURIComponent(sessionId)}` : "";
  const r = await request<{ tasks: RawTask[] }>(ENDPOINTS.tasks + q);
  return r.tasks ?? [];
}

/** 任务快照（权威状态，含 core 的完整 state） */
export interface TaskSnapshot extends RawTask {
  state?: Record<string, unknown> | null;
  pending_approval?: {
    approval_id: string;
    tool: string;
    risk: string;
    action: string;
    target: string;
    impact: string;
    preview: string;
    args?: Record<string, unknown>;
    args_hash?: string;
  } | null;
  events_buffered?: number;
  idempotent_replay?: boolean;
  queue_position?: number;
}

export async function getTask(taskId: string): Promise<TaskSnapshot> {
  return request<TaskSnapshot>(ENDPOINTS.task(taskId));
}

/**
 * 创建任务。
 *
 * ★ `idemKey` 必传：网络重试时必须复用**同一个 key 和同样的 body**，
 *   否则后端会当成两次新任务。新的任务才生成新 key。
 */
export async function createTask(
  b: {
    goal: string;
    session_id: string;
    workspace: string;
    /** 步骤 7：权限模式。不传 = 后端默认 workspace-write */
    mode?: SessionMode;
    /**
     * 对比表 #21：联网搜索。true = 该任务的注册表里注册 web_search 工具；
     * 不传/false = 模型看不到也调不到（服务端真强制，不是提示词层面）。
     */
    web_search?: boolean;
    /**
     * 本任务用哪个模型（2026-12-13）。不传 = 用后端当前配置的默认模型。
     * 传了会顶到该供应商候选列表第一位，失败时仍可轮换。
     */
    model?: string;
  },
  idemKey: string,
): Promise<TaskSnapshot> {
  return request<TaskSnapshot>(ENDPOINTS.tasks, {
    method: "POST",
    body: b,
    headers: { "Idempotency-Key": idemKey },
    timeoutMs: CREATE_TASK_TIMEOUT_MS,
  });
}

// --------------------------------------------------------------------------- //
// 会话分支（#57）
// --------------------------------------------------------------------------- //
export interface BranchNode {
  node_id: string;
  session_id: string;
  task_id: string;
  parent_node_id: string | null;
  parent_task_id: string | null;
  from_seq: number;
  label: string;
  /** P3：被放弃路径的摘要（可能为空） */
  summary: string;
  created_at: number;
}

export async function listBranches(sessionId: string): Promise<BranchNode[]> {
  const r = await request<{ branches: BranchNode[] }>(
    `/api/sessions/${encodeURIComponent(sessionId)}/branches`,
  );
  return r.branches ?? [];
}

export interface BranchResult extends TaskSnapshot {
  node_id: string;
  parent_task_id: string;
  copied_messages: number;
  cut_at_seq: number;
  goal_injected: boolean;
  history_messages: number;
  /** P3：被放弃路径的摘要（失败时为空串） */
  summary: string;
}

export async function branchTask(
  b: {
    source_task_id: string;
    from_seq: number;
    session_id: string;
    goal: string;
    workspace: string;
    label?: string;
    mode?: SessionMode;
    web_search?: boolean;
    /** P3：关掉摘要生成可让派生更快（默认 true） */
    with_summary?: boolean;
  },
): Promise<BranchResult> {
  return request<BranchResult>("/api/tasks/branch", { method: "POST", body: b });
}

export interface TaskEventsResult {
  task_id: string;
  available: boolean;
  reason: string;
  note?: string;
  /**
   * 事件是从哪儿来的（对比表 #49）：
   *   memory = 还在内存环形缓冲里（实时/刚结束）
   *   disk   = 从 SQLite 的 task_events 读出来的（重启过、或被缓冲淘汰）
   *   hybrid = 两段拼起来的
   *   none   = 没有事件
   */
  source?: "memory" | "disk" | "hybrid" | "none";
  /** 落盘的事件条数（`source` 为 disk/hybrid 时才有意义） */
  archived?: number;
  events: Array<{
    id: number;              // 全局 SSE id
    task_id: string;
    session_id: string;
    size: number;
    event: EventEnvelope;    // 里面带任务内 seq
  }>;
}

export function taskEvents(taskId: string, since?: number): Promise<TaskEventsResult> {
  const q = since !== undefined ? `?since=${since}` : "";
  return request<TaskEventsResult>(ENDPOINTS.taskEvents(taskId) + q);
}

export interface CancelResult {
  accepted: boolean;
  state: string;
  note: string;
}

export function cancelTask(taskId: string): Promise<CancelResult> {
  return request<CancelResult>(ENDPOINTS.cancel(taskId), { method: "POST" });
}

export interface SteerResult {
  accepted: boolean;
  steer_id?: string;
  text?: string;
  state: string;
  pending?: number;
  turn?: number;
  reason?: string;
  note: string;
}

/** 运行中插话纠偏（POST /api/tasks/{id}/steer） */
export async function steerTask(taskId: string, message: string): Promise<SteerResult> {
  try {
    return await request<SteerResult>(ENDPOINTS.steer(taskId), {
      method: "POST",
      body: { message },
    });
  } catch (exc) {
    if (exc instanceof ApiError && exc.status === 409) {
      const d = exc.detail as { detail?: SteerResult } | null;
      const inner = d?.detail;
      if (inner && typeof inner === "object") {
        return {
          accepted: false,
          state: inner.state ?? "",
          reason: inner.reason ?? "conflict",
          note: inner.note ?? exc.note,
        };
      }
      return { accepted: false, state: "", reason: "conflict", note: exc.note };
    }
    throw exc;
  }
}

// --------------------------------------------------------------------------- //
// 审批
// --------------------------------------------------------------------------- //
export interface ApprovalDecisionResult {
  accepted: boolean;
  reason: string;
  note: string;
}

export async function decideApproval(
  approvalId: string,
  b: { task_id: string; decision: "approved" | "rejected"; reason?: string },
): Promise<ApprovalDecisionResult> {
  try {
    return await request<ApprovalDecisionResult>(
      ENDPOINTS.approvalDecision(approvalId),
      { method: "POST", body: { reason: "", ...b } },
    );
  } catch (exc) {
    // 409 的 detail 是对象，已经由 extractDetail 转成 note；
    // 这里把「已被处理」这类语义也包装成结果，方便 UI 直接显示
    if (exc instanceof ApiError && exc.status === 409) {
      const d = exc.detail as { detail?: ApprovalDecisionResult } | null;
      const inner = d?.detail;
      if (inner && typeof inner === "object") {
        return { accepted: false, reason: inner.reason ?? "conflict", note: inner.note ?? exc.note };
      }
      return { accepted: false, reason: "conflict", note: exc.note };
    }
    throw exc;
  }
}

// --------------------------------------------------------------------------- //
// 便利：把 RawTask 转成前端的 Task
// --------------------------------------------------------------------------- //
export { toTask };

// --------------------------------------------------------------------------- //
// ask_user：回答 Agent 的问题
// --------------------------------------------------------------------------- //
export interface UserInputResult {
  accepted: boolean;
  /** answered = 唤醒了挂起的 Agent；late = 超时后才答，Agent 下一步才看到 */
  status?: "answered" | "late" | "invalid";
  reason: string;
  note: string;
}

/**
 * 提交对 ask_user 问题的回答。
 *
 * ★ 一批答案一起交（对齐 DSH）：`answers` 里每项对应一个问题；
 *   `selected` 为空且没有 `custom` 表示"跳过这个问题"。
 */
export async function answerUserInput(
  taskId: string,
  askId: string,
  answers: UserInputAnswer[],
): Promise<UserInputResult> {
  try {
    return await request<UserInputResult>(ENDPOINTS.userInput(taskId), {
      method: "POST",
      body: { ask_id: askId, answers },
    });
  } catch (exc) {
    if (exc instanceof ApiError && exc.status === 409) {
      return { accepted: false, reason: "conflict", note: exc.note };
    }
    throw exc;
  }
}

// --------------------------------------------------------------------------- //
// 模型配置（2026-12-13）
//
// ★ 为什么走服务端：API Key 只有后端拿着才有用。前端永远看不到明文，
//   只能看到 `api_key_set: boolean` —— 这既够判断"要不要提醒用户去填"，
//   也不会让密钥出现在浏览器内存 / 开发者工具 / 日志里。
// --------------------------------------------------------------------------- //

/** 一家供应商的预设（后端 `MODEL_PRESETS` 的镜像）。 */
export interface LlmPreset {
  id: string;
  label: string;
  base_url: string;
  model: string;
  models: string[];
  /** 这个 key 在 .env 里叫什么（提示用户"也可以填进 .env"） */
  key_env: string;
  /** true = 本地网关，不填 key 也能用（magpie 就是这种） */
  key_optional: boolean;
  local: boolean;
  main_vision?: boolean;
  tip: string;
}

/** `GET /api/settings/llm` 的返回。 */
export interface LlmSettings {
  provider: string;
  base_url: string;
  model: string;
  /** 有没有 key —— **只有布尔值，永远不回显明文** */
  api_key_set: boolean;
  /** 当前供应商的候选模型（第一个是默认） */
  preset_models: string[];
  /** 主模型是否直接接收多模态图片（思考 + 视觉统一） */
  main_vision: boolean;
  /** 用户设定的模型上下文长度（tokens） */
  context_window: number;
  /** 是否被界面改过（false = 还是 .env 里的原值） */
  overridden: boolean;
  /** 「恢复默认」会回到哪 —— 不显示出来用户不敢点 */
  default: {
    provider: string;
    base_url: string;
    model: string;
    api_key_set: boolean;
    preset_models: string[];
    main_vision: boolean;
    context_window: number;
  };
  presets: LlmPreset[];
}

/** 改配置的入参。字段不传 = 不改。 */
export interface LlmSettingsPatch {
  provider?: string;
  base_url?: string;
  api_key?: string;
  model?: string;
  /** 显式清空 key（普通输入框留空表示"不改"） */
  clear_api_key?: boolean;
  main_vision?: boolean;
  context_window?: number;
}

/** 保存失败时后端会指名字段，前端据此把错误标在对应输入框上。 */
export interface LlmFieldError {
  field: string;
  note: string;
}

export async function getLlmSettings(): Promise<LlmSettings> {
  return request<LlmSettings>(ENDPOINTS.llmSettings);
}

export async function updateLlmSettings(patch: LlmSettingsPatch): Promise<LlmSettings> {
  return request<LlmSettings>(ENDPOINTS.llmSettings, { method: "PUT", body: patch });
}

export async function resetLlmSettings(): Promise<LlmSettings> {
  return request<LlmSettings>(ENDPOINTS.llmSettingsReset, { method: "POST" });
}

// --------------------------------------------------------------------------- //
// MCP 状态与故障恢复（P3 §5.2）
// --------------------------------------------------------------------------- //
export interface McpServerStatus {
  id: string;
  state: string;
  tools: string[];
  error: string;
  trust?: string;
  command?: string;
  args_count?: number;
}

export interface McpStatus {
  enabled: boolean;
  servers: McpServerStatus[];
  tools: number;
}

export interface McpRestartResponse {
  ok: boolean;
  server: McpServerStatus;
  registered: Array<Record<string, unknown>>;
  mcp: McpStatus;
}

export async function getMcpStatus(): Promise<McpStatus> {
  return request<McpStatus>(ENDPOINTS.mcp);
}

export async function restartMcpServer(serverId: string): Promise<McpRestartResponse> {
  return request<McpRestartResponse>(ENDPOINTS.mcpRestart(serverId), { method: "POST" });
}

// --------------------------------------------------------------------------- //
// Skills 目录（`/` 斜杠选择器）
// --------------------------------------------------------------------------- //
export interface SkillItem {
  name: string;
  description: string;
  source: string;
  root: string;
  chars?: number;
  files_count?: number;
}

export interface SkillsResponse {
  enabled: boolean;
  workspace: string;
  skills: SkillItem[];
  roots: Array<{ path: string; label: string }>;
  skipped: Array<{ dir: string; reason: string }>;
}

export async function listSkills(workspace = ""): Promise<SkillsResponse> {
  const q = workspace ? `?workspace=${encodeURIComponent(workspace)}` : "";
  return request<SkillsResponse>(ENDPOINTS.skills + q);
}
