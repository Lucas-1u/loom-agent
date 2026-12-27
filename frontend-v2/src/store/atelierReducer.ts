import type {
  BranchNode,
  ChatMessage,
  EventEnvelope,
  HealthResponse,
  LlmSettings,
  McpStatus,
  PermissionMode,
  Session,
  SkillItem,
  StatsResponse,
  TaskSnapshot,
} from "../types/protocol";

export type InspectorTab = "trace" | "telemetry" | "artifacts" | "analytics";
export type ThemeMode = "dark" | "light";
export type StreamStatus = "connecting" | "live" | "reconnecting" | "offline" | "demo";

export interface AtelierState {
  demoMode: boolean;
  streamStatus: StreamStatus;
  theme: ThemeMode;
  sidebarOpen: boolean;
  inspectorOpen: boolean;
  inspectorTab: InspectorTab;
  branchDrawerOpen: boolean;
  settingsOpen: boolean;

  health: HealthResponse | null;
  llmSettings: LlmSettings | null;
  mcp: McpStatus | null;
  skills: SkillItem[];
  stats: StatsResponse | null;
  statsDays: number;

  sessions: Session[];
  activeSessionId: string | null;
  inspectedTaskId: string | null;
  messagesBySession: Record<string, ChatMessage[]>;
  tasksBySession: Record<string, TaskSnapshot[]>;
  branchesBySession: Record<string, BranchNode[]>;
  eventsByTask: Record<string, EventEnvelope[]>;

  mode: PermissionMode;
  webSearch: boolean;
  selectedModel: string;
  toast: { id: number; tone: "info" | "success" | "error"; text: string } | null;
}

export type AtelierAction =
  | { type: "SET_DEMO"; enabled: boolean }
  | { type: "SET_STREAM_STATUS"; status: StreamStatus }
  | { type: "SET_THEME"; theme: ThemeMode }
  | { type: "TOGGLE_SIDEBAR"; open?: boolean }
  | { type: "TOGGLE_INSPECTOR"; open?: boolean; tab?: InspectorTab }
  | { type: "TOGGLE_BRANCH_DRAWER"; open?: boolean }
  | { type: "SET_SETTINGS_OPEN"; open: boolean }
  | { type: "SET_HEALTH"; health: HealthResponse | null }
  | { type: "SET_LLM_SETTINGS"; settings: LlmSettings | null }
  | { type: "SET_MCP"; mcp: McpStatus | null }
  | { type: "SET_SKILLS"; skills: SkillItem[] }
  | { type: "SET_STATS"; stats: StatsResponse | null; days?: number }
  | { type: "SET_SESSIONS"; sessions: Session[]; selectIfEmpty?: boolean }
  | { type: "UPSERT_SESSION"; session: Session }
  | { type: "REMOVE_SESSION"; sessionId: string }
  | { type: "SELECT_SESSION"; sessionId: string | null }
  | { type: "SET_INSPECTED_TASK"; taskId: string | null }
  | { type: "SET_SESSION_DATA"; sessionId: string; messages: ChatMessage[]; tasks: TaskSnapshot[]; branches: BranchNode[] }
  | { type: "UPSERT_TASK"; task: TaskSnapshot }
  | { type: "APPEND_MESSAGE"; sessionId: string; message: ChatMessage }
  | { type: "MERGE_TASK_EVENTS"; taskId: string; events: EventEnvelope[] }
  | { type: "INGEST_ENVELOPE"; envelope: EventEnvelope }
  | { type: "SET_COMPOSER_PREF"; mode?: PermissionMode; webSearch?: boolean; selectedModel?: string }
  | { type: "SET_TOAST"; toast: AtelierState["toast"] };

function mergeEventsSorted(existing: EventEnvelope[], incoming: EventEnvelope[]): EventEnvelope[] {
  if (incoming.length === 0) return existing;
  const map = new Map<number, EventEnvelope>();
  for (const e of existing) map.set(e.event.seq, e);
  for (const e of incoming) map.set(e.event.seq, e);
  return [...map.values()].sort((a, b) => a.event.seq - b.event.seq);
}

