import { Button, Checkbox, Dialog, Input, Modal } from "glisse";
import { useEffect, useState } from "react";
import { api } from "../services/api";
import type { DeletePreview, Session } from "../types/protocol";

interface NewSessionProps {
  open: boolean;
  defaultWorkspace: string;
  onOpenChange: (open: boolean) => void;
  onCreate: (title: string, workspace: string) => Promise<void>;
}

export function AppleNewSessionModal({ open, defaultWorkspace, onOpenChange, onCreate }: NewSessionProps) {
  const [title, setTitle] = useState("");
  const [workspace, setWorkspace] = useState(defaultWorkspace || "D:\\Loom_agent\\loom");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (open) setWorkspace(defaultWorkspace || "D:\\Loom_agent\\loom");
  }, [open, defaultWorkspace]);

  const submit = async () => {
    if (!workspace.trim() || busy) return;
    setBusy(true);
    try {
      await onCreate(title, workspace);
      setTitle("");
      onOpenChange(false);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal open={open} onOpenChange={onOpenChange} size="sm">
      <Modal.Header>
        <Modal.Title>新建工作区会话</Modal.Title>
        <Modal.Close />
      </Modal.Header>
      <Modal.Body>
        <div className="space-y-4">
          <div className="space-y-1.5">
            <label className="text-[12.5px] font-semibold block" style={{ color: "var(--ink-secondary)" }}>
              会话标题（可选）
            </label>
            <Input
              aria-label="会话标题"
              value={title}
              onValueChange={setTitle}
              placeholder="例如：优化推理缓存命中率"
              clearable
              style={{ width: "100%" }}
            />
          </div>
          <div className="space-y-1.5">
            <label className="text-[12.5px] font-semibold block" style={{ color: "var(--ink-secondary)" }}>
              工作区绝对路径（首个任务发出后锁定）
            </label>
            <Input
              aria-label="工作区路径"
              value={workspace}
              onValueChange={setWorkspace}
              placeholder="D:\Loom_agent\loom"
              clearable
              style={{ width: "100%" }}
            />
          </div>
        </div>
      </Modal.Body>
      <Modal.Footer>
        <Modal.Close>取消</Modal.Close>
        <Button variant="filled" loading={busy} disabled={!workspace.trim()} onClick={() => void submit()}>
          创建并进入
        </Button>
      </Modal.Footer>
    </Modal>
  );
}

interface DeleteDialogProps {
  session: Session | null;
  demoMode: boolean;
  onClose: () => void;
  onConfirm: (sessionId: string, confirmText: string, withArtifacts: boolean) => Promise<boolean>;
}

export function AppleDeleteDialog({ session, demoMode, onClose, onConfirm }: DeleteDialogProps) {
  const [preview, setPreview] = useState<DeletePreview | null>(null);
  const [confirmInput, setConfirmInput] = useState("");
  const [withArtifacts, setWithArtifacts] = useState(false);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!session) return;
    setConfirmInput("");
    setWithArtifacts(false);
    if (demoMode) {
      setPreview({ ok: true, confirm_text: session.title || session.session_id, tasks_count: 1 });
      return;
    }
    api
      .getDeletePreview(session.session_id)
      .then(setPreview)
      .catch(() => setPreview({ ok: true, confirm_text: session.title || session.session_id }));
  }, [session, demoMode]);

  const expected = preview?.confirm_text || session?.title || session?.session_id || "";
  const matched = Boolean(session && (confirmInput.trim() === expected || confirmInput.trim() === session.session_id));

  const handleDelete = async () => {
    if (!session || !matched || busy) return;
    setBusy(true);
    try {
      const ok = await onConfirm(session.session_id, confirmInput.trim(), withArtifacts);
      if (ok) onClose();
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog
      open={Boolean(session)}
      onOpenChange={(v) => !v && onClose()}
      dismissible={false}
      title={`删除会话「${session?.title ?? ""}」？`}
      description={`此操作不可撤销，将移除该会话的任务与事件流${preview?.tasks_count ? `（约 ${preview.tasks_count} 个任务）` : ""}。`}
      actions={
        <>
          <Button onClick={onClose}>取消</Button>
          <Button destructive loading={busy} disabled={!matched} onClick={() => void handleDelete()}>
            永久删除
          </Button>
        </>
      }
    >
      <div className="space-y-3 pt-2">
        <label className="flex items-center gap-2 text-[13px] cursor-pointer" style={{ color: "var(--ink-secondary)" }}>
          <Checkbox checked={withArtifacts} onCheckedChange={setWithArtifacts} />
          同时清理关联的产物文件（with_artifacts）
        </label>
        <div className="space-y-1.5">
          <div className="text-[12px]" style={{ color: "var(--ink-muted)" }}>
            输入 <code className="font-mono-tabular font-semibold" style={{ color: "var(--ink-primary)" }}>{expected}</code> 确认：
          </div>
          <Input
            aria-label="确认删除文本"
            size="sm"
            value={confirmInput}
            onValueChange={setConfirmInput}
            placeholder={expected}
            clearable
          />
        </div>
      </div>
    </Dialog>
  );
}

