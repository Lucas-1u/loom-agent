import {
  createContext,
  useContext,
  useMemo,
  useReducer,
  type Dispatch,
  type ReactNode,
} from "react";
import type { EventEnvelope, PermissionModeData, SessionMode, TaskStatus } from "../../types/events";
import { SESSION_MODES } from "../../types/events";
import type { ApprovalItem, ConnectionState, ViewMode } from "../../types/chat";
import type { Message, Session, Task } from "./types";
import { workspaceKey } from "./workspace";
import { DEMO_ALLOWED } from "../../services/config";
import { DEMO_SEED } from "../../services/mock";
import type { GapInfo, StreamState } from "../../services/eventStream";
import type { LlmSettings } from "../../services/api";

/**
 * 应用运行模式
 *
 * ★ 真实后端优先，**绝不自动 fallback 到 mock**：
 *     checking  → 正在打 /api/health
 *     real      → 连上了，一切数据来自后端
 *     offline   → 连不上，显示「后端未启动」+ 重试 + 「查看演示数据」
 *     demo      → 用户**手动**点进来的，数据来自 mock，与真实数据完全隔离
 *
 *   为什么隔离？
 *     如果把演示数据写进同一个 store，用户会看到"假会话混在真会话里"，
 *     而且一旦切回真实模式，那些假数据会试图落到后端。
 */
export type AppMode = "checking" | "real" | "offline" | "demo";

/** 已终结的任务状态。到达之后不该被增量事件改回运行态。 */
const TERMINAL_STATUSES = new Set(["done", "aborted", "failed"]);

/**
 * 统一状态中心
 *
 * ★ 结构上分四层，对应 Session / Task / Message / Event：
 *
 *     sessions: Record<session_id, Session>
 *     tasks:    Record<task_id, Task>            ← 每个 Task 带 session_id
 *     messages: Record<session_id, Message[]>    ← 按会话归属
 *     events:   Record<task_id, EventEnvelope[]> ← 按任务归属
 *
 *   为什么不放在一个数组里？因为两个索引维度不同：
 *     · 聊天视图按 session 查消息
 *     · 执行流按 task 查事件
 *   用 Record 做索引，查询是 O(1)，也不用每次 filter 全表。
 *
 * ★ 铁律：**task_id 与 session_id 绝不混用**。
 *   Task 一定带 `session_id` 字段；Session 从不直接持有事件。
 */

// --------------------------------------------------------------------------- //
// State
// --------------------------------------------------------------------------- //
export interface LoomStore {
  // ---- UI ----
  viewMode: ViewMode;
  /** 运行模式：真实后端优先，演示需手动进入 */
  mode: AppMode;
  /** SSE 连接状态（真实模式下才有意义） */
  streamState: StreamState;
  /** 与后端的粗粒度连接状态（health 的结果） */
  connection: ConnectionState;
  model: string;
  /**
   * 下一条任务要用的权限模式（步骤 7）。
   *
   * ★ 这是**用户选择**，不是当前任务的真实模式。真实模式以后端
   *   `permission.mode` 事件为准（存在 taskModes 里）。两者分开，
   *   才能如实显示"我选的是 X，实际跑的是 Y"。
   */
  sessionMode: SessionMode;
  /** 每个任务实际生效的模式（来自 permission.mode 事件），按 task_id 索引 */
  taskModes: Record<string, PermissionModeData>;
  /**
   * 下一条任务是否允许联网搜索（对比表 #21）。
   *
   * ★ 与 sessionMode 同性质：这是**用户选择**，不是运行中任务的能力。
   *   真实生效与否由后端决定（不勾选 = 注册表里根本没有 web_search，
   *   模型看不到也调不到，纯服务端强制）。
   */
  webSearch: boolean;
  /**
   * 后端是否真的具备联网搜索能力（来自 /api/health 的 web_search.available）。
   *
   * ★ 默认 true：离线/演示模式不该把开关锁死，否则用户以为是自己配错了。
   *   只有后端明确回 available=false 才禁用。
   */
  webSearchReady: boolean;

  /**
   * 运行时模型配置（2026-12-13，右上角「模型配置」面板）。
   *
   * ★ 数据来自后端 `GET /api/settings/llm`，**永远不含 API Key 明文**
   *   （只有 `api_key_set: boolean`）。这是故意的：key 只在服务端内存里，
   *   前端既不需要也没法用它。
   * ★ null = 还没拉到 / 后端没启用（501）→ 模型选择器退回只读显示。
   */
  llm: LlmSettings | null;
  /**
   * 下一条任务用哪个模型（输入框右下角选的那个）。
   *
   * ★ 与 `sessionMode` / `webSearch` 同性质：改的是"下一条"。
   *   空字符串 = 用后端当前配置里的默认模型。
   */
  taskModel: string;

