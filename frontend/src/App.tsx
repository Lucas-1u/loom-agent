import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AppHeader } from "./components/AppHeader";
import { ChatView } from "./components/ChatView";
import { ExecutionFlowView } from "./components/ExecutionFlowView";
import { SessionSidebar } from "./components/SessionSidebar";
import { BranchBar } from "./components/BranchBar";
import { TaskComposer } from "./components/TaskComposer";
import { WorkspaceSelector } from "./components/WorkspaceSelector";
import { BackendBanner } from "./components/BackendBanner";
import { ModelSettingsPanel } from "./components/ModelSettingsPanel";
import {
  saveSessionMode,
  saveWebSearch,
  useActiveEvents,
  useActiveMessages,
  useActiveSession,
  useActiveTask,
  useActiveTasks,
  useActiveUsage,
  useLoom,
} from "./features/session/store";
import { disambiguateGroupLabels, groupSessionsByWorkspace } from "./features/session/selectors";
import { deriveRunHint } from "./features/events/runHint";
import type { Session } from "./features/session/types";
import * as api from "./services/api";
import { DEMO_ALLOWED } from "./services/config";
import { openEventStream, type GapInfo, type StreamEvent } from "./services/eventStream";

/**
 * 应用外壳
 *
 * ★ 启动顺序（真实后端优先）
 *   1. mode="checking" → 打 /api/health
 *   2. 通 → mode="real"：拉会话列表 → 选中第一个 → 拉消息与任务 → 连 SSE
 *   3. 不通 → mode="offline"：显示「后端未启动」+ 重试 + 查看演示数据
 *
 *   **绝不自动进演示模式。** 演示是用户点的，而且和真实数据完全隔离。
 */
