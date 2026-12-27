import type {
  ArtifactsResponse,
  BranchNode,
  ChatMessage,
  DeletePreview,
  EventEnvelope,
  GovernanceResponse,
  HealthResponse,
  HistorySearchResponse,
  LlmSettings,
  McpStatus,
  PermissionMode,
  ResumeCheckReport,
  Session,
  SkillItem,
  StatsResponse,
  TaskSnapshot,
  VerifyRunResponse,
} from "../types/protocol";

declare global {
  interface Window {
    __LOOM_API_TOKEN__?: string;
  }
}

export const API_BASE = (import.meta.env.VITE_API_BASE as string | undefined) || "http://127.0.0.1:8765";

export function getAuthHeaders(): Record<string, string> {
  const token = window.__LOOM_API_TOKEN__ || (import.meta.env.VITE_API_TOKEN as string | undefined);
  return token ? { Authorization: `Bearer ${token}` } : {};
}

export class ApiError extends Error {
  status: number;
  body: Record<string, unknown>;
  constructor(status: number, message: string, body: Record<string, unknown> = {}) {
    super(message);
    this.status = status;
    this.body = body;
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...getAuthHeaders(),
      ...(init?.headers as Record<string, string> | undefined),
    },
  });
  const text = await res.text();
  let parsed: Record<string, unknown> = {};
  try {
    parsed = text ? (JSON.parse(text) as Record<string, unknown>) : {};
  } catch {
    parsed = { detail: text };
  }
  if (!res.ok) {
    const detail =
      (typeof parsed.note === "string" && parsed.note) ||
      (typeof parsed.detail === "string" && parsed.detail) ||
      `HTTP ${res.status}`;
    throw new ApiError(res.status, detail, parsed);
  }
  return parsed as unknown as T;
}