  /** 全局 SSE id 游标：去重基准 + 重连补发的 since */
  lastEventId: number;
  /** 收到的缺口通知（stream.gap），UI 据此提示"事件不完整" */
  gaps: GapInfo[];
  /**
   * 服务端发来过、但本地 `EVENT_TYPES` 没声明的事件类型（协议漂移）。
   *
   * ★ 和 `gaps` 的区别：gaps 是"没收到"，drift 是"收到了但我不认识"。
   *   后者**不会丢**（事件照常进执行流，走兜底卡片），这条只是让用户/开发者
   *   知道"前端清单落后于后端，该同步了"。
   *   没有它的话，新事件会静默地以丑陋的 JSON 卡片混在时间线里，没人会去查。
   */
  protocolDrift: string[];

  // ---- 数据 ----
  sessions: Record<string, Session>;
  tasks: Record<string, Task>;
  messages: Record<string, Message[]>;
  events: Record<string, EventEnvelope[]>;
  approvals: Record<string, ApprovalItem>;

  // ---- 选择 ----
  /** 当前会话（聊天视图展示它） */
  activeSessionId: string | null;
  /** 执行流当前聚焦的任务（必须属于 activeSessionId） */
  activeTaskId: string | null;

  // ---- 侧栏 UI 状态 ----
  /** 只记录「被折叠的」分组 —— 默认展开，不用记一大堆 true */
  collapsedGroups: Record<string, true>;
}

// --------------------------------------------------------------------------- //
// Actions
// --------------------------------------------------------------------------- //
export type LoomAction =
  | { type: "SET_VIEW"; view: ViewMode }
  | { type: "SET_MODE"; mode: AppMode }
  | { type: "SET_STREAM_STATE"; state: StreamState }
  | { type: "SET_CONNECTION"; connection: ConnectionState }
  | { type: "SET_MODEL"; model: string }
  /** 运行时模型配置（供应商 / base_url / 预设模型 / key 是否已填） */
  | { type: "SET_LLM"; llm: LlmSettings | null }
  /** 下一条任务用哪个模型；空串 = 用后端当前默认 */
  | { type: "SET_TASK_MODEL"; model: string }
  | { type: "CREATE_SESSION"; session: Session }
  | { type: "SET_ACTIVE_SESSION"; sessionId: string }
  | { type: "SET_ACTIVE_TASK"; taskId: string | null }
  | { type: "TOGGLE_GROUP"; key: string }
  | { type: "SET_SESSION_WORKSPACE"; sessionId: string; path: string }
  | { type: "SET_SESSION_TITLE"; sessionId: string; title: string }
  /** 开始一次任务：登记 Task + 落一条 user Message */
  | { type: "START_TASK"; task: Task; userMessage: Message }
  | { type: "APPEND_EVENT"; event: EventEnvelope }
  /** ★ 带全局 id 的事件写入（SSE 用）。id 已见过则整体丢弃。 */
  | { type: "APPEND_STREAM_EVENT"; sseId: number; event: EventEnvelope }
  | { type: "APPEND_MESSAGES"; sessionId: string; messages: Message[] }
  /** 用后端列表**合并**任务（不删本地新增的，终态不被降级） */
  | { type: "UPSERT_TASKS"; tasks: Task[] }
  /**
   * 改任务状态。
   * `authoritative=true` 表示这是 `getTask()` 拉回来的权威状态 ——
   * 允许它纠正本地误判；否则（增量事件）不得把终态改回运行态。
   */
  | { type: "SET_TASK_STATUS"; taskId: string; status: TaskStatus; authoritative?: boolean }
  /** 用后端 Session 列表覆盖本地（真实来源是后端） */
  | { type: "HYDRATE_SESSIONS"; sessions: Session[] }
  | { type: "MARK_GAP"; gap: GapInfo }
  | { type: "CLEAR_GAPS" }
  /** 记录一种"后端发了、前端没声明"的事件类型（去重，只留最近 20 种） */
  | { type: "MARK_UNKNOWN_EVENT"; eventType: string }
  | { type: "SET_APPROVAL_SUBMITTING"; approvalId: string; submitting: boolean }
  | { type: "RESOLVE_APPROVAL"; approvalId: string; status: "approved" | "rejected" | "expired" }
  | { type: "ENTER_DEMO" }
  | { type: "EXIT_DEMO" }
  /** 步骤 7：改"下一条任务"的权限模式（不改变正在跑的任务） */
  | { type: "SET_SESSION_MODE"; mode: SessionMode }
  | { type: "SET_WEB_SEARCH"; enabled: boolean }
  | { type: "SET_WEB_SEARCH_READY"; ready: boolean }
  /**
   * 会话已在后端删除成功：把本地这条连同它的任务/消息一并摘掉。
   * ★ 只在后端确认删除后才 dispatch —— 前端不预删，避免"删失败但界面已经没了"。
   */
  | { type: "DELETE_SESSION"; sessionId: string };

