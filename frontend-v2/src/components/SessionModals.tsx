import { AlertTriangle, FolderOpen, X } from "lucide-react";
import { useEffect, useState } from "react";
import { api } from "../services/api";
import type { DeletePreview, Session } from "../types/protocol";

interface NewSessionModalProps {
  defaultWorkspace: string;
  onClose: () => void;
  onCreate: (title: string, workspace: string) => Promise<void>;
}

export function NewSessionModal({ defaultWorkspace, onClose, onCreate }: NewSessionModalProps) {
  const [title, setTitle] = useState("");
  const [workspace, setWorkspace] = useState(defaultWorkspace || "D:\\Loom_agent\\loom");
  const [busy, setBusy] = useState(false);

  const submit = async () => {
    setBusy(true);
    try {
      await onCreate(title, workspace);
      onClose();
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 backdrop-blur-xs p-4">
      <div
        className="w-full max-w-md rounded-2xl border p-5 space-y-4 animate-fade-up"
        style={{ background: "var(--bg-surface)", borderColor: "var(--border-strong)", boxShadow: "var(--shadow-modal)" }}
      >
        <div className="flex items-center justify-between">
          <h3 className="text-[15px] font-semibold m-0" style={{ color: "var(--ink-primary)" }}>
            新建工作区会话
          </h3>
          <button type="button" onClick={onClose} className="p-1 cursor-pointer" style={{ color: "var(--ink-muted)" }}>
            <X size={16} />
          </button>
        </div>

        <div className="space-y-3">
          <label className="block space-y-1">
            <span className="text-xs" style={{ color: "var(--ink-secondary)" }}>会话标题（可选）</span>
            <input
              type="text"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder="例如：优化推理缓存命中率"
              className="w-full rounded-xl border px-3 py-2 text-xs outline-none"
              style={{ background: "var(--bg-rail)", borderColor: "var(--border-hairline)", color: "var(--ink-primary)" }}
            />
          </label>
          <label className="block space-y-1">
            <span className="text-xs inline-flex items-center gap-1" style={{ color: "var(--ink-secondary)" }}>
              <FolderOpen size={12} /> 绑定工作区绝对路径（首个任务发出后锁定）
            </span>
            <input
              type="text"
              value={workspace}
              onChange={(e) => setWorkspace(e.target.value)}
              placeholder="D:\Loom_agent\loom"
              className="w-full rounded-xl border px-3 py-2 text-xs font-mono-tabular outline-none"
              style={{ background: "var(--bg-rail)", borderColor: "var(--border-hairline)", color: "var(--ink-primary)" }}
            />
          </label>
        </div>

        <div className="flex justify-end gap-2 pt-1">
          <button
            type="button"
            onClick={onClose}
            className="rounded-lg border px-3.5 py-1.5 text-xs cursor-pointer"
            style={{ borderColor: "var(--border-hairline)", color: "var(--ink-secondary)" }}
          >
            取消
          </button>
          <button
            type="button"
            disabled={busy || !workspace.trim()}
            onClick={() => void submit()}
            className="rounded-lg px-4 py-1.5 text-xs font-medium cursor-pointer disabled:opacity-40"
            style={{ background: "var(--accent)", color: "var(--ink-inverse)" }}
          >
            创建并进入
          </button>
        </div>
      </div>
    </div>
  );
}

interface DeleteSessionModalProps {
  session: Session;
  demoMode: boolean;
  onClose: () => void;
  onConfirm: (sessionId: string, confirmText: string, withArtifacts: boolean) => Promise<boolean>;
}

export function DeleteSessionModal({ session, demoMode, onClose, onConfirm }: DeleteSessionModalProps) {
  const [preview, setPreview] = useState<DeletePreview | null>(null);
  const [confirmInput, setConfirmInput] = useState("");
  const [withArtifacts, setWithArtifacts] = useState(false);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (demoMode) {
      setPreview({ ok: true, confirm_text: session.title || session.session_id, tasks_count: 1, events_count: 19 });
      return;
    }
    api
      .getDeletePreview(session.session_id)
      .then(setPreview)
      .catch(() => setPreview({ ok: true, confirm_text: session.title || session.session_id }));
  }, [session, demoMode]);

  const expected = preview?.confirm_text || session.title || session.session_id;
  const matched = confirmInput.trim() === expected || confirmInput.trim() === session.session_id;

  const handleDelete = async () => {
    if (!matched || busy) return;
    setBusy(true);
    try {
      const ok = await onConfirm(session.session_id, confirmInput.trim(), withArtifacts);
      if (ok) onClose();
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 backdrop-blur-xs p-4">
      <div
        className="w-full max-w-md rounded-2xl border p-5 space-y-4 animate-fade-up"
        style={{ background: "var(--bg-surface)", borderColor: "var(--coral)", boxShadow: "var(--shadow-modal)" }}
      >
        <div className="flex items-center gap-2 text-sm font-semibold" style={{ color: "var(--coral)" }}>
          <AlertTriangle size={16} />
          确认删除会话
        </div>
        <p className="text-xs leading-relaxed m-0" style={{ color: "var(--ink-secondary)" }}>
          将清除会话「<strong style={{ color: "var(--ink-primary)" }}>{session.title}</strong>」下的任务记录与事件流。
          {preview?.tasks_count !== undefined && `（涉及约 ${preview.tasks_count} 个任务）`}
        </p>

        <label className="flex items-center gap-2 text-xs cursor-pointer" style={{ color: "var(--ink-secondary)" }}>
          <input
            type="checkbox"
            checked={withArtifacts}
            onChange={(e) => setWithArtifacts(e.target.checked)}
          />
          同时清理关联的会话产物文件（with_artifacts）
        </label>

        <div className="space-y-1.5">
          <div className="text-[11px]" style={{ color: "var(--ink-muted)" }}>
            请输入 <code className="font-mono-tabular px-1 py-0.5 rounded" style={{ background: "var(--bg-rail)", color: "var(--ink-primary)" }}>{expected}</code> 确认：
          </div>
          <input
            type="text"
            value={confirmInput}
            onChange={(e) => setConfirmInput(e.target.value)}
            placeholder={expected}
            className="w-full rounded-xl border px-3 py-2 text-xs outline-none"
            style={{ background: "var(--bg-rail)", borderColor: "var(--border-hairline)", color: "var(--ink-primary)" }}
          />
        </div>

        <div className="flex justify-end gap-2">
          <button
            type="button"
            onClick={onClose}
            className="rounded-lg border px-3.5 py-1.5 text-xs cursor-pointer"
            style={{ borderColor: "var(--border-hairline)", color: "var(--ink-secondary)" }}
          >
            取消
          </button>
          <button
            type="button"
            disabled={!matched || busy}
            onClick={() => void handleDelete()}
            className="rounded-lg px-4 py-1.5 text-xs font-medium cursor-pointer disabled:opacity-35"
            style={{ background: "var(--coral)", color: "#fff" }}
          >
            确认永久删除
          </button>
        </div>
      </div>
    </div>
  );
}
