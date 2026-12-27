import { GitFork, X } from "lucide-react";
import { useState } from "react";

interface ForkBranchModalProps {
  sourceTaskId: string;
  fromSeq: number;
  onClose: () => void;
  onFork: (sourceTaskId: string, fromSeq: number, goal: string, label: string, withSummary: boolean) => Promise<boolean>;
}

export function ForkBranchModal({ sourceTaskId, fromSeq, onClose, onFork }: ForkBranchModalProps) {
  const [label, setLabel] = useState("替代方案实验");
  const [goal, setGoal] = useState("");
  const [withSummary, setWithSummary] = useState(true);
  const [busy, setBusy] = useState(false);

  const submit = async () => {
    if (!goal.trim() || busy) return;
    setBusy(true);
    try {
      const ok = await onFork(sourceTaskId, fromSeq, goal.trim(), label.trim(), withSummary);
      if (ok) onClose();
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
          <div className="inline-flex items-center gap-2 text-[14.5px] font-semibold" style={{ color: "var(--ink-primary)" }}>
            <GitFork size={15} style={{ color: "var(--accent)" }} />
            从事件 #{fromSeq} 创建对照分支
          </div>
          <button type="button" onClick={onClose} className="p-1 cursor-pointer" style={{ color: "var(--ink-muted)" }}>
            <X size={16} />
          </button>
        </div>

        <label className="block space-y-1">
          <span className="text-xs" style={{ color: "var(--ink-secondary)" }}>分支标签</span>
          <input
            type="text"
            value={label}
            onChange={(e) => setLabel(e.target.value)}
            className="w-full rounded-xl border px-3 py-2 text-xs outline-none"
            style={{ background: "var(--bg-rail)", borderColor: "var(--border-hairline)", color: "var(--ink-primary)" }}
          />
        </label>

        <label className="block space-y-1">
          <span className="text-xs" style={{ color: "var(--ink-secondary)" }}>新分支探索目标</span>
          <textarea
            rows={3}
            value={goal}
            onChange={(e) => setGoal(e.target.value)}
            placeholder="例如：改用流式增量索引替代全表扫描，并对比延迟…"
            className="w-full rounded-xl border px-3 py-2 text-xs outline-none resize-none"
            style={{ background: "var(--bg-rail)", borderColor: "var(--border-hairline)", color: "var(--ink-primary)" }}
          />
        </label>

        <label className="flex items-center gap-2 text-xs cursor-pointer" style={{ color: "var(--ink-secondary)" }}>
          <input type="checkbox" checked={withSummary} onChange={(e) => setWithSummary(e.target.checked)} />
          自动提取原分支经验摘要并注入新分支（with_summary）
        </label>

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
            disabled={!goal.trim() || busy}
            onClick={() => void submit()}
            className="rounded-lg px-4 py-1.5 text-xs font-medium cursor-pointer disabled:opacity-40"
            style={{ background: "var(--accent)", color: "var(--ink-inverse)" }}
          >
            创建并运行分支
          </button>
        </div>
      </div>
    </div>
  );
}
