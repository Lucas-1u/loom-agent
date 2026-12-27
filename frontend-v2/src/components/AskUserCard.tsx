import { HelpCircle, Send } from "lucide-react";
import { useState } from "react";
import type { AskUserQuestion } from "../types/protocol";

interface AskUserCardProps {
  taskId: string;
  askId: string;
  questions: AskUserQuestion[];
  onSubmit: (taskId: string, askId: string, answers: Array<{ id: string; selected: string[]; custom?: string }>) => Promise<void>;
}

export function AskUserCard({ taskId, askId, questions, onSubmit }: AskUserCardProps) {
  const [selectedMap, setSelectedMap] = useState<Record<string, string[]>>({});
  const [customMap, setCustomMap] = useState<Record<string, string>>({});
  const [submitting, setSubmitting] = useState(false);

  const toggleOption = (q: AskUserQuestion, label: string) => {
    setSelectedMap((prev) => {
      const curr = prev[q.id] ?? [];
      if (q.multi) {
        return { ...prev, [q.id]: curr.includes(label) ? curr.filter((x) => x !== label) : [...curr, label] };
      }
      return { ...prev, [q.id]: [label] };
    });
  };

  const handleSubmit = async () => {
    setSubmitting(true);
    try {
      const answers = questions.map((q) => ({
        id: q.id,
        selected: selectedMap[q.id] ?? [],
        custom: customMap[q.id]?.trim() || undefined,
      }));
      await onSubmit(taskId, askId, answers);
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div
      className="rounded-2xl border p-4 space-y-4 animate-fade-up"
      style={{
        background: "var(--bg-surface)",
        borderColor: "var(--border-accent)",
        boxShadow: "0 0 0 1px var(--accent-soft)",
      }}
    >
      <div className="flex items-center gap-2 text-xs font-medium" style={{ color: "var(--accent)" }}>
        <HelpCircle size={15} />
        <span>Agent 需要你的决策澄清</span>
      </div>

      {questions.map((q) => {
        const picked = selectedMap[q.id] ?? [];
        return (
          <div key={q.id} className="space-y-2">
            <p className="text-[13.5px] font-medium m-0" style={{ color: "var(--ink-primary)" }}>
              {q.prompt}
            </p>
            <div className="flex flex-wrap gap-2">
              {q.options.map((opt) => {
                const label = typeof opt === "string" ? opt : opt.label;
                const active = picked.includes(label);
                return (
                  <button
                    key={label}
                    type="button"
                    onClick={() => toggleOption(q, label)}
                    className="rounded-lg border px-3 py-1.5 text-xs transition-all cursor-pointer"
                    style={{
                      background: active ? "var(--accent-soft)" : "var(--bg-rail)",
                      borderColor: active ? "var(--accent)" : "var(--border-hairline)",
                      color: active ? "var(--accent)" : "var(--ink-secondary)",
                    }}
                  >
                    {label}
                  </button>
                );
              })}
            </div>
            {q.allow_custom !== false && (
              <input
                type="text"
                placeholder="或补充自定义说明…"
                value={customMap[q.id] ?? ""}
                onChange={(e) => setCustomMap((p) => ({ ...p, [q.id]: e.target.value }))}
                className="w-full rounded-lg border px-3 py-1.5 text-xs outline-none"
                style={{
                  background: "var(--bg-rail)",
                  borderColor: "var(--border-hairline)",
                  color: "var(--ink-primary)",
                }}
              />
            )}
          </div>
        );
      })}

      <div className="flex justify-end">
        <button
          type="button"
          disabled={submitting}
          onClick={() => void handleSubmit()}
          className="inline-flex items-center gap-1.5 rounded-lg px-3.5 py-1.5 text-xs font-medium cursor-pointer disabled:opacity-50"
          style={{ background: "var(--accent)", color: "var(--ink-inverse)" }}
        >
          <Send size={12} />
          提交决策并继续
        </button>
      </div>
    </div>
  );
}