export const api = {
  health: () => request<HealthResponse>("/api/health"),

  listSessions: () => request<{ sessions: Session[] }>("/api/sessions"),
  createSession: (body: { title?: string; workspace?: string }) =>
    request<Session>("/api/sessions", { method: "POST", body: JSON.stringify(body) }),
  patchSession: (sessionId: string, body: { title?: string; workspace?: string }) =>
    request<Session>(`/api/sessions/${encodeURIComponent(sessionId)}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  getDeletePreview: (sessionId: string) =>
    request<DeletePreview>(`/api/sessions/${encodeURIComponent(sessionId)}/delete-preview`),
  deleteSession: (sessionId: string, body: { with_artifacts: boolean; confirm: string }) =>
    request<{ ok: boolean }>(`/api/sessions/${encodeURIComponent(sessionId)}/delete`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  getMessages: (sessionId: string) =>
    request<{ session_id: string; messages: ChatMessage[] }>(
      `/api/sessions/${encodeURIComponent(sessionId)}/messages`,
    ),
  getBranches: (sessionId: string) =>
    request<{ branches: BranchNode[] }>(`/api/sessions/${encodeURIComponent(sessionId)}/branches`),

  listTasks: (sessionId?: string) =>
    request<{ tasks: TaskSnapshot[] }>(
      sessionId ? `/api/tasks?session_id=${encodeURIComponent(sessionId)}` : "/api/tasks",
    ),
  createTask: (body: {
    goal: string;
    session_id: string;
    workspace: string;
    mode?: PermissionMode;
    web_search?: boolean;
    model?: string;
  }) =>
    request<TaskSnapshot>("/api/tasks", {
      method: "POST",
      headers: { "Idempotency-Key": crypto.randomUUID() },
      body: JSON.stringify(body),
    }),
  branchTask: (body: {
    source_task_id: string;
    from_seq: number;
    session_id: string;
    goal: string;
    workspace?: string;
    label?: string;
    mode?: PermissionMode;
    web_search?: boolean;
    with_summary?: boolean;
    model?: string;
  }) =>
    request<Record<string, unknown>>("/api/tasks/branch", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  getTaskEvents: (taskId: string, since = 0) =>
    request<{ task_id: string; available: boolean; events: EventEnvelope[] }>(
      `/api/tasks/${encodeURIComponent(taskId)}/events?since=${since}`,
    ),
  cancelTask: (taskId: string) =>
    request<{ accepted: boolean; state?: string; note?: string }>(
      `/api/tasks/${encodeURIComponent(taskId)}/cancel`,
      { method: "POST" },
    ),
  steerTask: (taskId: string, message: string) =>
    request<{ accepted: boolean; steer_id?: string; text?: string; pending?: number; note?: string }>(
      `/api/tasks/${encodeURIComponent(taskId)}/steer`,
      { method: "POST", body: JSON.stringify({ message }) },
    ),
  submitUserInput: (
    taskId: string,
    body: { ask_id: string; answers: Array<{ id: string; selected: string[]; custom?: string }> },
  ) =>
    request<{ accepted: boolean }>(`/api/tasks/${encodeURIComponent(taskId)}/user-input`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  decideApproval: (
    approvalId: string,
    body: { task_id: string; decision: "approved" | "rejected"; reason?: string },
  ) =>
    request<{ accepted: boolean; note?: string; status?: string }>(
      `/api/approvals/${encodeURIComponent(approvalId)}/decision`,
      { method: "POST", body: JSON.stringify(body) },
    ),
  resumeCheck: (taskId: string) =>
    request<ResumeCheckReport>(`/api/tasks/${encodeURIComponent(taskId)}/resume-check`),
  resumeTask: (taskId: string) =>
    request<{ accepted: boolean; task_id?: string; note?: string; reason?: string }>(
      `/api/tasks/${encodeURIComponent(taskId)}/resume`,
      { method: "POST" },
    ),

  getLlmSettings: () => request<LlmSettings>("/api/settings/llm"),
  putLlmSettings: (body: {
    provider?: string;
    base_url?: string;
    api_key?: string;
    model?: string;
    clear_api_key?: boolean;
    main_vision?: boolean;
    context_window?: number;
  }) => request<LlmSettings>("/api/settings/llm", { method: "PUT", body: JSON.stringify(body) }),
  resetLlmSettings: () => request<LlmSettings>("/api/settings/llm/reset", { method: "POST" }),

  getMcp: () => request<McpStatus>("/api/mcp"),
  restartMcp: (serverId: string) =>
    request<{ ok: boolean; mcp?: McpStatus }>(`/api/mcp/${encodeURIComponent(serverId)}/restart`, {
      method: "POST",
    }),

  getSkills: (workspace?: string) =>
    request<{ enabled: boolean; skills: SkillItem[] }>(
      workspace ? `/api/skills?workspace=${encodeURIComponent(workspace)}` : "/api/skills",
    ),

  getStats: (days = 30, workspace?: string) => {
    const q = new URLSearchParams({ days: String(days) });
    if (workspace) q.set("workspace", workspace);
    return request<StatsResponse>(`/api/stats?${q.toString()}`);
  },

  exportTask: (taskId: string) =>
    request<Record<string, unknown>>(`/api/tasks/${encodeURIComponent(taskId)}/export`),

  searchHistory: (params: { q?: string; status?: string; workspace?: string; limit?: number }) => {
    const q = new URLSearchParams();
    if (params.q?.trim()) q.set("q", params.q.trim());
    if (params.status?.trim()) q.set("status", params.status.trim());
    if (params.workspace?.trim()) q.set("workspace", params.workspace.trim());
    q.set("limit", String(params.limit ?? 50));
    return request<HistorySearchResponse>(`/api/history?${q.toString()}`);
  },

  listArtifacts: (sessionId: string) =>
    request<ArtifactsResponse>(`/api/sessions/${encodeURIComponent(sessionId)}/artifacts`),

  artifactRawUrl: (sessionId: string, relPath: string) =>
    `${API_BASE}/api/sessions/${encodeURIComponent(sessionId)}/artifacts/raw?path=${encodeURIComponent(relPath)}`,

  getGovernance: (sessionId: string) =>
    request<GovernanceResponse>(`/api/sessions/${encodeURIComponent(sessionId)}/governance`),

  runSessionVerifiers: (sessionId: string) =>
    request<VerifyRunResponse>(`/api/sessions/${encodeURIComponent(sessionId)}/verify`, {
      method: "POST",
    }),
};