// --------------------------------------------------------------------------- //
// 初始状态
// --------------------------------------------------------------------------- //
export function emptyStore(): LoomStore {
  return {
    viewMode: "chat",
    mode: "checking",
    streamState: "closed",
    connection: "idle",
    model: "",
    sessionMode: "workspace-write",
    taskModes: {},
    webSearch: false,
    webSearchReady: true,
    llm: null,
    taskModel: "",
    lastEventId: 0,
    gaps: [],
    protocolDrift: [],
    sessions: {},
    tasks: {},
    messages: {},
    events: {},
    approvals: {},
    activeSessionId: null,
    activeTaskId: null,
    collapsedGroups: {},
  };
}

/**
 * 权限模式选择的本地持久化（步骤 7）
 *
 * ★ 为什么持久化：这是用户的"工作偏好"。每次刷新都退回 workspace-write，
 *   会让「我上次特意选了只读」这件事静默失效 —— 而只读失效恰好是安全相关的。
 * ★ 为什么用 try/catch：隐私模式下 localStorage 会抛异常，不能让它拖垮首屏。
 */
const MODE_STORAGE_KEY = "loom.sessionMode";
// ★ 直接用类型模块里的运行时清单，不在这里另抄一份 ——
//   抄一份就等于有第二个真相：补 desktop 时这里忘了改，刷新后选择会被静默重置。
const VALID_MODES: readonly string[] = SESSION_MODES;

function loadSessionMode(): SessionMode {
  try {
    const raw = window.localStorage.getItem(MODE_STORAGE_KEY);
    if (raw && VALID_MODES.includes(raw)) return raw as SessionMode;
  } catch {
    /* 存储不可用时按默认处理，不报错 */
  }
  return "workspace-write";
}

export function saveSessionMode(mode: SessionMode): void {
  try {
    window.localStorage.setItem(MODE_STORAGE_KEY, mode);
  } catch {
    /* 忽略：持久化失败不影响本次会话 */
  }
}

/**
 * 联网搜索开关的本地持久化（对比表 #21）
 *
 * ★ 与权限模式同理，这是工作偏好。默认 **关**：不勾选时后端注册表里
 *   根本没有 web_search 工具，与历史行为一致（不偷偷往外发请求）。
 */
const WEB_SEARCH_STORAGE_KEY = "loom.webSearch";

function loadWebSearch(): boolean {
  try {
    return window.localStorage.getItem(WEB_SEARCH_STORAGE_KEY) === "1";
  } catch {
    return false;
  }
}

export function saveWebSearch(enabled: boolean): void {
  try {
    window.localStorage.setItem(WEB_SEARCH_STORAGE_KEY, enabled ? "1" : "0");
  } catch {
    /* 忽略：持久化失败不影响本次会话 */
  }
}

function makeInitialState(): LoomStore {
  const q = new URLSearchParams(window.location.search);
  const view: ViewMode = q.get("view") === "execution" ? "execution" : "chat";

  // ★ 默认永远是"检查中"的空状态 —— 要不要进演示模式由用户点，不由代码决定。
  //   `?demo=1` 留给截图/离线预览用（仍算"手动"）。
  if (q.get("demo") === "1" && DEMO_ALLOWED) {
    return {
      ...emptyStore(), ...DEMO_SEED(), viewMode: view, mode: "demo",
      collapsedGroups: {}, webSearch: loadWebSearch(),
    };
  }

  return {
    ...emptyStore(), viewMode: view,
    sessionMode: loadSessionMode(), webSearch: loadWebSearch(),
  };
}

