import { FolderLock, FolderOpen, GitBranch, PanelLeftOpen, PanelRightOpen, Play } from "lucide-react";
import { useState } from "react";
import { useActiveSessionBundle, useAtelier } from "../store/useAtelierStore";
import { workspaceBasename } from "../utils/format";

export function AppleTopBar() {
  const { state, dispatch, renameSession, sendGoal } = useAtelier();
  const { session, tasks, branches, activeRunningTask } = useActiveSessionBundle();
  const [editing, setEditing] = useState(false);
  const [titleDraft, setTitleDraft] = useState("");

  const workspaceLocked = tasks.length > 0;

  const startEdit = () => {
    if (!session) return;
    setTitleDraft(session.title);
    setEditing(true);
  };

  const commit = () => {
    if (session && titleDraft.trim() && titleDraft.trim() !== session.title) {
      void renameSession(session.session_id, titleDraft.trim());
    }
    setEditing(false);
  };

  return (
    <header
      className="flex h-[52px] shrink-0 items-center justify-between gap-3 border-b px-4 apple-vibrancy"
      style={{ borderColor: "var(--border-hairline)" }}
    >
      <div className="flex items-center gap-2.5 min-w-0">
        {!state.sidebarOpen && (
          <button
            type="button"
            aria-label="展开侧边栏"
            onClick={() => dispatch({ type: "TOGGLE_SIDEBAR", open: true })}
            className="rounded-[8px] p-1.5 cursor-pointer apple-press hover:bg-[var(--bg-hover)]"
            style={{ color: "var(--ink-secondary)" }}
          >
            <PanelLeftOpen size={16} />
          </button>
        )}

        {session ? (
          <div className="flex items-center gap-2.5 min-w-0">
            {editing ? (
              <input
                autoFocus
                value={titleDraft}
                onChange={(e) => setTitleDraft(e.target.value)}
                onBlur={commit}
                onKeyDown={(e) => e.key === "Enter" && commit()}
                className="rounded-[8px] border px-2.5 py-0.5 text-[15px] font-semibold outline-none"
                style={{ background: "var(--bg-surface)", borderColor: "var(--accent-focus)", color: "var(--ink-primary)" }}
              />
            ) : (
              <button
                type="button"
                onClick={startEdit}
                className="truncate apple-display text-[16px] font-semibold tracking-[-0.3px] cursor-pointer text-left hover:text-[var(--accent)] transition-colors"
                style={{ color: "var(--ink-primary)" }}
                title="点击重命名会话"
              >
                {session.title}
              </button>
            )}

            <span
              className="hidden md:inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-[11.5px] font-mono-tabular shrink-0"
              style={{ background: "var(--bg-surface)", borderColor: "var(--border-hairline)", color: "var(--ink-muted)" }}
              title={`${session.workspace}${workspaceLocked ? "（已锁定）" : ""}`}
            >
              {workspaceLocked ? <FolderLock size={11} /> : <FolderOpen size={11} />}
              {workspaceBasename(session.workspace)}
            </span>
          </div>
        ) : (
          <span className="apple-display text-[16px] font-semibold" style={{ color: "var(--ink-primary)" }}>
            Loom Workbench
          </span>
        )}
      </div>

      <div className="flex items-center gap-2 shrink-0">
        {state.demoMode && !activeRunningTask && (
          <button
            type="button"
            onClick={() => void sendGoal("演示实时执行轨迹与运行中 Mid-Run Steering 插话纠偏")}
            className="hidden sm:inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-[12px] font-normal cursor-pointer apple-press"
            style={{
              background: "transparent",
              borderColor: "var(--accent)",
              color: "var(--accent)",
            }}
          >
            <Play size={10} fill="currentColor" />
            试运行 · 插话
          </button>
        )}

        <button
          type="button"
          onClick={() => dispatch({ type: "TOGGLE_BRANCH_DRAWER" })}
          className="inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-[12px] font-normal cursor-pointer apple-press"
          style={{
            background: state.branchDrawerOpen ? "var(--accent)" : "var(--bg-surface)",
            borderColor: state.branchDrawerOpen ? "var(--accent)" : "var(--border-hairline)",
            color: state.branchDrawerOpen ? "#ffffff" : "var(--ink-secondary)",
          }}
        >
          <GitBranch size={12} />
          <span>分支</span>
          {branches.length > 0 && <span className="font-mono-tabular text-[11px] opacity-80">{branches.length}</span>}
        </button>

        {!state.inspectorOpen && (
          <button
            type="button"
            aria-label="展开检视栏"
            onClick={() => dispatch({ type: "TOGGLE_INSPECTOR", open: true })}
            className="rounded-[8px] p-1.5 cursor-pointer apple-press hover:bg-[var(--bg-hover)]"
            style={{ color: "var(--ink-secondary)" }}
          >
            <PanelRightOpen size={16} />
          </button>
        )}
      </div>
    </header>
  );
}
