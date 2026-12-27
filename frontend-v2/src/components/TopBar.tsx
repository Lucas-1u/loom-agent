import { FolderLock, FolderOpen, GitBranch, PanelLeftOpen, PanelRightOpen, Play } from "lucide-react";
import { useState } from "react";
import { useActiveSessionBundle, useAtelier } from "../store/useAtelierStore";
import { workspaceBasename } from "../utils/format";

export function TopBar() {
  const { state, dispatch, renameSession, sendGoal } = useAtelier();
  const { session, tasks, branches, activeRunningTask } = useActiveSessionBundle();
  const [editingTitle, setEditingTitle] = useState(false);
  const [titleDraft, setTitleDraft] = useState("");

  const workspaceLocked = tasks.length > 0;

  const startEdit = () => {
    if (!session) return;
    setTitleDraft(session.title);
    setEditingTitle(true);
  };

  const commitTitle = () => {
    if (session && titleDraft.trim() && titleDraft.trim() !== session.title) {
      void renameSession(session.session_id, titleDraft.trim());
    }
    setEditingTitle(false);
  };

  return (
    <header
      className="flex h-[54px] shrink-0 items-center justify-between gap-3 border-b px-4 backdrop-blur-md"
      style={{ background: "var(--bg-glass)", borderColor: "var(--border-hairline)" }}
    >
      <div className="flex items-center gap-2.5 min-w-0">
        {!state.sidebarOpen && (
          <button
            type="button"
            onClick={() => dispatch({ type: "TOGGLE_SIDEBAR", open: true })}
            className="rounded-lg p-1.5 transition-colors cursor-pointer hover:bg-[var(--bg-hover)]"
            style={{ color: "var(--ink-secondary)" }}
            title="展开会话侧栏"
          >
            <PanelLeftOpen size={16} />
          </button>
        )}

        {session ? (
          <div className="flex items-center gap-2.5 min-w-0">
            {editingTitle ? (
              <input
                autoFocus
                value={titleDraft}
                onChange={(e) => setTitleDraft(e.target.value)}
                onBlur={commitTitle}
                onKeyDown={(e) => e.key === "Enter" && commitTitle()}
                className="rounded-md border px-2 py-0.5 text-[13.5px] font-medium outline-none"
                style={{ background: "var(--bg-surface)", borderColor: "var(--accent)", color: "var(--ink-primary)" }}
              />
            ) : (
              <button
                type="button"
                onClick={startEdit}
                className="truncate text-[13.5px] font-medium hover:underline cursor-pointer text-left"
                style={{ color: "var(--ink-primary)" }}
                title="点击重命名会话"
              >
                {session.title}
              </button>
            )}

            <span
              className="hidden md:inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-[11px] font-mono-tabular shrink-0"
              style={{ background: "var(--bg-subtle)", borderColor: "var(--border-hairline)", color: "var(--ink-secondary)" }}
              title={`${session.workspace}${workspaceLocked ? "（已锁定）" : ""}`}
            >
              {workspaceLocked ? <FolderLock size={11} style={{ color: "var(--ink-muted)" }} /> : <FolderOpen size={11} />}
              {workspaceBasename(session.workspace)}
            </span>
          </div>
        ) : (
          <span className="text-[13px] font-medium" style={{ color: "var(--ink-secondary)" }}>
            Loom Atelier Workbench
          </span>
        )}
      </div>

      <div className="flex items-center gap-2 shrink-0">
        {state.demoMode && !activeRunningTask && (
          <button
            type="button"
            onClick={() => void sendGoal("演示实时执行轨迹与运行中 Mid-Run Steering 插话纠偏")}
            className="hidden sm:inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1 text-[11.5px] font-medium cursor-pointer transition-colors hover:brightness-110"
            style={{
              background: "var(--accent-soft)",
              borderColor: "var(--border-accent)",
              color: "var(--accent)",
            }}
            title="触发 5 秒模拟执行，体验运行中插话变形效果"
          >
            <Play size={11} fill="currentColor" />
            试运行 · 体验插话
          </button>
        )}

        <button
          type="button"
          onClick={() => dispatch({ type: "TOGGLE_BRANCH_DRAWER" })}
          className="inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1 text-[11.5px] font-medium transition-colors cursor-pointer"
          style={{
            background: state.branchDrawerOpen ? "var(--accent-soft)" : "var(--bg-surface)",
            borderColor: state.branchDrawerOpen ? "var(--border-accent)" : "var(--border-hairline)",
            color: state.branchDrawerOpen ? "var(--accent)" : "var(--ink-secondary)",
          }}
        >
          <GitBranch size={12} />
          <span>分支</span>
          {branches.length > 0 && (
            <span className="font-mono-tabular text-[10.5px] opacity-80">{branches.length}</span>
          )}
        </button>

        {!state.inspectorOpen && (
          <button
            type="button"
            onClick={() => dispatch({ type: "TOGGLE_INSPECTOR", open: true })}
            className="rounded-lg p-1.5 transition-colors cursor-pointer hover:bg-[var(--bg-hover)]"
            style={{ color: "var(--ink-secondary)" }}
            title="展开右侧观测面板"
          >
            <PanelRightOpen size={16} />
          </button>
        )}
      </div>
    </header>
  );
}