// --------------------------------------------------------------------------- //
// 内部工具
// --------------------------------------------------------------------------- //
/** 按 seq 合并去重（幂等：SSE 重连重复推送不会重复渲染） */
export function mergeEvents(existing: EventEnvelope[], incoming: EventEnvelope[]): EventEnvelope[] {
  if (!incoming.length) return existing;

  // ---- O(1) 单条事件快路径（高频 SSE delta 默认走这里）----
  if (incoming.length === 1) {
    const ev = incoming[0];
    const n = existing.length;
    if (n === 0) return [ev];

    const lastSeq = existing[n - 1].seq;
    if (ev.seq > lastSeq) {
      // 单调递增：不建 Set、不排序，直接尾部追加
      return [...existing, ev];
    }
    if (ev.seq === lastSeq) {
      // 尾部重复：O(1) 返回原引用
      return existing;
    }

    // 乱序/补发：existing 保持按 seq 严格递增，O(log N) 二分查找定位
    let lo = 0;
    let hi = n - 1;
    while (lo <= hi) {
      const mid = (lo + hi) >>> 1;
      const midSeq = existing[mid].seq;
      if (midSeq === ev.seq) return existing; // 重复事件
      if (midSeq < ev.seq) lo = mid + 1;
      else hi = mid - 1;
    }
    return [...existing.slice(0, lo), ev, ...existing.slice(lo)];
  }

  // ---- 批量路径（历史回填 / 断线重连补发）----
  const seen = new Set(existing.map((e) => e.seq));
  const added: EventEnvelope[] = [];
  let addedSorted = true;
  let prevAddedSeq = -Infinity;

  for (const e of incoming) {
    if (seen.has(e.seq)) continue;
    seen.add(e.seq);
    if (e.seq <= prevAddedSeq) addedSorted = false;
    prevAddedSeq = e.seq;
    added.push(e);
  }
  if (!added.length) return existing; // 引用不变 → 避免无谓重渲染

  if (addedSorted && (existing.length === 0 || added[0].seq > existing[existing.length - 1].seq)) {
    return [...existing, ...added];
  }
  return [...existing, ...added].sort((a, b) => a.seq - b.seq);
}

/** O(1) 增量将单条事件投影到 Task；若任务字段未变化则返回原引用 */
export function applyEventToTask(task: Task, ev: EventEnvelope): Task {
  const prevTurn = task.turn ?? 0;
  const prevEndReason = task.end_reason ?? "";
  const prevResult = task.result ?? "";

  let status: TaskStatus = task.status;
  let endReason = prevEndReason;
  let result = prevResult;
  let endedAt = task.ended_at;
  let turn = ev.turn > prevTurn ? ev.turn : prevTurn;

  if (ev.type === "approval.request") {
    status = "awaiting_approval";
  } else if (ev.type === "approval.decision") {
    status = "running";
  } else if (ev.type === "final_answer") {
    const d = ev.data as { text?: string };
    if (d.text) result = d.text;
  } else if (ev.type === "task.end") {
    const d = ev.data as { status?: TaskStatus; reason?: string; answer?: string };
    status = d.status ?? status;
    endReason = d.reason ?? endReason;
    if (d.answer) result = d.answer;
    endedAt = ev.ts;
  }

  if (
    status === task.status &&
    endReason === prevEndReason &&
    result === prevResult &&
    endedAt === task.ended_at &&
    turn === prevTurn
  ) {
    return task;
  }
  return { ...task, status, end_reason: endReason, result, ended_at: endedAt, turn };
}

/** 从事件流全量重算任务状态（乱序补发或初始化回放用） */
export function taskFromEvents(task: Task, events: EventEnvelope[]): Task {
  let cur = task;
  for (const ev of events) {
    cur = applyEventToTask(cur, ev);
  }
  return cur;
}

/** 从事件派生一条聊天消息（final_answer → assistant；user.steer → user 插话气泡） */
function chatMessageFrom(ev: EventEnvelope, sessionId: string): Message | null {
  if (ev.type === "final_answer") {
    const text = String((ev.data as { text?: string }).text ?? "").trim();
    if (!text) return null;
    return {
      message_id: `m_${ev.task_id}_final`,
      session_id: sessionId,
      task_id: ev.task_id,
      role: "assistant",
      content: text,
      created_at: ev.ts,
    };
  }
  if (ev.type === "user.steer") {
    const d = ev.data as { steer_id?: string; text?: string };
    const text = String(d.text ?? "").trim();
    if (!text) return null;
    const sid = String(d.steer_id || ev.seq);
    return {
      message_id: `m_${ev.task_id}_steer_${sid}`,
      session_id: sessionId,
      task_id: ev.task_id,
      role: "user",
      kind: "steer",
      content: text,
      created_at: ev.ts,
    };
  }
  return null;
}

/** 会话活动时间推进（用于侧栏排序与分组排序） */
function touchSession(sessions: Record<string, Session>, sessionId: string, ts: number) {
  const s = sessions[sessionId];
  if (!s || ts <= s.updated_at) return sessions;
  return { ...sessions, [sessionId]: { ...s, updated_at: ts } };
}