export default function App() {
  const { state, dispatch } = useLoom();

  const session = useActiveSession();
  const messages = useActiveMessages();
  const task = useActiveTask();
  const events = useActiveEvents();
  const tasks = useActiveTasks();

  const [banner, setBanner] = useState<string>("");
  /** 模型配置面板是否打开（右上角齿轮 / 「填 Key」快捷入口） */
  const [settingsOpen, setSettingsOpen] = useState(false);
  /** Wave 2：运行中插话提交中状态 */
  const [steering, setSteering] = useState(false);
  /** 当前工作区可用技能（供输入框 `/` 斜杠选择） */
  const [skills, setSkills] = useState<api.SkillItem[]>([]);

  // ------------------------------------------------------------------ //
  // 派生
  // ------------------------------------------------------------------ //
  const groups = useMemo(
    () => disambiguateGroupLabels(groupSessionsByWorkspace(Object.values(state.sessions))),
    [state.sessions],
  );

  const runHint = useMemo(
    () => deriveRunHint(events, task?.status ?? "created"),
    [events, task],
  );

  const pendingApprovals = useMemo(
    () =>
      Object.values(state.approvals).filter(
        (a) => a.session_id === state.activeSessionId && !a.resolved,
      ),
    [state.approvals, state.activeSessionId],
  );

  const runningSessionIds = useMemo(() => {
    const set = new Set<string>();
    for (const t of Object.values(state.tasks)) {
      if (t.status === "running" || t.status === "awaiting_approval") set.add(t.session_id);
    }
    return set;
  }, [state.tasks]);

  const busy = task?.status === "running" || task?.status === "awaiting_approval";
  /** 该会话已经有任务 → 工作目录锁定（历史归属不可改） */
  const workspaceLocked = state.mode === "real" && tasks.length > 0;

  // ------------------------------------------------------------------ //
  // ① 启动：健康检查 + 加载会话
  // ------------------------------------------------------------------ //
  const boot = useCallback(async () => {
    dispatch({ type: "SET_MODE", mode: "checking" });
    dispatch({ type: "SET_CONNECTION", connection: "connecting" });
    setBanner("");

    try {
      const h = await api.health();
      dispatch({ type: "SET_MODE", mode: "real" });
      dispatch({ type: "SET_CONNECTION", connection: "connected" });
      if (h.model) dispatch({ type: "SET_MODEL", model: h.model });
      // 对比表 #21：后端没配搜索密钥就禁用开关（避免"勾了但搜不到"）
      if (h.web_search) {
        dispatch({ type: "SET_WEB_SEARCH_READY", ready: h.web_search.available });
      }
      // 模型配置（供应商 / 候选模型 / key 是否已填）。
      // ★ 单独一次请求 + 单独 catch：老后端没有这个路由（404）时，
      //   不能让整个 boot 挂掉 —— 否则界面会退回"后端未启动"，
      //   而实际上服务是好的。拿不到就当作"不支持运行时切换"。
      try {
        const llm = await api.getLlmSettings();
        dispatch({ type: "SET_LLM", llm });
        if (llm.model) dispatch({ type: "SET_MODEL", model: llm.model });
      } catch {
        dispatch({ type: "SET_LLM", llm: null });
      }

      const sessions = await api.listSessions();
      dispatch({ type: "HYDRATE_SESSIONS", sessions });

      if (sessions.length > 0) {
        dispatch({ type: "SET_ACTIVE_SESSION", sessionId: sessions[0].session_id });
      }
    } catch (exc) {
      dispatch({ type: "SET_MODE", mode: "offline" });
      dispatch({ type: "SET_CONNECTION", connection: "error" });
      setBanner(exc instanceof api.ApiError ? exc.note : String(exc));
    }
  }, [dispatch]);

  // 只跑一次（演示模式下完全不碰后端）
  useEffect(() => {
    if (state.mode === "demo") return;
    void boot();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // ------------------------------------------------------------------ //
  // ② SSE 订阅（只依赖 mode —— 不依赖 lastEventId，否则会疯狂重连）
  // ------------------------------------------------------------------ //
  const cursorRef = useRef(0);
  cursorRef.current = state.lastEventId;

  useEffect(() => {
    if (state.mode !== "real") return;
    // 调试开关：?nostream=1 不建 SSE（用于离线截图 / 排查事件流问题）
    if (new URLSearchParams(window.location.search).get("nostream") === "1") return;

    const close = openEventStream({
      since: cursorRef.current > 0 ? cursorRef.current : null,
      handlers: {
        onEvent: (ev: StreamEvent) => {
          dispatch({ type: "APPEND_STREAM_EVENT", sseId: ev.id, event: ev.event });
        },
        onGap: (info: GapInfo) => {
          dispatch({ type: "MARK_GAP", gap: info });
          if (info.reason === "evicted" || info.reason === "slow_client") {
            setBanner(
              "事件流出现缺口（服务重启或缓冲淘汰）。补不回来的部分会在执行流里明确标注，" +
                "任务结论仍以快照为准。",
            );
          }
        },
        onState: (s) => dispatch({ type: "SET_STREAM_STATE", state: s }),
        // ★ 协议漂移：后端发了前端没声明的事件类型。
        //   事件本身**没有丢**（已在 onEvent 里进了执行流，走兜底卡片），
        //   这里只负责让它可见 —— 否则新事件会静默地以裸 JSON 混在时间线里。
        onUnknownType: (type: string) => {
          dispatch({ type: "MARK_UNKNOWN_EVENT", eventType: type });
          setBanner(
            `收到未声明的事件类型「${type}」：已照常显示（原始数据卡片），` +
              "但前端清单落后于后端，建议同步 EVENT_TYPES 与 eventStyles。",
          );
          console.warn(
            `[SSE] 未声明的事件类型：${type}\n` +
              "  事件没有丢，已用兜底卡片渲染。请把它补进 " +
              "frontend/src/types/events.ts 的 EVENT_TYPES 与 lib/eventStyles.ts 的 EVENT_STYLES。",
          );
        },
      },
    });

    return close;
  }, [state.mode, dispatch]);

  // ------------------------------------------------------------------ //
  // ②b 技能列表：按当前会话工作区刷新（供 `/` 斜杠选择）
  // ------------------------------------------------------------------ //
  useEffect(() => {
    if (state.mode !== "real") {
      setSkills([]);
      return;
    }
    let cancelled = false;
    void api
      .listSkills(session?.workspace_path ?? "")
      .then((res) => {
        if (!cancelled) setSkills(res.enabled ? res.skills : []);
      })
      .catch(() => {
        if (!cancelled) setSkills([]);
      });
    return () => {
      cancelled = true;
    };
  }, [state.mode, session?.workspace_path]);

  // ------------------------------------------------------------------ //
  // ③ 切换会话：拉该会话的消息和任务
  // ------------------------------------------------------------------ //
  useEffect(() => {
    if (state.mode !== "real") return;
    const sid = state.activeSessionId;
    if (!sid) return;

    let cancelled = false;
    void (async () => {
      try {
        const [msgs, raw] = await Promise.all([api.sessionMessages(sid), api.listTasks(sid)]);
        if (cancelled) return;
        dispatch({ type: "APPEND_MESSAGES", sessionId: sid, messages: msgs });
        dispatch({ type: "UPSERT_TASKS", tasks: raw.map(api.toTask) });

        // ★ 任务加载完之后才能选任务 —— SET_ACTIVE_SESSION 是在 listTasks 之前
        //   dispatch 的，那时 tasks 还是空的，activeTaskId 会停在 null。
        //   这里补一次：没选中就选该会话最近的一个（后端按 created_at 升序返回）。
        if (raw.length > 0) {
          dispatch({ type: "SET_ACTIVE_TASK", taskId: raw[raw.length - 1].task_id });
        }
      } catch (exc) {
        if (cancelled) return;
        setBanner(exc instanceof api.ApiError ? exc.note : String(exc));
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [state.activeSessionId, state.mode, dispatch]);

  // ------------------------------------------------------------------ //
  // ③b 选中任务时补齐历史事件（刷新页面后执行流不能是空的）
  // ------------------------------------------------------------------ //
  useEffect(() => {
    if (state.mode !== "real") return;
    const tid = state.activeTaskId;
    if (!tid) return;
    // 已经有事件了就不重复拉（实时流已经在往里塞）
    if ((state.events[tid]?.length ?? 0) > 0) return;

    let cancelled = false;
    void (async () => {
      try {
        const r = await api.taskEvents(tid);
        if (cancelled) return;

        if (!r.available) {
          // ★ 明确告知：事件历史补不回来。不能假装完整。
          setBanner(
            `任务 ${tid} 的事件历史不可用（${r.reason}）。${
              r.note ?? "服务重启或缓冲淘汰后事件不保留，但任务结论仍在。"
            }`,
          );
          return;
        }

        // ★ 历史回填**不能**走 APPEND_STREAM_EVENT（2026-11-11 修）
        //   那个入口先拿全局 id 游标去重：`sseId <= lastEventId` 就丢弃。
        //   可是历史事件的 id 一定比"当前游标"小 —— 只要此刻别处有事件在流
        //   （或之前连着跑过任务），整段历史会被判成"重复投递"，时间线永远是空的。
        //   历史走 APPEND_EVENT：按 (task_id, seq) 去重，这才是它的语义。
        for (const rec of r.events) {
          dispatch({ type: "APPEND_EVENT", event: rec.event });
        }
      } catch (exc) {
        if (cancelled) return;
        setBanner(exc instanceof api.ApiError ? exc.note : String(exc));
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [state.activeTaskId, state.mode, state.events, dispatch]);

  // ------------------------------------------------------------------ //
  // ④ 操作
  // ------------------------------------------------------------------ //
  const handleViewChange = useCallback(
    (view: "chat" | "execution") => dispatch({ type: "SET_VIEW", view }),
    [dispatch],
  );

  /**
   * 改权限模式（步骤 7）。
   *
   * ★ 只改「下一条任务」的选择，正在跑的任务不受影响 ——
   *   它的模式在任务开始时就已广播到事件流，中途改前端变量不会改变后端行为。
   *   所以这里不做"运行中禁用"，而是让文案与徽章说明清楚。
   */
  const handleModeChange = useCallback(
    (mode: import("./types/events").SessionMode) => {
      dispatch({ type: "SET_SESSION_MODE", mode });
      saveSessionMode(mode);
    },
    [dispatch],
  );

  /**
   * 联网搜索开关（对比表 #21）。
   *
   * ★ 同样只影响「下一条任务」：任务提交时把布尔值带给后端，
   *   后端按它决定注册表里有没有 web_search —— 提交后再改前端变量
   *   不会改变已提交任务的能力（服务端已固化）。
   */
  const handleWebSearchChange = useCallback(
    (enabled: boolean) => {
      dispatch({ type: "SET_WEB_SEARCH", enabled });
      saveWebSearch(enabled);
    },
    [dispatch],
  );

  /** 当前选中任务**实际**报告的模式（没收到事件就是 null） */
  const activeTaskMode = useMemo(
    () => (state.activeTaskId ? state.taskModes[state.activeTaskId] ?? null : null),
    [state.activeTaskId, state.taskModes],
  );

  /** 当前任务的 token 累计（对比表 #4）；null = 还没有 llm.usage 事件 */
  const activeUsage = useActiveUsage();

  /**
   * 会话已在后端删除成功 → 本地摘掉。
   * ★ 只做本地清理，不再请求后端：删都删了，再拉一次列表只是多一次往返，
   *   而且中间可能出现"列表里还有它"的闪烁。
   */
  const handleSessionDeleted = useCallback(
    (sessionId: string) => {
      dispatch({ type: "DELETE_SESSION", sessionId });
    },
    [dispatch],
  );

  const handleNewSession = useCallback(async () => {
    if (state.mode !== "real") {
      const now = Date.now() / 1000;
      dispatch({
        type: "CREATE_SESSION",
        session: {
          session_id: `demo_${Date.now().toString(36)}`,
          title: "演示会话",
          workspace_path: session?.workspace_path ?? "",
          created_at: now,
          updated_at: now,
        },
      });
      return;
    }
    try {
      const s = await api.createSession({
        title: "新建会话",
        workspace: session?.workspace_path ?? "",
      });
      dispatch({ type: "HYDRATE_SESSIONS", sessions: [...Object.values(state.sessions), s] });
      dispatch({ type: "SET_ACTIVE_SESSION", sessionId: s.session_id });
    } catch (exc) {
      setBanner(exc instanceof api.ApiError ? exc.note : String(exc));
    }
  }, [dispatch, session, state.mode, state.sessions]);

  const handleSelectSession = useCallback(
    (s: Session) => dispatch({ type: "SET_ACTIVE_SESSION", sessionId: s.session_id }),
    [dispatch],
  );

  const handleToggleGroup = useCallback(
    (key: string) => dispatch({ type: "TOGGLE_GROUP", key }),
    [dispatch],
  );

  /**
   * 改工作区。
   *
   * ★ 会话的工作目录是**历史事实**：一旦这个会话跑过任务，就不允许再改。
   *   旧实现只改本地字段（后端不知道），于是同一个会话里混进了两个目录的任务 ——
   *   用户看到的就是"LLMstudy 的会话里是 Try_agent 的内容"。
   *   现在：空会话可以改（写回后端）；已有任务就拦下，提示新建会话。
   */
  const handleWorkspaceChange = useCallback(
    (path: string) => {
      if (!session || busy) return;

      if (state.mode !== "real") {
        dispatch({ type: "SET_SESSION_WORKSPACE", sessionId: session.session_id, path });
        return;
      }

      if (tasks.length > 0) {
        setBanner(
          `该会话已绑定工作目录 ${session.workspace_path || "（未设置）"}，不能再改。` +
            "要换目录请点侧栏「新建会话」。",
        );
        return;
      }

      void (async () => {
        try {
          const s = await api.updateSession(session.session_id, { workspace: path });
          dispatch({
            type: "SET_SESSION_WORKSPACE",
            sessionId: s.session_id,
            path: s.workspace_path,
          });
          setBanner("");
        } catch (exc) {
          setBanner(exc instanceof api.ApiError ? exc.note : String(exc));
        }
      })();
    },
    [dispatch, session, busy, state.mode, tasks.length],
  );

  const handleSubmit = useCallback(
    async (goal: string) => {
      if (!session) return;
      setBanner("");

      // ---- 演示模式：不调后端，明确标注 ----
      if (state.mode === "demo") {
        const now = Date.now() / 1000;
        const taskId = `demo_task_${Date.now().toString(36)}`;
        dispatch({
          type: "START_TASK",
          task: {
            task_id: taskId,
            session_id: session.session_id,
            goal,
            status: "done",
            started_at: now,
            ended_at: now,
            end_reason: "demo_mode",
            result: "（演示模式）没有真正执行。真实模式下这里会显示 Agent 的答复。",
          },
          userMessage: {
            message_id: `m_${taskId}_user`,
            session_id: session.session_id,
            task_id: taskId,
            role: "user",
            content: goal,
            created_at: now,
          },
        });
        return;
      }

      if (state.mode !== "real") {
        setBanner("后端未连接，无法提交任务。点上面的「重试」或先启动后端。");
        return;
      }

      // ★ 幂等键：一次提交只生成一个，网络重试必须复用它
      const idemKey = crypto.randomUUID();

      try {
        const snap = await api.createTask(
          {
            goal,
            session_id: session.session_id,
            workspace: session.workspace_path,
            // 步骤 7：把用户选的权限模式带到后端（空 = 后端默认 workspace-write）
            mode: state.sessionMode,
            // 对比表 #21：联网搜索开关（false = 后端不注册 web_search）
            // ★ 后端没配密钥时即便本地勾着也按 false 发（开关 UI 已禁用，
            //   这里再兜一层，防止 localStorage 里的旧值造成"以为能搜"）
            web_search: state.webSearch && state.webSearchReady,
            // 输入框右下角选的模型（空 = 后端当前配置的默认模型）。
            // ★ 后端会按这个模型建 adapter —— 这是真的切换，不是只改显示。
            model: state.taskModel || undefined,
          },
          idemKey,
        );

        const now = Date.now() / 1000;
        const t = api.toTask(snap);
        // ★ createTask 成功只代表"任务被受理"，不代表执行成功。
        //   这里只登记任务和用户消息，最终状态由事件/快照决定。
        dispatch({
          type: "START_TASK",
          task: t,
          userMessage: {
            message_id: `m_${t.task_id}_user`,
            session_id: session.session_id,
            task_id: t.task_id,
            role: "user",
            content: goal,
            created_at: now,
          },
        });
      } catch (exc) {
        const msg = exc instanceof api.ApiError ? exc.note : String(exc);
        setBanner(`提交失败：${msg}`);
      }
    },
    [dispatch, session, state.mode, state.sessionMode, state.webSearch, state.webSearchReady],
  );

  const handleStop = useCallback(async () => {
    if (!task) return;
    if (state.mode !== "real") {
      setBanner("演示模式无法取消任务。");
      return;
    }
    try {
      const r = await api.cancelTask(task.task_id);
      // ★ accepted 只代表请求被接受，**不要**在这里把状态改成 aborted
      setBanner(r.note || (r.accepted ? "取消请求已接受，等待任务停下…" : "取消请求未被接受"));
    } catch (exc) {
      setBanner(exc instanceof api.ApiError ? exc.note : String(exc));
    }
  }, [task, state.mode]);

  const handleSteer = useCallback(
    async (message: string): Promise<boolean> => {
      if (!task) return false;
      if (state.mode !== "real") {
        setBanner("演示模式无法发送运行中插话。");
        return false;
      }
      setSteering(true);
      setBanner("");
      try {
        const r = await api.steerTask(task.task_id, message);
        if (!r.accepted) {
          setBanner(r.note || "插话未被接受");
          return false;
        }
        return true;
      } catch (exc) {
        setBanner(exc instanceof api.ApiError ? exc.note : String(exc));
        return false;
      } finally {
        setSteering(false);
      }
    },
    [task, state.mode],
  );

  const handleApprovalResolve = useCallback(
    async (approvalId: string, approved: boolean) => {
      const item = state.approvals[approvalId];
      if (!item || !item.task_id) {
        setBanner("找不到这条审批的归属任务，已忽略。");
        return;
      }
      if (state.mode !== "real") {
        setBanner("演示模式的审批按钮不会真的生效。");
        return;
      }
      dispatch({ type: "SET_APPROVAL_SUBMITTING", approvalId, submitting: true });
      try {
        const r = await api.decideApproval(approvalId, {
          task_id: item.task_id,
          decision: approved ? "approved" : "rejected",
        });
        if (!r.accepted) setBanner(`审批未生效：${r.note}`);
        // 成功时不手动改状态 —— 等后端的 approval.decision 事件回来
      } catch (exc) {
        setBanner(exc instanceof api.ApiError ? exc.note : String(exc));
        dispatch({ type: "SET_APPROVAL_SUBMITTING", approvalId, submitting: false });
      }
    },
    [dispatch, state.approvals, state.mode],
  );

  const handleGoToExecution = useCallback(
    () => dispatch({ type: "SET_VIEW", view: "execution" }),
    [dispatch],
  );

  // ------------------------------------------------------------------ //
  // 渲染
  // ------------------------------------------------------------------ //
  const showBanner = state.mode === "offline" || banner !== "";

  return (
    <div className="flex h-full flex-col overflow-hidden bg-ink-950">
      <AppHeader
        viewMode={state.viewMode}
        onViewChange={handleViewChange}
        model={state.model || (state.mode === "real" ? "—" : "演示")}
        llm={state.llm}
        onOpenSettings={() => setSettingsOpen(true)}
        connection={state.connection}
        demo={state.mode === "demo"}
        sessionMode={state.sessionMode}
        taskMode={activeTaskMode}
        usage={activeUsage}
      />

      {showBanner && (
        <BackendBanner
          mode={state.mode}
          streamState={state.streamState}
          message={state.mode === "offline" ? "后端未启动" : ""}
          detail={banner}
          gaps={state.gaps.length}
          drift={state.protocolDrift.length}
          demoAllowed={DEMO_ALLOWED}
          onRetry={() => void boot()}
          onEnterDemo={() => dispatch({ type: "ENTER_DEMO" })}
          onExitDemo={() => {
            dispatch({ type: "EXIT_DEMO" });
            void boot();
          }}
          onDismiss={() => setBanner("")}
        />
      )}

      <div className="flex min-h-0 flex-1">
        <SessionSidebar
          groups={groups}
          activeSessionId={state.activeSessionId}
          collapsedGroups={state.collapsedGroups}
          onToggleGroup={handleToggleGroup}
          onSelectSession={handleSelectSession}
          onNewSession={() => void handleNewSession()}
          onSessionDeleted={handleSessionDeleted}
          runningSessionIds={runningSessionIds}
          busy={false}
        />

        <main className="flex min-w-0 flex-1 flex-col bg-ink-950">
          {state.mode === "real" && (
            <BranchBar
              sessionId={state.activeSessionId ?? ""}
              workspace={session?.workspace_path ?? ""}
              tasks={tasks}
              activeTaskId={state.activeTaskId ?? ""}
              onSelectTask={(id) => dispatch({ type: "SET_ACTIVE_TASK", taskId: id })}
              onBranched={(id) => dispatch({ type: "SET_ACTIVE_TASK", taskId: id })}
              disabled={busy}
            />
          )}
          {state.viewMode === "chat" ? (
            <ChatView
              messages={messages}
              runHint={runHint}
              pendingApprovals={pendingApprovals}
              onGoToExecution={handleGoToExecution}
            />
          ) : (
            <ExecutionFlowView
              events={events}
              tasks={tasks}
              activeTaskId={state.activeTaskId}
              sessionWorkspace={session?.workspace_path ?? ""}
              onSelectTask={(id) => dispatch({ type: "SET_ACTIVE_TASK", taskId: id })}
              onApprovalResolve={(id, ok) => void handleApprovalResolve(id, ok)}
            />
          )}
        </main>
      </div>

      <div className="shrink-0 border-t border-ink-700 bg-ink-900">
        <div className="mx-auto w-full max-w-[1040px] px-4 pt-2.5">
          <WorkspaceSelector
            workspace={session?.workspace_path ?? ""}
            onChange={handleWorkspaceChange}
            disabled={busy || !session || workspaceLocked}
            disabledReason={
              !session
                ? "先选择一个会话"
                : busy
                  ? "任务运行中不能改工作区，否则 Agent 的目录会中途变化"
                  : "该会话已有任务，工作目录已固定；换目录请新建会话"
            }
          />
        </div>

        <TaskComposer
          onSubmit={(goal) => void handleSubmit(goal)}
          onSteer={handleSteer}
          onStop={() => void handleStop()}
          running={busy}
          steering={steering}
          disabled={!session}
          mode={state.sessionMode}
          onModeChange={handleModeChange}
          webSearch={state.webSearch}
          onWebSearchChange={handleWebSearchChange}
          webSearchReady={state.webSearchReady}
          taskModel={state.taskModel}
          onTaskModelChange={(m) => dispatch({ type: "SET_TASK_MODEL", model: m })}
          llm={state.llm}
          onOpenSettings={() => setSettingsOpen(true)}
          skills={skills}
          hint={
            state.mode === "demo"
              ? "演示模式 · 不会调用 Agent"
              : state.mode === "real"
                ? undefined
                : "未连接后端"
          }
        />
      </div>

      {settingsOpen && (
        <ModelSettingsPanel
          onClose={() => setSettingsOpen(false)}
          onSaved={(llm) => {
            dispatch({ type: "SET_LLM", llm });
            // 换了模型 → 右上角显示的那份也要跟着变，否则会显示旧模型
            if (llm.model) dispatch({ type: "SET_MODEL", model: llm.model });
          }}
        />
      )}
    </div>
  );
}