export function atelierReducer(state: AtelierState, action: AtelierAction): AtelierState {
  switch (action.type) {
    case "SET_DEMO":
      return { ...state, demoMode: action.enabled };
    case "SET_STREAM_STATUS":
      return { ...state, streamStatus: action.status };
    case "SET_THEME":
      return { ...state, theme: action.theme };
    case "TOGGLE_SIDEBAR":
      return { ...state, sidebarOpen: action.open ?? !state.sidebarOpen };
    case "TOGGLE_INSPECTOR":
      return {
        ...state,
        inspectorOpen: action.open ?? !state.inspectorOpen,
        inspectorTab: action.tab ?? state.inspectorTab,
      };
    case "TOGGLE_BRANCH_DRAWER":
      return { ...state, branchDrawerOpen: action.open ?? !state.branchDrawerOpen };
    case "SET_SETTINGS_OPEN":
      return { ...state, settingsOpen: action.open };
    case "SET_HEALTH":
      return { ...state, health: action.health, mcp: action.health?.mcp ?? state.mcp };
    case "SET_LLM_SETTINGS":
      return {
        ...state,
        llmSettings: action.settings,
        selectedModel: state.selectedModel || action.settings?.model || "",
      };
    case "SET_MCP":
      return { ...state, mcp: action.mcp };
    case "SET_SKILLS":
      return { ...state, skills: action.skills };
    case "SET_STATS":
      return { ...state, stats: action.stats, statsDays: action.days ?? state.statsDays };
    case "SET_SESSIONS": {
      const sorted = [...action.sessions].sort((a, b) => (b.updated_at ?? 0) - (a.updated_at ?? 0));
      const activeExists = sorted.some((s) => s.session_id === state.activeSessionId);
      const nextActive = activeExists
        ? state.activeSessionId
        : action.selectIfEmpty
          ? (sorted[0]?.session_id ?? null)
          : state.activeSessionId;
      return { ...state, sessions: sorted, activeSessionId: nextActive };
    }
    case "UPSERT_SESSION": {
      const others = state.sessions.filter((s) => s.session_id !== action.session.session_id);
      return {
        ...state,
        sessions: [action.session, ...others].sort((a, b) => (b.updated_at ?? 0) - (a.updated_at ?? 0)),
      };
    }
    case "REMOVE_SESSION": {
      const sessions = state.sessions.filter((s) => s.session_id !== action.sessionId);
      const nextActive =
        state.activeSessionId === action.sessionId ? (sessions[0]?.session_id ?? null) : state.activeSessionId;
      return { ...state, sessions, activeSessionId: nextActive, inspectedTaskId: null };
    }
    case "SELECT_SESSION":
      return { ...state, activeSessionId: action.sessionId, inspectedTaskId: null };
    case "SET_INSPECTED_TASK":
      return { ...state, inspectedTaskId: action.taskId };
    case "SET_SESSION_DATA":
      return {
        ...state,
        messagesBySession: { ...state.messagesBySession, [action.sessionId]: action.messages },
        tasksBySession: { ...state.tasksBySession, [action.sessionId]: action.tasks },
        branchesBySession: { ...state.branchesBySession, [action.sessionId]: action.branches },
      };
    case "UPSERT_TASK": {
      const sid = action.task.session_id;
      const list = state.tasksBySession[sid] ?? [];
      const idx = list.findIndex((t) => t.task_id === action.task.task_id);
      const nextList = idx >= 0 ? list.map((t, i) => (i === idx ? { ...t, ...action.task } : t)) : [...list, action.task];
      return { ...state, tasksBySession: { ...state.tasksBySession, [sid]: nextList } };
    }
    case "APPEND_MESSAGE": {
      const list = state.messagesBySession[action.sessionId] ?? [];
      if (list.some((m) => m.message_id === action.message.message_id)) return state;
      return { ...state, messagesBySession: { ...state.messagesBySession, [action.sessionId]: [...list, action.message] } };
    }
    case "MERGE_TASK_EVENTS":
      return {
        ...state,
        eventsByTask: {
          ...state.eventsByTask,
          [action.taskId]: mergeEventsSorted(state.eventsByTask[action.taskId] ?? [], action.events),
        },
      };
    case "INGEST_ENVELOPE": {
      const env = action.envelope;
      const nextEvents = mergeEventsSorted(state.eventsByTask[env.task_id] ?? [], [env]);
      let nextMessagesBySession = state.messagesBySession;
      let nextTasksBySession = state.tasksBySession;

      const sid = env.session_id;
      const { type, data, ts } = env.event;

      if (type === "user.steer" && typeof data.text === "string" && sid) {
        const steerId = `steer-${String(data.steer_id ?? env.event.seq)}`;
        const existingMsgs = state.messagesBySession[sid] ?? [];
        if (!existingMsgs.some((m) => m.message_id === steerId || (m.kind === "steer" && m.content === data.text && m.task_id === env.task_id))) {
          nextMessagesBySession = {
            ...state.messagesBySession,
            [sid]: [
              ...existingMsgs,
              { message_id: steerId, session_id: sid, task_id: env.task_id, role: "user", kind: "steer", content: data.text, created_at: ts },
            ],
          };
        }
      } else if (type === "final_answer" && typeof data.text === "string" && sid) {
        const ansId = `ans-${env.task_id}-${env.event.seq}`;
        const existingMsgs = state.messagesBySession[sid] ?? [];
        if (!existingMsgs.some((m) => m.task_id === env.task_id && m.role === "assistant" && m.content === data.text)) {
          nextMessagesBySession = {
            ...state.messagesBySession,
            [sid]: [
              ...existingMsgs,
              { message_id: ansId, session_id: sid, task_id: env.task_id, role: "assistant", content: data.text, created_at: ts },
            ],
          };
        }
      } else if (type === "task.start" && sid) {
        const tasks = state.tasksBySession[sid] ?? [];
        nextTasksBySession = {
          ...state.tasksBySession,
          [sid]: tasks.map((t) => (t.task_id === env.task_id ? { ...t, status: "running", ended_at: null } : t)),
        };
      } else if (type === "approval.request" && sid) {
        const tasks = state.tasksBySession[sid] ?? [];
        nextTasksBySession = {
          ...state.tasksBySession,
          [sid]: tasks.map((t) => (t.task_id === env.task_id ? { ...t, status: "awaiting_approval" } : t)),
        };
      } else if ((type === "approval.decision" || type === "approval.expired") && sid) {
        const tasks = state.tasksBySession[sid] ?? [];
        nextTasksBySession = {
          ...state.tasksBySession,
          [sid]: tasks.map((t) =>
            t.task_id === env.task_id && t.status === "awaiting_approval" ? { ...t, status: "running" } : t,
          ),
        };
      } else if (type === "task.end" && sid) {
        const tasks = state.tasksBySession[sid] ?? [];
        const status = String(data.status ?? "done");
        nextTasksBySession = {
          ...state.tasksBySession,
          [sid]: tasks.map((t) => (t.task_id === env.task_id ? { ...t, status, ended_at: ts } : t)),
        };
      }

      return {
        ...state,
        eventsByTask: { ...state.eventsByTask, [env.task_id]: nextEvents },
        messagesBySession: nextMessagesBySession,
        tasksBySession: nextTasksBySession,
      };
    }
    case "SET_COMPOSER_PREF":
      return {
        ...state,
        mode: action.mode ?? state.mode,
        webSearch: action.webSearch ?? state.webSearch,
        selectedModel: action.selectedModel ?? state.selectedModel,
      };
    case "SET_TOAST":
      return { ...state, toast: action.toast };
    default:
      return state;
  }
}