// --------------------------------------------------------------------------- //
// Reducer
// --------------------------------------------------------------------------- //
/**
 * ★ 导出给单元测试用（scripts/test-session-isolation.mjs）。
 *   它是纯函数：给定 state + action 返回新 state，不碰 DOM / 网络，
 *   所以可以脱离 React 直接验证"切会话不会串线"。
 */
export function reducer(state: LoomStore, action: LoomAction): LoomStore {
  switch (action.type) {
    case "SET_VIEW":
      // ★ 只改渲染模式。不碰 sessions / tasks / messages / events。
      return { ...state, viewMode: action.view };

    case "SET_MODE":
      return { ...state, mode: action.mode };

    case "SET_STREAM_STATE":
      return { ...state, streamState: action.state };

    case "MARK_GAP":
      // 缺口要留着让用户看见，不能悄悄吞掉
      return { ...state, gaps: [...state.gaps, action.gap].slice(-20) };

    case "CLEAR_GAPS":
      return { ...state, gaps: [] };

    case "MARK_UNKNOWN_EVENT": {
      // ★ 去重：同一种类型只记一次（SSE 层已经按会话去重，这里再兜一层 —— reducer 是纯函数，
      //   可能被别处直接 dispatch，不能假设上游已经去过重）。
      if (state.protocolDrift.includes(action.eventType)) return state;
      return {
        ...state,
        protocolDrift: [...state.protocolDrift, action.eventType].slice(-20),
      };
    }

    case "ENTER_DEMO": {
      // ★ 演示模式与真实数据隔离：进去时**整个换掉**，不是叠加
      const seeded = DEMO_SEED();
      // ★ 但权限模式是用户偏好，不属于"会话数据"，进出演示都不该被重置
      return { ...emptyStore(), ...seeded, viewMode: state.viewMode, mode: "demo",
               sessionMode: state.sessionMode };
    }

    case "EXIT_DEMO":
      // 退出时同样整个清空 —— 演示数据绝不带进真实模式
      return { ...emptyStore(), viewMode: state.viewMode, mode: "checking",
               sessionMode: state.sessionMode };

    case "SET_SESSION_MODE":
      // 只改"下一条任务"的选择；正在跑的任务不受影响（它的模式已经广播过了）
      return { ...state, sessionMode: action.mode };

    case "SET_WEB_SEARCH":
      // 同上：只影响下一条任务
      return { ...state, webSearch: action.enabled };

    case "SET_WEB_SEARCH_READY":
      // 后端能力探测结果（available=false → 开关禁用）
      return { ...state, webSearchReady: action.ready };

    case "SET_CONNECTION":
      return { ...state, connection: action.connection };

    case "SET_MODEL":
      return { ...state, model: action.model };

    case "SET_LLM": {
      const llm = action.llm;
      // 配置换了（或换了供应商）→ 之前选的模型可能已经不在候选里了。
      // 不清理的话，输入框右下角会显示一个"服务器根本不认识"的模型名。
      const stillValid = !!llm && (
        !state.taskModel || (llm.preset_models ?? []).includes(state.taskModel)
      );
      return {
        ...state,
        llm,
        taskModel: stillValid ? state.taskModel : "",
      };
    }

    case "SET_TASK_MODEL":
      return { ...state, taskModel: action.model };

    case "CREATE_SESSION": {
      const s = action.session;
      const key = workspaceKey(s.workspace_path);
      return {
        ...state,
        sessions: { ...state.sessions, [s.session_id]: s },
        messages: { ...state.messages, [s.session_id]: [] },
        activeSessionId: s.session_id,
        activeTaskId: null,
        // 新会话所在的组要自动展开（任务书 §3.3）
        collapsedGroups: { ...state.collapsedGroups, [key]: undefined as never },
      };
    }

    case "SET_ACTIVE_SESSION": {
      const target = state.sessions[action.sessionId];
      if (!target) return state;

      // 切会话时，执行流默认看该会话的最后一个任务
      const ownTasks = Object.values(state.tasks)
        .filter((t) => t.session_id === action.sessionId)
        .sort((a, b) => a.started_at - b.started_at);
      const lastTaskId = ownTasks.length ? ownTasks[ownTasks.length - 1].task_id : null;

      return {
        ...state,
        activeSessionId: action.sessionId,
        activeTaskId: lastTaskId,
      };
    }

    case "SET_ACTIVE_TASK": {
      // 只允许切到当前会话自己的任务
      if (action.taskId) {
        const t = state.tasks[action.taskId];
        if (!t || t.session_id !== state.activeSessionId) return state;
      }
      return { ...state, activeTaskId: action.taskId };
    }

    case "TOGGLE_GROUP": {
      const next = { ...state.collapsedGroups };
      if (next[action.key]) delete next[action.key];
      else next[action.key] = true;
      return { ...state, collapsedGroups: next };
    }

    case "SET_SESSION_WORKSPACE": {
      const s = state.sessions[action.sessionId];
      if (!s) return state;
      return {
        ...state,
        sessions: {
          ...state.sessions,
          [action.sessionId]: {
            ...s,
            workspace_path: action.path,
            updated_at: Date.now() / 1000,
          },
        },
      };
    }

    case "SET_SESSION_TITLE": {
      const s = state.sessions[action.sessionId];
      if (!s) return state;
      return {
        ...state,
        sessions: { ...state.sessions, [action.sessionId]: { ...s, title: action.title } },
      };
    }

    case "START_TASK": {
      const { task, userMessage } = action;
      const prevMsgs = state.messages[task.session_id] ?? [];
      return {
        ...state,
        tasks: { ...state.tasks, [task.task_id]: task },
        messages: {
          ...state.messages,
          [task.session_id]: [...prevMsgs, userMessage],
        },
        events: { ...state.events, [task.task_id]: [] },
        sessions: touchSession(state.sessions, task.session_id, userMessage.created_at),
        activeSessionId: task.session_id,
        activeTaskId: task.task_id,
      };
    }

    case "APPEND_EVENT": {
      const ev = action.event;
      const task = state.tasks[ev.task_id];

      // 事件必须能归属到一个已知 Task —— 否则丢弃（可能是上一轮遗留的流）
      if (!task) return state;

      const prev = state.events[ev.task_id] ?? [];
      const isTailAppend = prev.length === 0 || ev.seq > prev[prev.length - 1].seq;
      const merged = mergeEvents(prev, [ev]);
      if (merged === prev) return state; // 重复事件

      // 尾部单调追加走 O(1) 增量状态更新；乱序插入才从头重放保证最终状态一致
      const nextTask = isTailAppend ? applyEventToTask(task, ev) : taskFromEvents(task, merged);
      const next: LoomStore = {
        ...state,
        events: { ...state.events, [ev.task_id]: merged },
        tasks: nextTask === task ? state.tasks : { ...state.tasks, [ev.task_id]: nextTask },
        sessions: touchSession(state.sessions, task.session_id, ev.ts),
      };

      // final_answer / user.steer → 落聊天消息（按 message_id 幂等去重）
      const msg = chatMessageFrom(ev, task.session_id);
      if (msg) {
        const list = next.messages[task.session_id] ?? [];
        if (!list.some((m) => m.message_id === msg.message_id)) {
          next.messages = { ...next.messages, [task.session_id]: [...list, msg] };
        }
      }

      // 审批事件 → 维护审批表（★ 必须带 session/task 关联，否则切会话会串台）
      if (ev.type === "approval.request") {
        const d = ev.data as Record<string, unknown>;
        const id = String(d.approval_id ?? "");
        if (id) {
          next.approvals = {
            ...next.approvals,
            [id]: {
              ...(d as unknown as ApprovalItem),
              session_id: task.session_id,
              task_id: ev.task_id,
              submitting: false,
            },
          };
        }
      } else if (ev.type === "approval.decision" || ev.type === "approval.expired") {
        const d = ev.data as Record<string, unknown>;
        const id = String(d.approval_id ?? "");
        if (id && next.approvals[id]) {
          next.approvals = {
            ...next.approvals,
            [id]: {
              ...next.approvals[id],
              submitting: false,
              resolved: (d.status as "approved" | "rejected" | "expired") ?? undefined,
            },
          };
        }
      }

      // 步骤 7：权限模式事件 → 记录这个任务**实际**生效的模式。
      // ★ 不拿它覆盖 sessionMode：那是"下一条任务的用户选择"，
      //   两者语义不同。UI 靠对比这两个值发现"我选只读但实际是 workspace-write"。
      if (ev.type === "permission.mode") {
        const d = ev.data as unknown as PermissionModeData;
        if (d && typeof d.mode === "string") {
          next.taskModes = { ...next.taskModes, [ev.task_id]: d };
        }
      }

      return next;
    }

    case "APPEND_STREAM_EVENT": {
      /**
       * SSE 专用入口：先用**全局 id** 挡掉重复投递。
       *
       * 为什么不能只靠 (task_id, seq)？
       *   两者都要用，但职责不同：
       *     全局 id  → 断线重连补发时可能整段重来，用它快速挡掉
       *     (task, seq) → 单任务内部的事件缺口检测（seq 是连续编号）
       *
       * 这里先做全局 id 判断，再交给 APPEND_EVENT 做 (task, seq) 去重。
       */
      if (action.sseId > 0 && action.sseId <= state.lastEventId) {
        return state;                       // 重复投递
      }
      const next = reducer(state, { type: "APPEND_EVENT", event: action.event });
      if (next === state) {
        // 事件被 (task, seq) 判重了，但游标仍要前进，否则下次重连还会补发它
        return action.sseId > state.lastEventId
          ? { ...state, lastEventId: action.sseId }
          : state;
      }
      return action.sseId > next.lastEventId
        ? { ...next, lastEventId: action.sseId }
        : next;
    }

    case "UPSERT_TASKS": {
      /**
       * 合并后端任务列表。
       *
       * ★ 不能直接覆盖：本地可能有刚提交、后端列表还没收录的任务；
       *   也不能让列表里的旧状态把本地终态降级（列表可能略滞后）。
       */
      const tasks = { ...state.tasks };
      for (const incoming of action.tasks) {
        const prev = tasks[incoming.task_id];
        if (!prev) {
          tasks[incoming.task_id] = incoming;
          continue;
        }
        const prevTerminal = TERMINAL_STATUSES.has(prev.status);
        const nextTerminal = TERMINAL_STATUSES.has(incoming.status);
        // 本地已终态、列表还不是 → 保留本地（列表滞后）
        if (prevTerminal && !nextTerminal) continue;
        tasks[incoming.task_id] = { ...prev, ...incoming };
      }
      return { ...state, tasks };
    }

    case "SET_TASK_STATUS": {
      const prev = state.tasks[action.taskId];
      if (!prev) return state;

      // ★ 终态保护：增量事件不得把已终态改回运行态；
      //   但 authoritative（getTask）允许纠正 —— 例如本地误判成 done，
      //   而服务端说是 failed，应该听服务端的。
      if (!action.authoritative) {
        if (TERMINAL_STATUSES.has(prev.status) && !TERMINAL_STATUSES.has(action.status)) {
          return state;
        }
      }
      if (prev.status === action.status) return state;
      return {
        ...state,
        tasks: { ...state.tasks, [action.taskId]: { ...prev, status: action.status } },
      };
    }

    case "HYDRATE_SESSIONS": {
      /**
       * 后端是 Session 的权威来源。这里**覆盖**本地会话表，
       * 但保留本地选中的 activeSessionId（如果它还在）。
       */
      const sessions: Record<string, Session> = {};
      const messages = { ...state.messages };
      for (const s of action.sessions) {
        sessions[s.session_id] = s;
        if (!messages[s.session_id]) messages[s.session_id] = [];
      }
      const stillThere =
        state.activeSessionId !== null && sessions[state.activeSessionId] !== undefined;
      return {
        ...state,
        sessions,
        messages,
        activeSessionId: stillThere ? state.activeSessionId : null,
        activeTaskId: stillThere ? state.activeTaskId : null,
      };
    }

    case "DELETE_SESSION": {
      /**
       * 后端已确认删除，这里做本地清理。
       *
       * ★ 不能只删 `sessions` 里那一条：tasks / messages / taskModes
       *   都是按 session 归属的，留着会变成"会话没了但任务还在列表里"的内存残留。
       * ★ 若删的正是当前选中会话，退回剩下最近更新的那个（没有就 null）。
       */
      const sid = action.sessionId;
      const sessions = { ...state.sessions };
      delete sessions[sid];

      const tasks: Record<string, Task> = {};
      for (const [tid, t] of Object.entries(state.tasks)) {
        if (t.session_id !== sid) tasks[tid] = t;
      }

      const messages = { ...state.messages };
      delete messages[sid];

      const taskModes = { ...state.taskModes };
      for (const [tid, t] of Object.entries(state.tasks)) {
        if (t.session_id === sid) delete taskModes[tid];
      }

      let activeSessionId = state.activeSessionId;
      let activeTaskId = state.activeTaskId;
      if (activeSessionId === sid) {
        const rest = Object.values(sessions).sort((a, b) => b.updated_at - a.updated_at);
        activeSessionId = rest.length > 0 ? rest[0].session_id : null;
        activeTaskId = null;
      }

      return { ...state, sessions, tasks, messages, taskModes, activeSessionId, activeTaskId };
    }

    case "APPEND_MESSAGES": {
      const prev = state.messages[action.sessionId] ?? [];
      const seen = new Set(prev.map((m) => m.message_id));
      const added = action.messages.filter((m) => !seen.has(m.message_id));
      if (!added.length) return state;
      return {
        ...state,
        messages: {
          ...state.messages,
          [action.sessionId]: [...prev, ...added].sort((a, b) => a.created_at - b.created_at),
        },
      };
    }

    case "SET_APPROVAL_SUBMITTING": {
      const item = state.approvals[action.approvalId];
      if (!item) return state;
      return {
        ...state,
        approvals: {
          ...state.approvals,
          [action.approvalId]: { ...item, submitting: action.submitting },
        },
      };
    }

    case "RESOLVE_APPROVAL": {
      const item = state.approvals[action.approvalId];
      if (!item) return state;
      return {
        ...state,
        approvals: {
          ...state.approvals,
          [action.approvalId]: { ...item, submitting: false, resolved: action.status },
        },
      };
    }

    default:
      return state;
  }
}