interface ForkModalProps {
  target: { taskId: string; seq: number } | null;
  onClose: () => void;
  onFork: (sourceTaskId: string, fromSeq: number, goal: string, label: string, withSummary: boolean) => Promise<boolean>;
}

export function AppleForkModal({ target, onClose, onFork }: ForkModalProps) {
  const [label, setLabel] = useState("替代方案实验");
  const [goal, setGoal] = useState("");
  const [withSummary, setWithSummary] = useState(true);
  const [busy, setBusy] = useState(false);

  const submit = async () => {
    if (!target || !goal.trim() || busy) return;
    setBusy(true);
    try {
      const ok = await onFork(target.taskId, target.seq, goal.trim(), label.trim(), withSummary);
      if (ok) {
        setGoal("");
        onClose();
      }
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal open={Boolean(target)} onOpenChange={(v) => !v && onClose()} size="sm">
      <Modal.Header>
        <Modal.Title>从事件 #{target?.seq ?? 1} 创建对照分支</Modal.Title>
        <Modal.Close />
      </Modal.Header>
      <Modal.Body>
        <div className="space-y-3.5">
          <div className="space-y-1">
            <label className="text-[12.5px] font-semibold block" style={{ color: "var(--ink-secondary)" }}>
              分支标签
            </label>
            <Input aria-label="分支标签" value={label} onValueChange={setLabel} clearable style={{ width: "100%" }} />
          </div>
          <div className="space-y-1">
            <label className="text-[12.5px] font-semibold block" style={{ color: "var(--ink-secondary)" }}>
              新分支探索目标
            </label>
            <textarea
              rows={3}
              value={goal}
              onChange={(e) => setGoal(e.target.value)}
              placeholder="例如：改用流式增量索引替代全表扫描，并对比延迟…"
              className="w-full rounded-[12px] border px-3 py-2 text-[13.5px] outline-none resize-none"
              style={{ background: "var(--bg-surface)", borderColor: "var(--border-hairline)", color: "var(--ink-primary)" }}
            />
          </div>
          <label className="flex items-center gap-2 text-[12.5px] cursor-pointer" style={{ color: "var(--ink-secondary)" }}>
            <Checkbox checked={withSummary} onCheckedChange={setWithSummary} />
            自动提取原分支经验教训并注入新分支（with_summary）
          </label>
        </div>
      </Modal.Body>
      <Modal.Footer>
        <Modal.Close>取消</Modal.Close>
        <Button variant="filled" loading={busy} disabled={!goal.trim()} onClick={() => void submit()}>
          创建并运行分支
        </Button>
      </Modal.Footer>
    </Modal>
  );
}
