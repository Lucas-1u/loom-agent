import { createContext, useCallback, useContext, useEffect, useReducer, useRef, type ReactNode } from "react";
import { DEMO_TASK_EVENTS } from "../data/demoEvents";
import { cancelDemoRun, runDemoTaskSimulation, steerDemoRun } from "../data/demoRunner";
import {
  DEMO_BRANCHES,
  DEMO_HEALTH,
  DEMO_LLM_SETTINGS,
  DEMO_MCP,
  DEMO_MESSAGES,
  DEMO_SESSIONS,
  DEMO_SKILLS,
  DEMO_STATS,
  DEMO_TASKS,
} from "../data/demoShowcase";
import { api, ApiError } from "../services/api";
import { subscribeGlobalStream } from "../services/sse";
import type { HistorySearchResponse, LlmSettings, PermissionMode, Session } from "../types/protocol";
import { isTaskActive } from "../utils/format";
import { atelierReducer, type AtelierAction, type AtelierState, type ThemeMode } from "./atelierReducer";

function getInitialTheme(): ThemeMode {
  try {
    const saved = localStorage.getItem("loom.atelier.theme");
    if (saved === "light" || saved === "dark") return saved;
  } catch { /* ignore */ }
  return "dark";
}

function getDemoQueryFlag(): boolean {
  try {
    return new URLSearchParams(window.location.search).get("demo") === "1";
  } catch {
    return false;
  }
}

function getInitialMode(): PermissionMode {
  try {
    const v = localStorage.getItem("loom.pref.mode");
    if (v === "read-only" || v === "workspace-write" || v === "full-access" || v === "desktop") return v;
  } catch { /* ignore */ }
  return "workspace-write";
}

function getInitialWebSearch(): boolean {
  try {
    return localStorage.getItem("loom.pref.webSearch") === "1";
  } catch {
    return false;
  }
}

function getInitialModel(): string {
  try {
    return localStorage.getItem("loom.pref.model") || "";
  } catch {
    return "";
  }
}

const INITIAL_STATE: AtelierState = {
  demoMode: getDemoQueryFlag(),
  streamStatus: getDemoQueryFlag() ? "demo" : "connecting",
  theme: getInitialTheme(),
  sidebarOpen: true,
  inspectorOpen: true,
  inspectorTab: "telemetry",
  branchDrawerOpen: false,
  settingsOpen: false,
  health: null,
  llmSettings: null,
  mcp: null,
  skills: [],
  stats: null,
  statsDays: 30,
  sessions: [],
  activeSessionId: null,
  inspectedTaskId: null,
  messagesBySession: {},
  tasksBySession: {},
  branchesBySession: {},
  eventsByTask: {},
  mode: getInitialMode(),
  webSearch: getInitialWebSearch(),
  selectedModel: getInitialModel(),
  toast: null,
};

interface AtelierContextValue {
  state: AtelierState;
  dispatch: React.Dispatch<AtelierAction>;
  notify: (text: string, tone?: "info" | "success" | "error") => void;
  toggleTheme: () => void;
  enterDemoMode: () => void;
  connectLiveBackend: () => Promise<void>;
  refreshSession: (sessionId: string) => Promise<void>;
  createSession: (title: string, workspace: string) => Promise<Session | null>;
  renameSession: (sessionId: string, title: string) => Promise<void>;
  updateSessionWorkspace: (sessionId: string, workspace: string) => Promise<boolean>;
  deleteSession: (sessionId: string, confirm: string, withArtifacts: boolean) => Promise<boolean>;
  sendGoal: (goal: string) => Promise<boolean>;
  sendSteer: (taskId: string, message: string) => Promise<boolean>;
  cancelTask: (taskId: string) => Promise<void>;
  resolveApproval: (taskId: string, approvalId: string, approved: boolean, reason?: string) => Promise<boolean>;
  checkAndResumeTask: (taskId: string) => Promise<boolean>;
  inspectTask: (taskId: string | null, openTab?: "trace" | "telemetry") => Promise<void>;
  jumpToHistoryTask: (sessionId: string, taskId: string) => Promise<void>;
  exportTaskBundle: (taskId: string) => Promise<boolean>;
  searchHistory: (params: { q?: string; status?: string; workspace?: string }) => Promise<HistorySearchResponse>;
  forkBranch: (sourceTaskId: string, fromSeq: number, goal: string, label: string, withSummary: boolean) => Promise<boolean>;
  submitAskUser: (taskId: string, askId: string, answers: Array<{ id: string; selected: string[]; custom?: string }>) => Promise<void>;
  restartMcpServer: (serverId: string) => Promise<void>;
  loadStats: (days: number) => Promise<void>;
  saveLlmSettings: (payload: Partial<LlmSettings> & { api_key?: string; clear_api_key?: boolean }) => Promise<boolean>;
  resetLlmSettings: () => Promise<boolean>;
  setComposerPref: (patch: { mode?: PermissionMode; webSearch?: boolean; selectedModel?: string }) => void;
}