// --------------------------------------------------------------------------- //
// Context
// --------------------------------------------------------------------------- //
interface LoomContextValue {
  state: LoomStore;
  dispatch: Dispatch<LoomAction>;
}

const LoomContext = createContext<LoomContextValue | null>(null);

export function LoomProvider({ children }: { children: ReactNode }) {
  const [state, dispatch] = useReducer(reducer, undefined, makeInitialState);
  const value = useMemo(() => ({ state, dispatch }), [state]);
  return <LoomContext.Provider value={value}>{children}</LoomContext.Provider>;
}

export function useLoom(): LoomContextValue {
  const ctx = useContext(LoomContext);
  if (!ctx) throw new Error("useLoom 必须在 <LoomProvider> 内部使用");
  return ctx;
}

/** 当前会话对象 */
export function useActiveSession(): Session | null {
  const { state } = useLoom();
  return state.activeSessionId ? state.sessions[state.activeSessionId] ?? null : null;
}

/** 当前会话的消息（正序） */
export function useActiveMessages(): Message[] {
  const { state } = useLoom();
  const id = state.activeSessionId;
  // ★ 必须无条件调用 useMemo：早退 `if (!id) return []` 会让 Hook 数量随状态变化，
  //   React 会报 "change in the order of Hooks"。空值判断放在回调内部。
  return useMemo(() => {
    if (!id) return [];
    return [...(state.messages[id] ?? [])].sort((a, b) => a.created_at - b.created_at);
  }, [state.messages, id]);
}

