import { Button, Input, Modal, Toolbar, ToolbarTitle } from "glisse";
import { Box, Download, FolderLock, GitBranch, History, PanelRight, Pencil, Play, ShieldCheck } from "lucide-react";
import { useState } from "react";
import { useActiveSessionBundle, useAtelier } from "../store/useAtelierStore";
import { workspaceBasename } from "../utils/format";

interface AppleTopBarProps {
  onOpenHistory: () => void;
  onOpenArtifacts: () => void;
  onOpenGovernance: () => void;
}

export function AppleTopBar({ onOpenHistory, onOpenArtifacts, onOpenGovernance }: AppleTopBarProps) {
  const { state, dispatch, renameSession, updateSessionWorkspace, sendGoal, exportTaskBundle } = useAtelier();
  const { session, tasks, branches, activeRunningTask, inspectedTask } = useActiveSessionBundle();
  const [editOpen, setEditOpen] = useState(false);
  const [titleDraft, setTitleDraft] = useState("");
  const [workspaceDraft, setWorkspaceDraft] = useState("");
  const [saving, setSaving] = useState(false);

  const workspaceLocked = tasks.length > 0;
  const workspaceSubtitle = session
    ? `${workspaceBasename(session.workspace)}${workspaceLocked ? " · 已锁定" : " · 可修改目录"}`
    : "macOS Tahoe Liquid Glass";

  const openEdit = () => {
    if (!session) return;
    setTitleDraft(session.title);
    setWorkspaceDraft(session.workspace);
    setEditOpen(true);
  };

  const commitEdit = async () => {
    if (!session || saving) return;
    setSaving(true);
    try {
      if (titleDraft.trim() && titleDraft.trim() !== session.title) {
        await renameSession(session.session_id, titleDraft.trim());
      }
      if (!workspaceLocked && workspaceDraft.trim() && workspaceDraft.trim() !== session.workspace) {
        await updateSessionWorkspace(session.session_id, workspaceDraft.trim());
      }
      setEditOpen(false);
    } finally {
      setSaving(false);
    }
  };

  return (
    <>
      <Toolbar
        aria-label="会话工具栏"
        style={{
          position: "absolute",
          top: 8,
          right: 16,
          left: "calc(16px + var(--lg-sidebar-trigger-room, 0px))",
          zIndex: 3,
        }}
        items={[
          <ToolbarTitle
            key="title"
            title={session?.title || "Loom Workbench"}
            subtitle={workspaceSubtitle}
          />,
          "spacer",
          ...(state.demoMode && !activeRunningTask
            ? [
                [
                  {
                    label: "试运行 · 体验插话",
                    icon: <Play />,
                    onSelect: () => void sendGoal("演示实时执行轨迹与运行中 Mid-Run Steering 插话纠偏"),
                  },
                ],
              ]
            : []),
          [
            {
              label: "领域工件验收 (3D / 对比 / 公差表)",
              icon: <Box />,
              onSelect: onOpenArtifacts,
            },
            {
              label: "能力分级门禁与领域验证器",
              icon: <ShieldCheck />,
              onSelect: onOpenGovernance,
            },
            {
              label: "跨会话历史检索 (Ctrl+K)",
              icon: <History />,
              onSelect: onOpenHistory,
            },
            ...(inspectedTask
              ? [
                  {
                    label: "导出当前任务材料 (.json)",
                    icon: <Download />,
                    onSelect: () => void exportTaskBundle(inspectedTask.task_id),
                  },
                ]
              : []),
            ...(session
              ? [
                  {
                    label: workspaceLocked ? "重命名会话" : "编辑会话与工作区",
                    icon: <Pencil />,
                    onSelect: openEdit,
                  },
                ]
              : []),
            {
              label: `分支图谱 (${branches.length})`,
              icon: <GitBranch />,
              pressed: state.branchDrawerOpen,
              onSelect: () => dispatch({ type: "TOGGLE_BRANCH_DRAWER" }),
            },
            {
              label: "观测检视面板",
              icon: <PanelRight />,
              pressed: state.inspectorOpen,
              onSelect: () => dispatch({ type: "TOGGLE_INSPECTOR" }),
            },
          ],
        ]}
      />

      <Modal open={editOpen} onOpenChange={setEditOpen} size="sm">
        <Modal.Header>
          <Modal.Title>{workspaceLocked ? "重命名会话" : "编辑会话与工作区"}</Modal.Title>
          <Modal.Close />
        </Modal.Header>
        <Modal.Body>
          <div className="space-y-3.5">
            <div className="space-y-1">
              <label className="text-[12px] font-semibold block" style={{ color: "var(--ink-secondary)" }}>
                会话标题
              </label>
              <Input
                aria-label="会话标题"
                value={titleDraft}
                onValueChange={setTitleDraft}
                placeholder="输入新的会话标题"
                clearable
                style={{ width: "100%" }}
                onKeyDown={(e) => e.key === "Enter" && void commitEdit()}
              />
            </div>

            <div className="space-y-1">
              <label className="text-[12px] font-semibold inline-flex items-center gap-1.5" style={{ color: "var(--ink-secondary)" }}>
                {workspaceLocked && <FolderLock size={12} />}
                工作区绝对路径{workspaceLocked ? "（已有任务，不可更改）" : "（空会话可自由修改）"}
              </label>
              <Input
                aria-label="工作区路径"
                value={workspaceDraft}
                disabled={workspaceLocked}
                onValueChange={setWorkspaceDraft}
                placeholder="D:\Loom_agent\loom"
                clearable={!workspaceLocked}
                style={{ width: "100%" }}
              />
            </div>
          </div>
        </Modal.Body>
        <Modal.Footer>
          <Modal.Close>取消</Modal.Close>
          <Button variant="filled" loading={saving} disabled={!titleDraft.trim()} onClick={() => void commitEdit()}>
            保存
          </Button>
        </Modal.Footer>
      </Modal>
    </>
  );
}
