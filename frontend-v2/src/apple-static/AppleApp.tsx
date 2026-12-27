import { useCallback, useEffect, useState } from "react";
import { ForkBranchModal } from "../components/ForkBranchModal";
import { ModelSettingsModal } from "../components/ModelSettingsModal";
import { DeleteSessionModal, NewSessionModal } from "../components/SessionModals";
import { AtelierProvider, useActiveSessionBundle, useAtelier } from "../store/useAtelierStore";
import type { Session } from "../types/protocol";
import { AppleBranchDrawer } from "./AppleBranchDrawer";
import { AppleCanvas } from "./AppleCanvas";
import { AppleComposer } from "./AppleComposer";
import { AppleInspector } from "./AppleInspector";
import { AppleSidebar } from "./AppleSidebar";
import { AppleTopBar } from "./AppleTopBar";

function getInitialAppleTheme(): "light" | "dark" {
  try {
    const saved = localStorage.getItem("loom.apple.theme");
    if (saved === "dark" || saved === "light") return saved;
  } catch { /* ignore */ }
  return "light";
}

function AppleWorkbenchShell() {
  const { state, dispatch, createSession, deleteSession, forkBranch } = useAtelier();
  const { session, branches, latestTask } = useActiveSessionBundle();

  const [appleTheme, setAppleTheme] = useState<"light" | "dark">(getInitialAppleTheme);
  const [draft, setDraft] = useState("");
  const [newModalOpen, setNewModalOpen] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<Session | null>(null);
  const [forkTarget, setForkTarget] = useState<{ taskId: string; seq: number } | null>(null);

  useEffect(() => {
    document.documentElement.setAttribute("data-apple-theme", appleTheme);
    try {
      localStorage.setItem("loom.apple.theme", appleTheme);
    } catch { /* ignore */ }
  }, [appleTheme]);

  const toggleAppleTheme = useCallback(() => {
    setAppleTheme((t) => (t === "light" ? "dark" : "light"));
  }, []);

  useEffect(() => {
    const syncResponsive = () => {
      if (window.innerWidth < 1120) dispatch({ type: "TOGGLE_INSPECTOR", open: false });
      if (window.innerWidth < 860) dispatch({ type: "TOGGLE_SIDEBAR", open: false });
    };
    syncResponsive();
    window.addEventListener("resize", syncResponsive);
    return () => window.removeEventListener("resize", syncResponsive);
  }, [dispatch]);

  return (
    <div className="flex h-screen w-screen overflow-hidden" style={{ background: "var(--bg-canvas)", color: "var(--ink-primary)" }}>
      {state.sidebarOpen && (
        <AppleSidebar
          appleTheme={appleTheme}
          onToggleAppleTheme={toggleAppleTheme}
          onNewSession={() => setNewModalOpen(true)}
          onRequestDelete={(s) => setDeleteTarget(s)}
        />
      )}

      <main className="relative flex min-w-0 flex-1 flex-col" style={{ background: "var(--bg-canvas)" }}>
        <AppleTopBar />

        {state.branchDrawerOpen && (
          <AppleBranchDrawer
            branches={branches}
            activeTaskId={latestTask?.task_id ?? null}
            onFork={(taskId, seq) => setForkTarget({ taskId, seq })}
            onClose={() => dispatch({ type: "TOGGLE_BRANCH_DRAWER", open: false })}
          />
        )}

        <AppleCanvas
          onQuickPrompt={(p) => setDraft(p)}
          onRequestFork={(taskId, seq) => setForkTarget({ taskId, seq })}
        />

        <AppleComposer draft={draft} setDraft={setDraft} />
      </main>

      {state.inspectorOpen && <AppleInspector />}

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
          className="fixed bottom-6 right-6 z-50 rounded-full border px-4 py-2 text-[12.5px] font-semibold apple-composer-glass"
          style={{
            borderColor: "var(--accent-focus)",
            color: "var(--ink-primary)",
          }}
        >
          {state.toast.text}
        </div>
      )}
    </div>
  );
}

export function AppleApp() {
  return (
    <AtelierProvider>
      <AppleWorkbenchShell />
    </AtelierProvider>
  );
}
