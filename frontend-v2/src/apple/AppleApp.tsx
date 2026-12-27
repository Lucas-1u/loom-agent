import { Button, Glass, Input, Modal, SidebarInset, SidebarProvider } from "glisse";
import { useCallback, useEffect, useState } from "react";
import { AtelierProvider, useActiveSessionBundle, useAtelier } from "../store/useAtelierStore";
import type { Session } from "../types/protocol";
import { AppleArtifactModal } from "./AppleArtifactModal";
import { AppleBranchSheet } from "./AppleBranchSheet";
import { AppleCanvas } from "./AppleCanvas";
import { AppleComposer } from "./AppleComposer";
import { AppleDeleteDialog, AppleForkModal, AppleNewSessionModal } from "./AppleGlisseModals";
import { AppleGovernanceModal } from "./AppleGovernanceModal";
import { AppleHistoryModal } from "./AppleHistoryModal";
import { AppleInspector } from "./AppleInspector";
import { AppleModelModal } from "./AppleModelModal";
import { AppleSidebar } from "./AppleSidebar";
import { AppleTopBar } from "./AppleTopBar";
import { TahoeBackdrop } from "./TahoeBackdrop";

function readPref(key: string, fallback: string): string {
  try {
    return localStorage.getItem(key) || fallback;
  } catch {
    return fallback;
  }
}

