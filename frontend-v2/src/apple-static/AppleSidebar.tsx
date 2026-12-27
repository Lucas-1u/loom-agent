import {
  Cpu,
  Folder,
  Moon,
  PanelLeftClose,
  Plus,
  Search,
  SlidersHorizontal,
  Sparkles,
  Sun,
  Trash2,
} from "lucide-react";
import { useMemo, useState } from "react";
import { useAtelier } from "../store/useAtelierStore";
import type { Session } from "../types/protocol";
import { formatRelativeTime, isTaskActive, workspaceBasename } from "../utils/format";

interface AppleSidebarProps {
  appleTheme: "light" | "dark";
  onToggleAppleTheme: () => void;
  onNewSession: () => void;
  onRequestDelete: (session: Session) => void;
}

function AppleLoomGlyph() {
  return (
    <svg width="20" height="20" viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <rect x="1" y="1" width="22" height="22" rx="6" fill="var(--ink-primary)" />
      <path d="M8 6v12M12 6v12M16 6v12" stroke="var(--accent)" strokeWidth="1.4" strokeLinecap="round" strokeOpacity="0.8" />
      <path d="M6 9.5h12M6 14.5h12" stroke="var(--bg-canvas)" strokeWidth="1.6" strokeLinecap="round" />
      <circle cx="12" cy="12" r="2" fill="var(--accent)" />
    </svg>
  );
}

