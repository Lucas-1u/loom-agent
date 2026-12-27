import { Button, Input } from "glisse";
import { ShieldAlert } from "lucide-react";
import { useState } from "react";
import type { ApprovalRequestItem } from "../types/protocol";

interface AppleApprovalCardProps {
  item: ApprovalRequestItem;
  onResolve: (taskId: string, approvalId: string, approved: boolean, reason?: string) => Promise<boolean>;
}

const RISK_LABEL: Record<string, string> = {
  exec: "命令执行 · 高风险",
  delete: "删除操作 · 高风险",
  write: "文件写入 · 中风险",
  read: "只读检查",
  pilot: "试点能力 · 需人工确认",
  reference_only: "仅参考能力 · 禁止无人执行",
};

export function AppleApprovalCard({ item, onResolve }: AppleApprovalCardProps) {
  const [reason, setReason] = useState("");
  const [submitting, setSubmitting] = useState<"approve" | "reject" | null>(null);

  const decide = async (approved: boolean) => {
    if (submitting) return;
    setSubmitting(approved ? "approve" : "reject");
    try {
      await onResolve(item.task_id, item.approval_id, approved, reason.trim() || undefined);
    } finally {
      setSubmitting(null);
    }
  };

  const previewText = item.preview || JSON.stringify(item.args, null, 2);

  return (
    <div
      className="tahoe-card p-4 space-y-3"
      style={{ borderColor: "var(--coral)", borderWidth: 1.5 }}
    >
      <div className="flex items-center justify-between gap-2">
        <div className="inline-flex items-center gap-2 text-[13px] font-semibold" style={{ color: "var(--coral)" }}>
          <ShieldAlert size={15} />
          <span>高危操作等待你的审批</span>
        </div>
        <span
          className="rounded-full px-2.5 py-0.5 font-mono-tabular text-[11px] font-semibold"
          style={{ background: "var(--coral-soft)", color: "var(--coral)" }}
        >
          {RISK_LABEL[item.risk] ?? item.risk}
        </span>
      </div>

      <div className="space-y-1 text-[13px]">
        <div className="flex flex-wrap items-center gap-2">
          <span className="font-mono-tabular font-semibold" style={{ color: "var(--ink-primary)" }}>
            {item.tool}
          </span>
          {item.action && <span style={{ color: "var(--ink-secondary)" }}>· {item.action}</span>}
          {item.target && (
            <code className="font-mono-tabular text-[11.5px] px-1.5 py-0.5 rounded" style={{ background: "var(--bg-subtle)", color: "var(--ink-primary)" }}>
              {item.target}
            </code>
          )}
        </div>
        {item.impact && (
          <p className="m-0 text-[12.5px]" style={{ color: "var(--ink-muted)" }}>
            影响范围：{item.impact}
          </p>
        )}
      </div>

      {previewText && (
        <pre
          className="m-0 rounded-[11px] border p-3 text-[11.5px] font-mono-tabular overflow-x-auto max-h-40 whitespace-pre-wrap break-all"
          style={{ background: "var(--bg-subtle)", borderColor: "var(--border-hairline)", color: "var(--ink-secondary)" }}
        >
          {previewText}
        </pre>
      )}

      <div className="flex flex-col sm:flex-row items-stretch sm:items-center justify-between gap-2.5 pt-1">
        <div className="flex-1 min-w-0">
          <Input
            aria-label="审批备注或拒绝理由"
            size="sm"
            value={reason}
            onValueChange={setReason}
            placeholder="可选：填写审批备注或拒绝理由…"
            clearable
            style={{ width: "100%" }}
          />
        </div>
        <div className="flex items-center justify-end gap-2 shrink-0">
          <Button
            destructive
            size="sm"
            loading={submitting === "reject"}
            disabled={submitting === "approve"}
            onClick={() => void decide(false)}
          >
            拒绝
          </Button>
          <Button
            variant="filled"
            size="sm"
            loading={submitting === "approve"}
            disabled={submitting === "reject"}
            onClick={() => void decide(true)}
          >
            批准执行
          </Button>
        </div>
      </div>
    </div>
  );
}