function AppleTahoeShell() {
  const { state, dispatch, createSession, renameSession, deleteSession, forkBranch } = useAtelier();
  const { session, branches, latestTask } = useActiveSessionBundle();

  const [theme, setTheme] = useState<"light" | "dark">(() =>
    readPref("loom.tahoe.theme", "light") === "dark" ? "dark" : "light",
  );
  const [ambient, setAmbient] = useState<boolean>(() => readPref("loom.tahoe.ambient", "on") !== "off");
  const [refraction, setRefraction] = useState<boolean>(() => readPref("loom.tahoe.refraction", "on") !== "off");

  const [draft, setDraft] = useState("");
  const [newModalOpen, setNewModalOpen] = useState(false);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [governanceOpen, setGovernanceOpen] = useState(false);
  const [artifactModal, setArtifactModal] = useState<{ open: boolean; path?: string; compare?: boolean }>({ open: false });
  const [renameTarget, setRenameTarget] = useState<Session | null>(null);
  const [renameDraft, setRenameDraft] = useState("");
  const [deleteTarget, setDeleteTarget] = useState<Session | null>(null);
  const [forkTarget, setForkTarget] = useState<{ taskId: string; seq: number } | null>(null);

  useEffect(() => {
    document.documentElement.setAttribute("data-theme", theme);
    try {
      localStorage.setItem("loom.tahoe.theme", theme);
    } catch { /* ignore */ }
  }, [theme]);

  useEffect(() => {
    document.documentElement.setAttribute("data-glisse-refraction", refraction ? "on" : "off");
    try {
      localStorage.setItem("loom.tahoe.refraction", refraction ? "on" : "off");
    } catch { /* ignore */ }
  }, [refraction]);

  useEffect(() => {
    try {
      localStorage.setItem("loom.tahoe.ambient", ambient ? "on" : "off");
    } catch { /* ignore */ }
  }, [ambient]);

  useEffect(() => {
    const syncResponsive = () => {
      if (window.innerWidth < 1160) dispatch({ type: "TOGGLE_INSPECTOR", open: false });
    };
    syncResponsive();
    window.addEventListener("resize", syncResponsive);
    return () => window.removeEventListener("resize", syncResponsive);
  }, [dispatch]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setHistoryOpen((v) => !v);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const toggleTheme = useCallback(() => setTheme((t) => (t === "light" ? "dark" : "light")), []);
  const toggleAmbient = useCallback(() => setAmbient((a) => !a), []);
  const toggleRefraction = useCallback(() => setRefraction((r) => !r), []);

  const openRename = useCallback((s: Session) => {
    setRenameTarget(s);
    setRenameDraft(s.title);
  }, []);

  const commitRename = async () => {
    if (renameTarget && renameDraft.trim() && renameDraft.trim() !== renameTarget.title) {
      await renameSession(renameTarget.session_id, renameDraft.trim());
    }
    setRenameTarget(null);
  };

  return (
    <div className="relative h-screen w-screen overflow-hidden" style={{ color: "var(--ink-primary)" }}>
      <TahoeBackdrop theme={theme} ambient={ambient} />

      <div className="relative flex h-full w-full" style={{ zIndex: 1 }}>
        <SidebarProvider
          open={state.sidebarOpen}
          onOpenChange={(open) => dispatch({ type: "TOGGLE_SIDEBAR", open })}
          shortcut="b"
          breakpoint={820}
          style={{ height: "100%", width: "100%", minWidth: 0, flex: 1 }}
        >
          <AppleSidebar
            theme={theme}
            ambient={ambient}
            refraction={refraction}
            onToggleTheme={toggleTheme}
            onToggleAmbient={toggleAmbient}
            onToggleRefraction={toggleRefraction}
            onNewSession={() => setNewModalOpen(true)}
            onRequestRename={openRename}
            onRequestDelete={(s) => setDeleteTarget(s)}
          />

          <SidebarInset style={{ minWidth: 0, flex: 1, display: "flex", flexDirection: "row", height: "100%", overflow: "hidden", background: "transparent" }}>
            <div className="relative flex min-w-0 flex-1 flex-col h-full overflow-hidden">
              <AppleTopBar
                onOpenHistory={() => setHistoryOpen(true)}
                onOpenArtifacts={() => setArtifactModal({ open: true })}
                onOpenGovernance={() => setGovernanceOpen(true)}
              />
              <AppleCanvas
                onQuickPrompt={(p) => setDraft(p)}
                onRequestFork={(taskId, seq) => setForkTarget({ taskId, seq })}
              />
              <AppleComposer draft={draft} setDraft={setDraft} />
            </div>

            {state.inspectorOpen && (
              <AppleInspector
                onOpenArtifactModal={(path, compare) => setArtifactModal({ open: true, path, compare })}
                onOpenGovernance={() => setGovernanceOpen(true)}
              />
            )}
          </SidebarInset>
        </SidebarProvider>
      </div>

      <AppleBranchSheet
        open={state.branchDrawerOpen}
        onOpenChange={(open) => dispatch({ type: "TOGGLE_BRANCH_DRAWER", open })}
        branches={branches}
        activeTaskId={latestTask?.task_id ?? null}
        onFork={(taskId, seq) => setForkTarget({ taskId, seq })}
      />

      <AppleNewSessionModal
        open={newModalOpen}
        defaultWorkspace={session?.workspace ?? "D:\\Loom_agent\\loom"}
        onOpenChange={setNewModalOpen}
        onCreate={async (title, workspace) => {
          await createSession(title, workspace);
        }}
      />

      <AppleDeleteDialog
        session={deleteTarget}
        demoMode={state.demoMode}
        onClose={() => setDeleteTarget(null)}
        onConfirm={deleteSession}
      />

      <AppleModelModal
        open={state.settingsOpen}
        onOpenChange={(open) => dispatch({ type: "SET_SETTINGS_OPEN", open })}
      />

      <AppleForkModal
        target={forkTarget}
        onClose={() => setForkTarget(null)}
        onFork={forkBranch}
      />

      <AppleHistoryModal open={historyOpen} onOpenChange={setHistoryOpen} />

      <AppleGovernanceModal open={governanceOpen} onOpenChange={setGovernanceOpen} />

      <AppleArtifactModal
        open={artifactModal.open}
        initialPath={artifactModal.path}
        initialCompare={artifactModal.compare}
        onOpenChange={(open) => setArtifactModal((prev) => ({ ...prev, open }))}
      />

      <Modal open={Boolean(renameTarget)} onOpenChange={(v) => !v && setRenameTarget(null)} size="sm">
        <Modal.Header>
          <Modal.Title>重命名会话</Modal.Title>
          <Modal.Close />
        </Modal.Header>
        <Modal.Body>
          <Input
            aria-label="新会话标题"
            value={renameDraft}
            onValueChange={setRenameDraft}
            clearable
            onKeyDown={(e) => e.key === "Enter" && void commitRename()}
          />
        </Modal.Body>
        <Modal.Footer>
          <Modal.Close>取消</Modal.Close>
          <Button variant="filled" disabled={!renameDraft.trim()} onClick={() => void commitRename()}>
            保存
          </Button>
        </Modal.Footer>
      </Modal>

      {state.toast && (
        <div className="fixed bottom-6 right-6" style={{ zIndex: 40 }}>
          <Glass variant="regular" style={{ borderRadius: 9999, padding: "8px 16px" }}>
            <span className="text-[12.5px] font-semibold" style={{ color: "var(--ink-primary)" }}>
              {state.toast.text}
            </span>
          </Glass>
        </div>
      )}
    </div>
  );
}

export function AppleApp() {
  return (
    <AtelierProvider>
      <AppleTahoeShell />
    </AtelierProvider>
  );
}