/** 当前执行流聚焦的任务 */
export function useActiveTask(): Task | null {
  const { state } = useLoom();
  return state.activeTaskId ? state.tasks[state.activeTaskId] ?? null : null;
}

/**
 * 当前任务的 token 累计（对比表 #4）。
 *
 * ★ 为什么从事件取而不是从任务快照取：
 *   快照要等 /api/tasks 刷新（或任务结束时落盘）才更新，而 llm.usage 事件
 *   是 SSE 实时到的。顶部要显示"现在烧了多少"，只能走事件。
 * ★ 为什么取**最后一条**而不是把每条加起来：
 *   事件里带了任务累计（total_*），服务端已经算好了。前端再加一遍，
 *   一旦漏收一条（重连补发、去重）就会永久偏差。
 */
export interface TokenUsage {
  prompt: number;
  completion: number;
  reasoning: number;
  cached: number;
  calls: number;
}

export function useActiveUsage(): TokenUsage | null {
  const events = useActiveEvents();
  return useMemo(() => {
    for (let i = events.length - 1; i >= 0; i--) {
      const e = events[i];
      if (e.type !== "llm.usage") continue;
      const d = (e.data || {}) as Record<string, unknown>;
      const n = (k: string) => Number(d[k] ?? 0) || 0;
      return {
        // 兼容只有单次字段的旧事件（没有 total_* 时退回单次值）
        prompt: n("total_prompt_tokens") || n("prompt_tokens"),
        completion: n("total_completion_tokens") || n("completion_tokens"),
        reasoning: n("total_reasoning_tokens") || n("reasoning_tokens"),
        cached: n("total_cached_tokens") || n("cached_tokens"),
        calls: n("total_calls") || 1,
      };
    }
    return null;
  }, [events]);
}

const EMPTY_EVENTS: EventEnvelope[] = [];

/** 当前任务的事件（正序；store 内已按 seq 严格有序维护） */
export function useActiveEvents(): EventEnvelope[] {
  const { state } = useLoom();
  const id = state.activeTaskId;
  return (id ? state.events[id] : undefined) ?? EMPTY_EVENTS;
}

/** 当前会话的任务列表（正序） */
export function useActiveTasks(): Task[] {
  const { state } = useLoom();
  const sid = state.activeSessionId;
  return useMemo(() => {
    if (!sid) return [];
    return Object.values(state.tasks)
      .filter((t) => t.session_id === sid)
      .sort((a, b) => a.started_at - b.started_at);
  }, [state.tasks, sid]);
}
