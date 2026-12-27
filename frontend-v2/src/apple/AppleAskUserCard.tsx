import { Button, Checkbox, Input, RadioGroup } from "glisse";
import { useState } from "react";
import type { AskUserQuestion } from "../types/protocol";

interface AppleAskUserCardProps {
  taskId: string;
  askId: string;
  questions: AskUserQuestion[];
  onSubmit: (
    taskId: string,
    askId: string,
    answers: Array<{ id: string; selected: string[]; custom?: string }>,
  ) => Promise<void>;
}

export function AppleAskUserCard({ taskId, askId, questions, onSubmit }: AppleAskUserCardProps) {
  const [selectedMap, setSelectedMap] = useState<Record<string, string[]>>({});
  const [customMap, setCustomMap] = useState<Record<string, string>>({});
  const [submitting, setSubmitting] = useState(false);

  const toggleMulti = (qid: string, label: string, checked: boolean) => {
    setSelectedMap((prev) => {
      const curr = prev[qid] ?? [];
      return { ...prev, [qid]: checked ? [...curr, label] : curr.filter((x) => x !== label) };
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
    <div className="tahoe-card p-4" style={{ borderColor: "var(--accent-focus)" }}>
      <div className="space-y-4">
        <div className="text-[12.5px] font-semibold" style={{ color: "var(--accent)" }}>
          Agent 需要你的决策确认
        </div>

        {questions.map((q) => {
          const picked = selectedMap[q.id] ?? [];
          const labels = q.options.map((o) => (typeof o === "string" ? o : o.label));
          return (
            <div key={q.id} className="space-y-2.5">
              <p className="text-[14px] font-semibold m-0" style={{ color: "var(--ink-primary)" }}>
                {q.prompt}
              </p>

              {q.multi ? (
                <div className="space-y-1.5">
                  {labels.map((label) => (
                    <label key={label} className="flex items-center gap-2 text-[13.5px] cursor-pointer">
                      <Checkbox
                        checked={picked.includes(label)}
                        onCheckedChange={(c) => toggleMulti(q.id, label, c)}
                      />
                      <span>{label}</span>
                    </label>
                  ))}
                </div>
              ) : (
                <RadioGroup
                  aria-label={q.prompt}
                  items={labels.map((l) => ({ value: l, label: l }))}
                  value={picked[0] ?? null}
                  onValueChange={(val) => setSelectedMap((p) => ({ ...p, [q.id]: [val] }))}
                />
              )}

              {q.allow_custom !== false && (
                <Input
                  aria-label="自定义补充说明"
                  size="sm"
                  value={customMap[q.id] ?? ""}
                  onValueChange={(v) => setCustomMap((p) => ({ ...p, [q.id]: v }))}
                  placeholder="或补充自定义说明…"
                  clearable
                />
              )}
            </div>
          );
        })}

        <div className="flex justify-end">
          <Button variant="filled" size="sm" loading={submitting} onClick={() => void handleSubmit()}>
            提交并继续
          </Button>
        </div>
      </div>
    </div>
  );
}