export function AppleSidebar({ appleTheme, onToggleAppleTheme, onNewSession, onRequestDelete }: AppleSidebarProps) {
  const { state, dispatch, enterDemoMode, connectLiveBackend } = useAtelier();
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
      className="flex h-full w-[264px] shrink-0 flex-col border-r select-none apple-vibrancy"
      style={{ borderColor: "var(--border-hairline)" }}
    >
      {/* 52px Sidebar Title Strip */}
      <div className="flex h-[52px] shrink-0 items-center justify-between px-4 border-b" style={{ borderColor: "var(--border-hairline)" }}>
        <div className="flex items-center gap-2.5">
          <AppleLoomGlyph />
          <span className="apple-display text-[17px] font-semibold tracking-[-0.374px]" style={{ color: "var(--ink-primary)" }}>
            Loom
          </span>
        </div>
        <button
          type="button"
          aria-label="收起侧边栏"
          onClick={() => dispatch({ type: "TOGGLE_SIDEBAR", open: false })}
          className="rounded-[8px] p-1.5 cursor-pointer apple-press hover:bg-[var(--bg-hover)]"
          style={{ color: "var(--ink-muted)" }}
        >
          <PanelLeftClose size={15} />
        </button>
      </div>

      {/* Action Blue Primary Pill + Pill Search Input */}
      <div className="p-3.5 space-y-2.5">
        <button
          type="button"
          onClick={onNewSession}
          className="w-full inline-flex items-center justify-center gap-1.5 rounded-full py-2 px-4 text-[14px] font-normal tracking-[-0.224px] cursor-pointer apple-press"
          style={{ background: "var(--accent)", color: "#ffffff" }}
        >
          <Plus size={14} strokeWidth={2.2} />
          新建会话
        </button>

        <div
          className="flex h-[36px] items-center gap-2 rounded-full border px-3.5"
          style={{ background: "var(--bg-surface)", borderColor: "var(--border-hairline)" }}
        >
          <Search size={13} style={{ color: "var(--ink-muted)" }} />
          <input
            type="text"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="搜索会话或目录"
            className="w-full bg-transparent text-[13px] font-normal outline-none placeholder:text-[var(--ink-muted)]"
            style={{ color: "var(--ink-primary)" }}
          />
        </div>
      </div>

      {/* Workspace-Grouped Session List */}
      <div className="flex-1 overflow-y-auto px-2.5 pb-3 space-y-4">
        {groupedSessions.length === 0 ? (
          <div className="px-3 py-10 text-center text-[13px]" style={{ color: "var(--ink-muted)" }}>
            暂无会话
          </div>
        ) : (
          groupedSessions.map(([workspace, list]) => (
            <div key={workspace} className="space-y-1">
              <div
                className="flex items-center gap-1.5 px-2.5 py-1 text-[11px] font-semibold tracking-[-0.1px]"
                style={{ color: "var(--ink-muted)" }}
              >
                <Folder size={11} />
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
                    className="group flex items-center justify-between gap-2 rounded-[11px] px-3 py-2 cursor-pointer transition-colors"
                    style={{
                      background: active ? "var(--bg-active)" : "transparent",
                      color: active ? "var(--accent)" : "var(--ink-primary)",
                    }}
                  >
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center gap-1.5">
                        {running && (
                          <span className="h-2 w-2 rounded-full shrink-0 animate-apple-pulse" style={{ background: "var(--accent)" }} />
                        )}
                        <span className={`truncate text-[13.5px] tracking-[-0.2px] ${active ? "font-semibold" : "font-normal"}`}>
                          {s.title || "未命名会话"}
                        </span>
                      </div>
                      <div className="mt-0.5 font-mono-tabular text-[11px]" style={{ color: "var(--ink-muted)" }}>
                        {formatRelativeTime(s.updated_at)}
                      </div>
                    </div>

                    <button
                      type="button"
                      aria-label={`删除会话 ${s.title}`}
                      onClick={(e) => {
                        e.stopPropagation();
                        onRequestDelete(s);
                      }}
                      className="opacity-0 group-hover:opacity-100 rounded-[8px] p-1 transition-opacity cursor-pointer hover:bg-[var(--bg-hover)]"
                      style={{ color: "var(--ink-muted)" }}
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

      {/* Bottom Dock */}
      <div className="p-3 border-t space-y-2.5" style={{ borderColor: "var(--border-hairline)" }}>
        <div className="flex items-center justify-between px-1.5 text-[12px]">
          <button
            type="button"
            onClick={() => (state.demoMode ? void connectLiveBackend() : enterDemoMode())}
            className="inline-flex items-center gap-1.5 font-mono-tabular cursor-pointer hover:underline"
            style={{ color: state.streamStatus === "live" ? "var(--accent)" : "var(--ink-muted)" }}
          >
            <span
              className="h-1.5 w-1.5 rounded-full"
              style={{ background: state.streamStatus === "live" || state.streamStatus === "demo" ? "var(--accent)" : "var(--ink-muted)" }}
            />
            {state.streamStatus === "live" ? "Live SSE" : state.streamStatus === "demo" ? "Showcase" : "Offline"}
          </button>

          <button
            type="button"
            onClick={() => dispatch({ type: "TOGGLE_INSPECTOR", open: true, tab: "telemetry" })}
            className="inline-flex items-center gap-1 font-mono-tabular cursor-pointer hover:text-[var(--accent)]"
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
            className="flex-1 inline-flex items-center justify-center gap-1.5 rounded-[11px] border px-2.5 py-1.5 text-[12.5px] font-normal cursor-pointer apple-press"
            style={{
              background: "var(--bg-pearl)",
              borderColor: "var(--border-hairline)",
              color: "var(--ink-secondary)",
            }}
          >
            <SlidersHorizontal size={12} />
            模型设置
          </button>

          <button
            type="button"
            aria-label="切换浅色或深色外观"
            onClick={onToggleAppleTheme}
            className="inline-flex items-center justify-center rounded-[11px] border px-2.5 py-1.5 cursor-pointer apple-press"
            style={{
              background: "var(--bg-pearl)",
              borderColor: "var(--border-hairline)",
              color: "var(--ink-secondary)",
            }}
            title={appleTheme === "light" ? "切换深色外观" : "切换浅色外观"}
          >
            {appleTheme === "light" ? <Moon size={13} /> : <Sun size={13} />}
          </button>

          {!state.demoMode && (
            <button
              type="button"
              aria-label="进入演示模式"
              onClick={enterDemoMode}
              className="inline-flex items-center justify-center rounded-[11px] border px-2.5 py-1.5 cursor-pointer apple-press"
              style={{
                background: "var(--bg-pearl)",
                borderColor: "var(--border-hairline)",
                color: "var(--accent)",
              }}
              title="切换演示数据"
            >
              <Sparkles size={13} />
            </button>
          )}
        </div>
      </div>
    </aside>
  );
}