const AtelierContext = createContext<AtelierContextValue | null>(null);

export function AtelierProvider({ children }: { children: ReactNode }) {
  const [state, dispatch] = useReducer(atelierReducer, INITIAL_STATE);
  const stateRef = useRef(state);
  stateRef.current = state;

  const notify = useCallback((text: string, tone: "info" | "success" | "error" = "info") => {
    const id = Date.now();
    dispatch({ type: "SET_TOAST", toast: { id, tone, text } });
    window.setTimeout(() => {
      if (stateRef.current.toast?.id === id) dispatch({ type: "SET_TOAST", toast: null });
    }, 3600);
  }, []);

  const toggleTheme = useCallback(() => {
    const next: ThemeMode = stateRef.current.theme === "dark" ? "light" : "dark";
    dispatch({ type: "SET_THEME", theme: next });
    document.documentElement.setAttribute("data-theme", next);
    try {
      localStorage.setItem("loom.atelier.theme", next);
    } catch { /* ignore */ }
  }, []);

  const hydrateDemo = useCallback(() => {
    dispatch({ type: "SET_DEMO", enabled: true });
    dispatch({ type: "SET_STREAM_STATUS", status: "demo" });
    dispatch({ type: "SET_HEALTH", health: DEMO_HEALTH });
    dispatch({ type: "SET_LLM_SETTINGS", settings: DEMO_LLM_SETTINGS });
    dispatch({ type: "SET_MCP", mcp: DEMO_MCP });
    dispatch({ type: "SET_SKILLS", skills: DEMO_SKILLS });
    dispatch({ type: "SET_STATS", stats: DEMO_STATS, days: 14 });
    dispatch({ type: "SET_SESSIONS", sessions: DEMO_SESSIONS, selectIfEmpty: true });
    for (const s of DEMO_SESSIONS) {
      dispatch({
        type: "SET_SESSION_DATA",
        sessionId: s.session_id,
        messages: DEMO_MESSAGES[s.session_id] ?? [],
        tasks: DEMO_TASKS[s.session_id] ?? [],
        branches: DEMO_BRANCHES[s.session_id] ?? [],
      });
    }
    for (const [tid, evs] of Object.entries(DEMO_TASK_EVENTS)) {
      dispatch({ type: "MERGE_TASK_EVENTS", taskId: tid, events: evs });
    }
  }, []);

  const refreshSession = useCallback(async (sessionId: string) => {
    if (stateRef.current.demoMode) return;
    try {
      const [msgRes, taskRes, brRes] = await Promise.all([
        api.getMessages(sessionId),
        api.listTasks(sessionId),
        api.getBranches(sessionId).catch(() => ({ branches: [] })),
      ]);
      dispatch({
        type: "SET_SESSION_DATA",
        sessionId,
        messages: msgRes.messages ?? [],
        tasks: taskRes.tasks ?? [],
        branches: brRes.branches ?? [],
      });
      const recentTasks = (taskRes.tasks ?? []).slice(-3);
      await Promise.all(
        recentTasks.map(async (t) => {
          try {
            const evRes = await api.getTaskEvents(t.task_id, 0);
            if (evRes.events?.length) dispatch({ type: "MERGE_TASK_EVENTS", taskId: t.task_id, events: evRes.events });
          } catch { /* archived or unavailable */ }
        }),
      );
      const sess = stateRef.current.sessions.find((s) => s.session_id === sessionId);
      if (sess?.workspace) {
        api.getSkills(sess.workspace).then((r) => dispatch({ type: "SET_SKILLS", skills: r.skills ?? [] })).catch(() => {});
      }
    } catch { /* ignore transient error */ }
  }, []);

  const connectLiveBackend = useCallback(async () => {
    dispatch({ type: "SET_DEMO", enabled: false });
    dispatch({ type: "SET_STREAM_STATUS", status: "connecting" });
    try {
      const [health, sessRes] = await Promise.all([api.health(), api.listSessions()]);
      dispatch({ type: "SET_HEALTH", health });
      dispatch({ type: "SET_SESSIONS", sessions: sessRes.sessions ?? [], selectIfEmpty: true });
      api.getLlmSettings().then((s) => dispatch({ type: "SET_LLM_SETTINGS", settings: s })).catch(() => {});
      api.getSkills().then((r) => dispatch({ type: "SET_SKILLS", skills: r.skills ?? [] })).catch(() => {});
      api.getStats(stateRef.current.statsDays).then((s) => dispatch({ type: "SET_STATS", stats: s })).catch(() => {});
      const firstId = sessRes.sessions?.[0]?.session_id;
      if (firstId) void refreshSession(firstId);
    } catch {
      dispatch({ type: "SET_STREAM_STATUS", status: "offline" });
    }
  }, [refreshSession]);

  useEffect(() => {
    if (stateRef.current.demoMode) {
      hydrateDemo();
      return;
    }
    void connectLiveBackend();
  }, [hydrateDemo, connectLiveBackend]);

  useEffect(() => {
    if (state.demoMode) return;
    const unsub = subscribeGlobalStream({
      onStateChange: (status) => dispatch({ type: "SET_STREAM_STATUS", status }),
      onEnvelope: (envelope) => dispatch({ type: "INGEST_ENVELOPE", envelope }),
      onGap: () => {
        if (stateRef.current.activeSessionId) void refreshSession(stateRef.current.activeSessionId);
      },
    });
    return unsub;
  }, [state.demoMode, refreshSession]);

  useEffect(() => {
    if (!state.demoMode && state.activeSessionId) {
      void refreshSession(state.activeSessionId);
    }
  }, [state.demoMode, state.activeSessionId, refreshSession]);

  const createSession = useCallback(async (title: string, workspace: string) => {
    if (stateRef.current.demoMode) {
      const now = Math.floor(Date.now() / 1000);
      const sess: Session = {
        session_id: `demo-sess-${Date.now()}`,
        title: title.trim() || "新建工坊会话",
        workspace: workspace.trim() || "D:\\Loom_agent\\loom",
        created_at: now,
        updated_at: now,
      };
      dispatch({ type: "UPSERT_SESSION", session: sess });
      dispatch({ type: "SET_SESSION_DATA", sessionId: sess.session_id, messages: [], tasks: [], branches: [] });
      dispatch({ type: "SELECT_SESSION", sessionId: sess.session_id });
      notify("已在演示工坊新建会话", "success");
      return sess;
    }
    try {
      const sess = await api.createSession({ title: title.trim() || "新会话", workspace: workspace.trim() });
      dispatch({ type: "UPSERT_SESSION", session: sess });
      dispatch({ type: "SELECT_SESSION", sessionId: sess.session_id });
      notify("会话已创建", "success");
      return sess;
    } catch (err) {
      notify(err instanceof Error ? err.message : "创建会话失败", "error");
      return null;
    }
  }, [notify]);

  const renameSession = useCallback(async (sessionId: string, title: string) => {
    const trimmed = title.trim();
    if (!trimmed) return;
    if (stateRef.current.demoMode) {
      const target = stateRef.current.sessions.find((s) => s.session_id === sessionId);
      if (target) dispatch({ type: "UPSERT_SESSION", session: { ...target, title: trimmed } });
      return;
    }
    try {
      const updated = await api.patchSession(sessionId, { title: trimmed });
      dispatch({ type: "UPSERT_SESSION", session: updated });
    } catch (err) {
      notify(err instanceof Error ? err.message : "重命名失败", "error");
    }
  }, [notify]);

  const updateSessionWorkspace = useCallback(async (sessionId: string, workspace: string) => {
    const trimmed = workspace.trim();
    if (!trimmed) return false;
    const existingTasks = stateRef.current.tasksBySession[sessionId] ?? [];
    if (existingTasks.length > 0) {
      notify("该会话已有任务记录，工作区已锁定；换目录请新建会话", "error");
      return false;
    }
    if (stateRef.current.demoMode) {
      const target = stateRef.current.sessions.find((s) => s.session_id === sessionId);
      if (target) dispatch({ type: "UPSERT_SESSION", session: { ...target, workspace: trimmed } });
      notify("工作区路径已更新（演示模式）", "success");
      return true;
    }
    try {
      const updated = await api.patchSession(sessionId, { workspace: trimmed });
      dispatch({ type: "UPSERT_SESSION", session: updated });
      api.getSkills(trimmed).then((r) => dispatch({ type: "SET_SKILLS", skills: r.skills ?? [] })).catch(() => {});
      notify("工作区路径已更新", "success");
      return true;
    } catch (err) {
      notify(err instanceof Error ? err.message : "修改工作区失败", "error");
      return false;
    }
  }, [notify]);

  const deleteSession = useCallback(async (sessionId: string, confirm: string, withArtifacts: boolean) => {
    if (stateRef.current.demoMode) {
      dispatch({ type: "REMOVE_SESSION", sessionId });
      notify("已移除演示会话", "info");
      return true;
    }
    try {
      await api.deleteSession(sessionId, { confirm, with_artifacts: withArtifacts });
      dispatch({ type: "REMOVE_SESSION", sessionId });
      notify("会话已删除", "success");
      return true;
    } catch (err) {
      notify(err instanceof Error ? err.message : "删除会话失败", "error");
      return false;
    }
  }, [notify]);

  const sendGoal = useCallback(async (goal: string) => {
    const text = goal.trim();
    if (!text) return false;
    let sid = stateRef.current.activeSessionId;
    let workspace = stateRef.current.sessions.find((s) => s.session_id === sid)?.workspace ?? "";
    if (!sid) {
      const created = await createSession(text.slice(0, 28), workspace);
      if (!created) return false;
      sid = created.session_id;
      workspace = created.workspace;
    }
    if (stateRef.current.demoMode) {
      runDemoTaskSimulation(dispatch, sid, text, stateRef.current.selectedModel || "deepseek-reasoner");
      return true;
    }
    try {
      const webSearchReady = stateRef.current.health?.web_search ? stateRef.current.health.web_search.available : true;
      const task = await api.createTask({
        goal: text,
        session_id: sid,
        workspace,
        mode: stateRef.current.mode,
        web_search: stateRef.current.webSearch && webSearchReady,
        model: stateRef.current.selectedModel || undefined,
      });
      dispatch({ type: "UPSERT_TASK", task });
      dispatch({
        type: "APPEND_MESSAGE",
        sessionId: sid,
        message: {
          message_id: `opt-u-${task.task_id}`,
          session_id: sid,
          task_id: task.task_id,
          role: "user",
          content: text,
          created_at: Math.floor(Date.now() / 1000),
        },
      });
      return true;
    } catch (err) {
      notify(err instanceof Error ? err.message : "发起任务失败", "error");
      return false;
    }
  }, [createSession, notify]);

  const sendSteer = useCallback(async (taskId: string, message: string) => {
    const text = message.trim();
    if (!text) return false;
    if (stateRef.current.demoMode) {
      const ok = steerDemoRun(dispatch, taskId, text);
      notify(ok ? "插话纠偏已注入下一轮" : "任务已结束，插话未生效", ok ? "success" : "error");
      return ok;
    }
    try {
      const res = await api.steerTask(taskId, text);
      if (res.accepted) {
        notify("插话纠偏已排队，将在下一步注入", "success");
        return true;
      }
      notify(res.note || "插话未被接受", "error");
      return false;
    } catch (err) {
      const msg = err instanceof ApiError && err.status === 409 ? "任务刚结束或队列已满，已保留你的输入" : err instanceof Error ? err.message : "插话失败";
      notify(msg, "error");
      return false;
    }
  }, [notify]);

  const cancelTask = useCallback(async (taskId: string) => {
    if (stateRef.current.demoMode) {
      cancelDemoRun(dispatch, taskId);
      notify("已停止演示任务", "info");
      return;
    }
    try {
      await api.cancelTask(taskId);
      notify("已发送停止信号", "info");
    } catch (err) {
      notify(err instanceof Error ? err.message : "取消任务失败", "error");
    }
  }, [notify]);

  const resolveApproval = useCallback(async (taskId: string, approvalId: string, approved: boolean, reason?: string) => {
    if (stateRef.current.demoMode) {
      const sid = stateRef.current.activeSessionId ?? "";
      const now = Math.floor(Date.now() / 1000);
      dispatch({
        type: "INGEST_ENVELOPE",
        envelope: {
          id: Date.now(),
          task_id: taskId,
          session_id: sid,
          event: {
            seq: 90,
            ts: now,
            task_id: taskId,
            turn: 3,
            type: "approval.decision",
            data: { approval_id: approvalId, approved, status: approved ? "approved" : "rejected", reason: reason ?? "" },
          },
        },
      });
      if (approvalId.startsWith("apr_demo_")) {
        dispatch({
          type: "INGEST_ENVELOPE",
          envelope: {
            id: Date.now() + 1,
            task_id: taskId,
            session_id: sid,
            event: {
              seq: 91,
              ts: now,
              task_id: taskId,
              turn: 3,
              type: "task.end",
              data: { status: "done", reason: approved ? "capability_approved" : "capability_rejected" },
            },
          },
        });
      }
      notify(approved ? "已批准执行（演示模式）" : "已拒绝操作（演示模式）", "info");
      return true;
    }
    try {
      const res = await api.decideApproval(approvalId, {
        task_id: taskId,
        decision: approved ? "approved" : "rejected",
        reason,
      });
      if (!res.accepted) {
        notify(res.note || "审批决策未被接受", "error");
        return false;
      }
      notify(approved ? "已批准操作，等待任务继续执行" : "已拒绝该高危操作", "success");
      return true;
    } catch (err) {
      notify(err instanceof Error ? err.message : "提交审批失败", "error");
      return false;
    }
  }, [notify]);

  const checkAndResumeTask = useCallback(async (taskId: string) => {
    if (stateRef.current.demoMode) {
      notify("演示模式仅模拟断点检查；连接本地后端后可从真实 Checkpoint 续跑", "info");
      return false;
    }
    try {
      const report = await api.resumeCheck(taskId);
      if (!report.resumable) {
        const why =
          report.note ||
          (Array.isArray(report.blockers) && report.blockers.length > 0 ? report.blockers.join("；") : "") ||
          report.reason ||
          "当前任务没有可恢复的 Checkpoint";
        notify(`无法续跑：${why}`, "error");
        return false;
      }
      const res = await api.resumeTask(taskId);
      if (!res.accepted) {
        notify(res.note || res.reason || "续跑请求未被接受", "error");
        return false;
      }
      if (stateRef.current.activeSessionId) void refreshSession(stateRef.current.activeSessionId);
      notify("已从最近 Checkpoint 排入续跑队列", "success");
      return true;
    } catch (err) {
      notify(err instanceof Error ? err.message : "续跑失败", "error");
      return false;
    }
  }, [notify, refreshSession]);

  const inspectTask = useCallback(async (taskId: string | null, openTab?: "trace" | "telemetry") => {
    dispatch({ type: "SET_INSPECTED_TASK", taskId });
    if (openTab) dispatch({ type: "TOGGLE_INSPECTOR", open: true, tab: openTab });
    if (!taskId || stateRef.current.demoMode) return;
    if ((stateRef.current.eventsByTask[taskId]?.length ?? 0) > 0) return;
    try {
      const res = await api.getTaskEvents(taskId, 0);
      if (res.events?.length) {
        dispatch({ type: "MERGE_TASK_EVENTS", taskId, events: res.events });
      }
    } catch { /* archived or unavailable */ }
  }, []);

  const jumpToHistoryTask = useCallback(async (sessionId: string, taskId: string) => {
    if (sessionId && sessionId !== stateRef.current.activeSessionId) {
      dispatch({ type: "SELECT_SESSION", sessionId });
    }
    await inspectTask(taskId, "trace");
  }, [inspectTask]);

  const exportTaskBundle = useCallback(async (taskId: string) => {
    try {
      let payload: Record<string, unknown>;
      if (stateRef.current.demoMode) {
        const allTasks = Object.values(stateRef.current.tasksBySession).flat();
        const task = allTasks.find((t) => t.task_id === taskId) ?? null;
        const sid = task?.session_id ?? stateRef.current.activeSessionId ?? "";
        const msgs = (stateRef.current.messagesBySession[sid] ?? []).filter((m) => m.task_id === taskId);
        const evs = stateRef.current.eventsByTask[taskId] ?? [];
        payload = {
          format: "loom.task.export.v1",
          exported_at: Math.floor(Date.now() / 1000),
          demo: true,
          task,
          messages: msgs,
          events: evs,
        };
      } else {
        payload = await api.exportTask(taskId);
      }
      const blob = new Blob([JSON.stringify(payload, null, 2)], { type: "application/json;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `${taskId}.loom-export.json`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
      notify(`已导出任务材料：${taskId}.loom-export.json`, "success");
      return true;
    } catch (err) {
      notify(err instanceof Error ? err.message : "导出任务失败", "error");
      return false;
    }
  }, [notify]);

  const searchHistory = useCallback(async (params: { q?: string; status?: string; workspace?: string }): Promise<HistorySearchResponse> => {
    if (stateRef.current.demoMode) {
      const q = (params.q ?? "").trim().toLowerCase();
      const statusFilter = (params.status ?? "").trim();
      const wsFilter = (params.workspace ?? "").trim();
      const rows = Object.entries(stateRef.current.tasksBySession).flatMap(([sid, list]) => {
        const sess = stateRef.current.sessions.find((s) => s.session_id === sid);
        const msgs = stateRef.current.messagesBySession[sid] ?? [];
        return list.map((t) => {
          const evs = stateRef.current.eventsByTask[t.task_id] ?? [];
          const ans = [...msgs].reverse().find((m) => m.task_id === t.task_id && m.role === "assistant")?.content ?? "";
          let promptTokens = 0;
          let completionTokens = 0;
          let toolCalls = 0;
          for (const e of evs) {
            if (e.event.type === "llm.usage") {
              promptTokens += Number(e.event.data.prompt_tokens ?? 0);
              completionTokens += Number(e.event.data.completion_tokens ?? 0);
            } else if (e.event.type === "tool.call") {
              toolCalls += 1;
            }
          }
          return {
            task_id: t.task_id,
            goal: t.goal,
            status: t.status,
            end_reason: t.end_reason ?? null,
            workspace: t.workspace || sess?.workspace || "",
            session_id: sid,
            created_at: t.created_at ?? 0,
            last_event_ts: t.ended_at ?? t.created_at ?? 0,
            turn: t.turn ?? 1,
            tool_calls: toolCalls,
            event_count: evs.length,
            has_error: t.status === "failed" || t.status === "error",
            prompt_tokens: promptTokens,
            completion_tokens: completionTokens,
            answer_preview: ans.slice(0, 140),
          };
        });
      });
      const filtered = rows
        .filter((r) => !statusFilter || r.status === statusFilter)
        .filter((r) => !wsFilter || r.workspace === wsFilter)
        .filter((r) => !q || r.goal.toLowerCase().includes(q) || r.answer_preview.toLowerCase().includes(q) || r.workspace.toLowerCase().includes(q))
        .sort((a, b) => b.last_event_ts - a.last_event_ts);
      return { ok: true, total: filtered.length, returned: filtered.length, truncated: false, items: filtered };
    }
    return api.searchHistory(params);
  }, []);

  const forkBranch = useCallback(async (sourceTaskId: string, fromSeq: number, goal: string, label: string, withSummary: boolean) => {
    const sid = stateRef.current.activeSessionId;
    if (!sid) return false;
    if (stateRef.current.demoMode) {
      const tid = runDemoTaskSimulation(dispatch, sid, goal, stateRef.current.selectedModel || "deepseek-reasoner");
      const existing = stateRef.current.branchesBySession[sid] ?? [];
      const parent = existing.find((b) => b.task_id === sourceTaskId);
      dispatch({
        type: "SET_SESSION_DATA",
        sessionId: sid,
        messages: stateRef.current.messagesBySession[sid] ?? [],
        tasks: stateRef.current.tasksBySession[sid] ?? [],
        branches: [
          ...existing,
          {
            node_id: `br-${Date.now()}`,
            session_id: sid,
            task_id: tid,
            parent_node_id: parent?.node_id ?? null,
            parent_task_id: sourceTaskId,
            from_seq: fromSeq,
            label: label || "新分支实验",
            summary: withSummary ? "已从原分支提取失败教训并注入新分支上下文" : null,
            created_at: Math.floor(Date.now() / 1000),
          },
        ],
      });
      notify("已创建分支并启动探索", "success");
      return true;
    }
    try {
      const workspace = stateRef.current.sessions.find((s) => s.session_id === sid)?.workspace;
      await api.branchTask({
        source_task_id: sourceTaskId,
        from_seq: fromSeq,
        session_id: sid,
        goal,
        workspace,
        label: label || undefined,
        mode: stateRef.current.mode,
        web_search: stateRef.current.webSearch,
        with_summary: withSummary,
        model: stateRef.current.selectedModel || undefined,
      });
      await refreshSession(sid);
      notify("分支任务已启动", "success");
      return true;
    } catch (err) {
      notify(err instanceof Error ? err.message : "创建分支失败", "error");
      return false;
    }
  }, [notify, refreshSession]);

  const submitAskUser = useCallback(async (taskId: string, askId: string, answers: Array<{ id: string; selected: string[]; custom?: string }>) => {
    if (stateRef.current.demoMode) {
      notify("回答已提交（演示模式）", "success");
      return;
    }
    try {
      await api.submitUserInput(taskId, { ask_id: askId, answers });
      notify("已提交澄清回复", "success");
    } catch (err) {
      notify(err instanceof Error ? err.message : "提交回复失败", "error");
    }
  }, [notify]);

  const restartMcpServer = useCallback(async (serverId: string) => {
    if (stateRef.current.demoMode) {
      notify(`MCP 服务「${serverId}」已热重启`, "success");
      return;
    }
    try {
      const res = await api.restartMcp(serverId);
      if (res.mcp) dispatch({ type: "SET_MCP", mcp: res.mcp });
      notify(`MCP「${serverId}」重启完成`, "success");
    } catch (err) {
      notify(err instanceof Error ? err.message : "MCP 重启失败", "error");
    }
  }, [notify]);

  const loadStats = useCallback(async (days: number) => {
    if (stateRef.current.demoMode) {
      dispatch({ type: "SET_STATS", stats: { ...DEMO_STATS, range: { days, since: DEMO_STATS.range.since } }, days });
      return;
    }
    try {
      const stats = await api.getStats(days);
      dispatch({ type: "SET_STATS", stats, days });
    } catch { /* ignore */ }
  }, []);

  const saveLlmSettings = useCallback(async (payload: Partial<LlmSettings> & { api_key?: string; clear_api_key?: boolean }) => {
    if (stateRef.current.demoMode) {
      const merged: LlmSettings = { ...(stateRef.current.llmSettings ?? DEMO_LLM_SETTINGS), ...payload };
      dispatch({ type: "SET_LLM_SETTINGS", settings: merged });
      if (payload.model) dispatch({ type: "SET_COMPOSER_PREF", selectedModel: payload.model });
      notify("模型配置已更新（演示模式）", "success");
      return true;
    }
    try {
      const saved = await api.putLlmSettings(payload);
      dispatch({ type: "SET_LLM_SETTINGS", settings: saved });
      if (saved.model) dispatch({ type: "SET_COMPOSER_PREF", selectedModel: saved.model });
      notify("模型配置已热生效", "success");
      return true;
    } catch (err) {
      notify(err instanceof Error ? err.message : "保存模型设置失败", "error");
      return false;
    }
  }, [notify]);

  const resetLlmSettings = useCallback(async () => {
    if (stateRef.current.demoMode) {
      dispatch({ type: "SET_LLM_SETTINGS", settings: DEMO_LLM_SETTINGS });
      notify("已恢复默认预设", "info");
      return true;
    }
    try {
      const saved = await api.resetLlmSettings();
      dispatch({ type: "SET_LLM_SETTINGS", settings: saved });
      notify("已回退至 .env 默认配置", "info");
      return true;
    } catch (err) {
      notify(err instanceof Error ? err.message : "重置失败", "error");
      return false;
    }
  }, [notify]);

  const setComposerPref = useCallback((patch: { mode?: PermissionMode; webSearch?: boolean; selectedModel?: string }) => {
    dispatch({ type: "SET_COMPOSER_PREF", ...patch });
    try {
      if (patch.mode !== undefined) localStorage.setItem("loom.pref.mode", patch.mode);
      if (patch.webSearch !== undefined) localStorage.setItem("loom.pref.webSearch", patch.webSearch ? "1" : "0");
      if (patch.selectedModel !== undefined) localStorage.setItem("loom.pref.model", patch.selectedModel);
    } catch { /* ignore */ }
  }, []);

  return (
    <AtelierContext.Provider
      value={{
        state,
        dispatch,
        notify,
        toggleTheme,
        enterDemoMode: hydrateDemo,
        connectLiveBackend,
        refreshSession,
        createSession,
        renameSession,
        updateSessionWorkspace,
        deleteSession,
        sendGoal,
        sendSteer,
        cancelTask,
        resolveApproval,
        checkAndResumeTask,
        inspectTask,
        jumpToHistoryTask,
        exportTaskBundle,
        searchHistory,
        forkBranch,
        submitAskUser,
        restartMcpServer,
        loadStats,
        saveLlmSettings,
        resetLlmSettings,
        setComposerPref,
      }}
    >
      {children}
    </AtelierContext.Provider>
  );
}

export function useAtelier() {
  const ctx = useContext(AtelierContext);
  if (!ctx) throw new Error("useAtelier must be used inside AtelierProvider");
  return ctx;
}

export function useActiveSessionBundle() {
  const { state } = useAtelier();
  const session = state.sessions.find((s) => s.session_id === state.activeSessionId) ?? null;
  const messages = session ? (state.messagesBySession[session.session_id] ?? []) : [];
  const tasks = session ? (state.tasksBySession[session.session_id] ?? []) : [];
  const branches = session ? (state.branchesBySession[session.session_id] ?? []) : [];
  const rootTasks = tasks.filter((t) => !t.parent_task_id);
  const activeRunningTask =
    [...rootTasks].reverse().find((t) => isTaskActive(t.status)) ??
    [...tasks].reverse().find((t) => isTaskActive(t.status)) ??
    null;
  const latestTask = activeRunningTask ?? rootTasks[rootTasks.length - 1] ?? tasks[tasks.length - 1] ?? null;
  const latestEvents = latestTask ? (state.eventsByTask[latestTask.task_id] ?? []) : [];
  const inspectedTask =
    (state.inspectedTaskId ? tasks.find((t) => t.task_id === state.inspectedTaskId) : null) ?? latestTask;
  const inspectedEvents = inspectedTask ? (state.eventsByTask[inspectedTask.task_id] ?? []) : [];
  const isInspectingCustomTask = Boolean(inspectedTask && latestTask && inspectedTask.task_id !== latestTask.task_id);
  const webSearchAvailable = state.health?.web_search ? state.health.web_search.available : true;
  return {
    session,
    messages,
    tasks,
    branches,
    activeRunningTask,
    latestTask,
    latestEvents,
    inspectedTask,
    inspectedEvents,
    isInspectingCustomTask,
    webSearchAvailable,
  };
}
