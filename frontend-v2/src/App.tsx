import { useEffect, useState } from "react";
import { BranchTreeDrawer } from "./components/BranchTreeDrawer";
import { ConversationCanvas } from "./components/ConversationCanvas";
import { FloatingComposer } from "./components/FloatingComposer";
import { ForkBranchModal } from "./components/ForkBranchModal";
import { ModelSettingsModal } from "./components/ModelSettingsModal";
import { DeleteSessionModal, NewSessionModal } from "./components/SessionModals";
import { Sidebar } from "./components/Sidebar";
import { TelemetryInspector } from "./components/TelemetryInspector";
import { TopBar } from "./components/TopBar";
import { AtelierProvider, useActiveSessionBundle, useAtelier } from "./store/useAtelierStore";
import type { Session } from "./types/protocol";

function AtelierShell() {
  const { state, dispatch, createSession, deleteSession, forkBranch } = useAtelier();
  const { session, branches, latestTask } = useActiveSessionBundle();

  const [draft, setDraft] = useState("");
  const [newModalOpen, setNewModalOpen] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<Session | null>(null);
  const [forkTarget, setForkTarget] = useState<{ taskId: string; seq: number } | null>(null);

  useEffect(() => {
    const syncResponsive = () => {
      if (window.innerWidth < 1120) {
        dispatch({ type: "TOGGLE_INSPECTOR", open: false });
      }
      if (window.innerWidth < 860) {
        dispatch({ type: "TOGGLE_SIDEBAR", open: false });
      }
    };
    syncResponsive();
    window.addEventListener("resize", syncResponsive);
    return () => window.removeEventListener("resize", syncResponsive);
  }, [dispatch]);

  return (
    <div className="flex h-screen w-screen overflow-hidden" style={{ background: "var(--bg-canvas)", color: "var(--ink-primary)" }}>
      {state.sidebarOpen && (
        <Sidebar
          onNewSession={() => setNewModalOpen(true)}
          onRequestDelete={(s) => setDeleteTarget(s)}
        />
      )}

      <main className="relative flex min-w-0 flex-1 flex-col atelier-grid-bg">
        <TopBar />

        {state.branchDrawerOpen && (
          <BranchTreeDrawer
            branches={branches}
            activeTaskId={latestTask?.task_id ?? null}
            onFork={(taskId, seq) => setForkTarget({ taskId, seq })}
            onClose={() => dispatch({ type: "TOGGLE_BRANCH_DRAWER", open: false })}
          />
        )}

        <ConversationCanvas
          onQuickPrompt={(p) => setDraft(p)}
          onRequestFork={(taskId, seq) => setForkTarget({ taskId, seq })}
        />

        <FloatingComposer draft={draft} setDraft={setDraft} />
      </main>

      {state.inspectorOpen && <TelemetryInspector />}

      {newModalOpen && (
        <NewSessionModal
          defaultWorkspace={session?.workspace ?? "D:\\Loom_agent\\loom"}
          onClose={() => setNewModalOpen(false)}
          onCreate={async (title, workspace) => {
            await createSession(title, workspace);
          }}
        />
      )}

      {deleteTarget && (
        <DeleteSessionModal
          session={deleteTarget}
          demoMode={state.demoMode}
          onClose={() => setDeleteTarget(null)}
          onConfirm={deleteSession}
        />
      )}

      {state.settingsOpen && (
        <ModelSettingsModal onClose={() => dispatch({ type: "SET_SETTINGS_OPEN", open: false })} />
      )}

      {forkTarget && (
        <ForkBranchModal
          sourceTaskId={forkTarget.taskId}
          fromSeq={forkTarget.seq}
          onClose={() => setForkTarget(null)}
          onFork={forkBranch}
        />
      )}

      {state.toast && (
        <div
          className="fixed bottom-6 right-6 z-50 rounded-xl border px-4 py-2.5 text-xs font-medium animate-fade-up"
          style={{
            background: "var(--bg-elevated)",
            borderColor:
              state.toast.tone === "error"
                ? "var(--coral)"
                : state.toast.tone === "success"
                  ? "var(--emerald)"
                  : "var(--border-accent)",
            color: "var(--ink-primary)",
            boxShadow: "var(--shadow-modal)",
          }}
        >
          {state.toast.text}
        </div>
      )}
    </div>
  );
}

export default function App() {
  return (
    <AtelierProvider>
      <AtelierShell />
    </AtelierProvider>
  );
}
