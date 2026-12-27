import {
  Cpu,
  FolderGit2,
  Moon,
  PanelLeftClose,
  Plus,
  Search,
  Settings2,
  Sparkles,
  Sun,
  Trash2,
} from "lucide-react";
import { useMemo, useState } from "react";
import { useAtelier } from "../store/useAtelierStore";
import type { Session } from "../types/protocol";
import { formatRelativeTime, isTaskActive, workspaceBasename } from "../utils/format";
import { LoomLogo } from "./LoomLogo";

interface SidebarProps {
  onNewSession: () => void;
  onRequestDelete: (session: Session) => void;
}

export function Sidebar({ onNewSession, onRequestDelete }: SidebarProps) {
  const { state, dispatch, toggleTheme, enterDemoMode, connectLiveBackend } = useAtelier();
  const [query, setQuery] = useState("");

  const groupedSessions = useMemo(() => {
    const q = query.trim().toLowerCase();
    const filtered = state.sessions.filter(
      (s) => !q || s.title.toLowerCase().includes(q) || s.workspace.toLowerCase().includes(q),
    );
    const groups = new Map<string, Session[]>();
    for (const s of filtered) {
      const key = s.workspace || "默认工作区";
      const arr = groups.get(key) ?? [];
      arr.push(s);
      groups.set(key, arr);
    }
    return [...groups.entries()];
  }, [state.sessions, query]);

  const mcpConnected = state.mcp?.servers.filter((s) => s.state === "connected").length ?? 0;
  const mcpTotal = state.mcp?.servers.length ?? 0;

  return (
    <aside
      className="flex h-full w-[268px] shrink-0 flex-col border-r select-none"
      style={{ background: "var(--bg-rail)", borderColor: "var(--border-hairline)" }}
    >
      <div className="flex items-center justify-between px-4 py-3.5 border-b" style={{ borderColor: "var(--border-hairline)" }}>
        <div className="flex items-center gap-2.5">
          <LoomLogo size={24} />
          <div className="leading-none">
            <span className="text-[14px] font-semibold tracking-tight" style={{ color: "var(--ink-primary)" }}>
              Loom
            </span>
            <span className="font-serif-display italic text-[15px] ml-1.5" style={{ color: "var(--accent)" }}>
              Atelier
            </span>
          </div>
        </div>
        <button
          type="button"
          onClick={() => dispatch({ type: "TOGGLE_SIDEBAR", open: false })}
          className="rounded-lg p-1.5 transition-colors cursor-pointer hover:bg-[var(--bg-hover)]"
          style={{ color: "var(--ink-muted)" }}
          title="折叠侧栏"
        >
          <PanelLeftClose size={15} />
        </button>
      </div>

      <div className="p-3 space-y-2">
        <button
          type="button"
          onClick={onNewSession}
          className="w-full flex items-center justify-center gap-1.5 rounded-xl border px-3 py-2 text-[12.5px] font-medium transition-all cursor-pointer hover:brightness-105"
          style={{
            background: "var(--bg-surface)",
            borderColor: "var(--border-strong)",
            color: "var(--ink-primary)",
          }}
        >
          <Plus size={14} style={{ color: "var(--accent)" }} />
          新建工作区会话
        </button>

        <div
          className="flex items-center gap-2 rounded-lg border px-2.5 py-1.5"
          style={{ background: "var(--bg-subtle)", borderColor: "var(--border-hairline)" }}
        >
          <Search size={13} style={{ color: "var(--ink-muted)" }} />
          <input
            type="text"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="筛选会话或工作区…"
            className="w-full bg-transparent text-xs outline-none placeholder:text-[var(--ink-muted)]"
            style={{ color: "var(--ink-primary)" }}
          />
        </div>
      </div>

      <div className="flex-1 overflow-y-auto px-2.5 pb-3 space-y-4">
        {groupedSessions.length === 0 ? (
          <div className="px-3 py-8 text-center text-xs" style={{ color: "var(--ink-muted)" }}>
            暂无会话记录
          </div>
        ) : (
          groupedSessions.map(([workspace, list]) => (
            <div key={workspace} className="space-y-1">
              <div className="flex items-center gap-1.5 px-2 py-1 text-[10.5px] font-mono-tabular uppercase tracking-wider" style={{ color: "var(--ink-muted)" }}>
                <FolderGit2 size={11} />
                <span className="truncate" title={workspace}>
                  {workspaceBasename(workspace)}
                </span>
              </div>

              {list.map((s) => {
                const active = s.session_id === state.activeSessionId;
                const tasks = state.tasksBySession[s.session_id] ?? [];
                const running = tasks.some((t) => isTaskActive(t.status));
                return (
                  <div
                    key={s.session_id}
                    onClick={() => dispatch({ type: "SELECT_SESSION", sessionId: s.session_id })}
                    className="group relative flex items-center justify-between gap-2 rounded-lg px-2.5 py-2 cursor-pointer transition-colors"
                    style={{
                      background: active ? "var(--bg-active)" : "transparent",
                      color: active ? "var(--ink-primary)" : "var(--ink-secondary)",
                    }}
                  >
                    {active && (
                      <span
                        className="absolute left-0 top-2 bottom-2 w-[2.5px] rounded-r-full"
                        style={{ background: "var(--accent)" }}
                      />
                    )}
                    <div className="min-w-0 flex-1 pl-1">
                      <div className="flex items-center gap-1.5">
                        {running && (
                          <span className="h-1.5 w-1.5 rounded-full shrink-0 animate-loom-pulse" style={{ background: "var(--accent)" }} />
                        )}
                        <span className="truncate text-[12.5px] font-medium">{s.title || "未命名会话"}</span>
                      </div>
                      <div className="mt-0.5 font-mono-tabular text-[10.5px]" style={{ color: "var(--ink-muted)" }}>
                        {formatRelativeTime(s.updated_at)}
                      </div>
                    </div>

                    <button
                      type="button"
                      onClick={(e) => {
                        e.stopPropagation();
                        onRequestDelete(s);
                      }}
                      className="opacity-0 group-hover:opacity-100 rounded-md p-1 transition-opacity cursor-pointer hover:bg-[var(--coral-soft)]"
                      style={{ color: "var(--ink-muted)" }}
                      title="删除会话"
                    >
                      <Trash2 size={12} />
                    </button>
                  </div>
                );
              })}
            </div>
          ))
        )}
      </div>

      <div className="p-3 border-t space-y-2" style={{ borderColor: "var(--border-hairline)" }}>
        <div className="flex items-center justify-between px-1 text-[11px]">
          <button
            type="button"
            onClick={() => (state.demoMode ? void connectLiveBackend() : enterDemoMode())}
            className="inline-flex items-center gap-1.5 font-mono-tabular cursor-pointer hover:underline"
            style={{
              color:
                state.streamStatus === "live"
                  ? "var(--emerald)"
                  : state.streamStatus === "demo"
                    ? "var(--accent)"
                    : "var(--coral)",
            }}
            title={state.demoMode ? "点击尝试连接本地真实后端" : "点击进入演示工坊"}
          >
            <span
              className="h-1.5 w-1.5 rounded-full"
              style={{
                background:
                  state.streamStatus === "live"
                    ? "var(--emerald)"
                    : state.streamStatus === "demo"
                      ? "var(--accent)"
                      : "var(--coral)",
              }}
            />
            {state.streamStatus === "live"
              ? "SSE LIVE"
              : state.streamStatus === "demo"
                ? "SHOWCASE"
                : "OFFLINE"}
          </button>

          <button
            type="button"
            onClick={() => dispatch({ type: "TOGGLE_INSPECTOR", open: true, tab: "telemetry" })}
            className="inline-flex items-center gap-1 font-mono-tabular cursor-pointer hover:text-[var(--ink-primary)]"
            style={{ color: "var(--ink-muted)" }}
          >
            <Cpu size={11} />
            MCP {mcpConnected}/{mcpTotal}
          </button>
        </div>

        <div className="flex items-center gap-1.5">
          <button
            type="button"
            onClick={() => dispatch({ type: "SET_SETTINGS_OPEN", open: true })}
            className="flex-1 inline-flex items-center justify-center gap-1.5 rounded-lg border px-2.5 py-1.5 text-[11.5px] font-medium transition-colors cursor-pointer hover:bg-[var(--bg-hover)]"
            style={{ borderColor: "var(--border-hairline)", color: "var(--ink-secondary)" }}
          >
            <Settings2 size={13} />
            模型配置
          </button>

          <button
            type="button"
            onClick={toggleTheme}
            className="inline-flex items-center justify-center gap-1 rounded-lg border px-2.5 py-1.5 text-[11.5px] transition-colors cursor-pointer hover:bg-[var(--bg-hover)]"
            style={{ borderColor: "var(--border-hairline)", color: "var(--ink-secondary)" }}
            title={state.theme === "dark" ? "切换瑞士瓷白日间主题" : "切换黑曜石工坊暗色主题"}
          >
            {state.theme === "dark" ? <Sun size={13} style={{ color: "var(--accent)" }} /> : <Moon size={13} />}
          </button>

          {!state.demoMode && (
            <button
              type="button"
              onClick={enterDemoMode}
              className="inline-flex items-center justify-center rounded-lg border px-2 py-1.5 transition-colors cursor-pointer hover:bg-[var(--bg-hover)]"
              style={{ borderColor: "var(--border-hairline)", color: "var(--accent)" }}
              title="切换至演示工坊"
            >
              <Sparkles size={13} />
            </button>
          )}
        </div>
      </div>
    </aside>
  );
}
