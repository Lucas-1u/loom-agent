import { Progress, Spinner } from "glisse";
import { CheckCircle2, ChevronDown, ChevronRight, Circle, GitCommitHorizontal } from "lucide-react";
import { useMemo, useState } from "react";
import type { EventEnvelope, TaskSnapshot } from "../types/protocol";
import { formatClock, isTaskActive } from "../utils/format";
import { mergeThinkingEnvelopes } from "../utils/mergeThinking";
import type { TodoItem } from "../utils/telemetry";

interface AppleInspectorTraceProps {
  events: EventEnvelope[];
  todos: TodoItem[];
  tasks: TaskSnapshot[];
  inspectedTaskId: string | null;
  onSelectTask: (taskId: string) => void;
}

function isKeyEvent(type: string): boolean {
  return (
    type === "user.steer" ||
    type === "llm.usage" ||
    type === "permission.mode" ||
    type === "task.end" ||
    type === "final_answer"
  );
}

function eventBrief(env: EventEnvelope): string {
  const { type, data } = env.event;
  if (type === "tool.call") return String(data.tool ?? data.name ?? "");
  if (type === "tool.result") return `${String(data.tool ?? "")} · ${data.ok === false ? "failed" : "ok"}`;
  if (type === "llm.usage") {
    const p = Number(data.prompt_tokens ?? 0);
    const c = Number(data.cached_tokens ?? 0);
    return `${p} tok${c > 0 ? ` (${Math.round((c / Math.max(1, p)) * 100)}% KV)` : ""}`;
  }
  if (type === "user.steer") return String(data.text ?? "").slice(0, 38);
  if (type === "permission.mode") return `${String(data.mode ?? "")}${data.enforced ? " · enforced" : ""}`;
  if (type === "thinking") return String(data.text ?? "").slice(0, 36);
  if (type === "task.end") return String(data.status ?? "done");
  return "";
}

export function AppleInspectorTrace({
  events,
  todos,
  tasks,
  inspectedTaskId,
  onSelectTask,
}: AppleInspectorTraceProps) {
  const [openSeq, setOpenSeq] = useState<number | null>(null);
  const timeline = useMemo(() => mergeThinkingEnvelopes(events), [events]);
  const foldedCount = events.length - timeline.length;
  const doneCount = todos.filter((t) => t.status === "completed" || t.status === "done").length;
  const subtasks = tasks.filter((t) => Boolean(t.parent_task_id));

  return (
    <div className="p-4 space-y-5">
      {todos.length > 0 && (
        <section className="space-y-2.5">
          <div className="flex items-center justify-between text-[12px]">
            <span className="font-semibold" style={{ color: "var(--ink-primary)" }}>
              任务锚点 Checklist
            </span>
            <span className="font-mono-tabular font-semibold" style={{ color: "var(--accent)" }}>
              {doneCount}/{todos.length}
            </span>
          </div>

          <Progress aria-label="任务清单完成进度" value={doneCount} max={Math.max(1, todos.length)} />

          <div className="space-y-1.5 pt-0.5">
            {todos.map((item, idx) => {
              const completed = item.status === "completed" || item.status === "done";
              const inProg = item.status === "in_progress";
              return (
                <div key={`${idx}-${item.content}`} className="tahoe-subcard flex items-start gap-2 px-3 py-2 text-[12.5px]">
                  {completed ? (
                    <CheckCircle2 size={14} className="mt-0.5 shrink-0" style={{ color: "var(--accent)" }} />
                  ) : inProg ? (
                    <Spinner size="sm" aria-label="进行中" />
                  ) : (
                    <Circle size={14} className="mt-0.5 shrink-0" style={{ color: "var(--ink-muted)" }} />
                  )}
                  <span style={{ color: completed ? "var(--ink-secondary)" : "var(--ink-primary)" }}>
                    {item.content}
                  </span>
                </div>
              );
            })}
          </div>
        </section>
      )}

      {subtasks.length > 0 && (
        <section className="space-y-2">
          <div className="text-[12px] font-semibold" style={{ color: "var(--ink-primary)" }}>
            Subagent 子代理（{subtasks.length}）
          </div>
          <div className="space-y-1.5">
            {subtasks.map((st) => {
              const selected = st.task_id === inspectedTaskId;
              return (
                <button
                  key={st.task_id}
                  type="button"
                  onClick={() => onSelectTask(st.task_id)}
                  className="w-full text-left tahoe-subcard px-3 py-2.5 text-[12px] space-y-1 cursor-pointer transition-colors hover:border-[var(--accent)]"
                  style={{
                    borderColor: selected ? "var(--accent-focus)" : "var(--border-hairline)",
                    background: selected ? "var(--accent-soft)" : "var(--bg-surface)",
                  }}
                >
                  <div className="flex items-center justify-between gap-3">
                    <span className="min-w-0 flex-1 inline-flex items-center gap-1.5 font-semibold" style={{ color: "var(--ink-primary)" }}>
                      <GitCommitHorizontal size={12} className="shrink-0" style={{ color: "var(--accent)" }} />
                      <span className="truncate">{st.goal}</span>
                    </span>
                    <span
                      className="font-mono-tabular text-[11px] shrink-0"
                      style={{ color: selected || isTaskActive(st.status) ? "var(--accent)" : "var(--ink-muted)" }}
                    >
                      {selected ? "检视中" : st.status}
                    </span>
                  </div>
                  <div className="flex items-center justify-between font-mono-tabular text-[11px]" style={{ color: "var(--ink-muted)" }}>
                    <span>{st.model || "subagent"} · turn {st.turn ?? 1}</span>
                    <span style={{ color: "var(--accent)" }}>{selected ? "已选中" : "查看轨迹 ›"}</span>
                  </div>
                </button>
              );
            })}
          </div>
        </section>
      )}

      <section className="space-y-2">
        <div className="flex items-center justify-between text-[12px]">
          <span className="font-semibold" style={{ color: "var(--ink-primary)" }}>
            实时事件流
          </span>
          <span className="font-mono-tabular text-[11px]" style={{ color: "var(--ink-muted)" }}>
            {events.length} events{foldedCount > 0 ? ` · 合并 ${foldedCount} 碎片` : ""}
          </span>
        </div>

        {timeline.length === 0 ? (
          <div className="py-8 text-center text-[12.5px]" style={{ color: "var(--ink-muted)" }}>
            发起任务后此处实时呈现 26 类结构化事件
          </div>
        ) : (
          <div className="space-y-1">
            {timeline.map((env) => {
              const seq = env.event.seq;
              const open = openSeq === seq;
              const highlight = isKeyEvent(env.event.type);
              const mergedParts = env.event.type === "thinking" ? Number(env.event.data.parts ?? 1) : 1;
              return (
                <div key={`${env.task_id}-${seq}`} className="tahoe-subcard overflow-hidden">
                  <button
                    type="button"
                    onClick={() => setOpenSeq(open ? null : seq)}
                    className="w-full flex items-center justify-between gap-2 px-2.5 py-2 text-left text-[11.5px] cursor-pointer hover:bg-[var(--bg-hover)]"
                  >
                    <div className="flex items-center gap-2 min-w-0">
                      {open ? <ChevronDown size={11} /> : <ChevronRight size={11} />}
                      <span
                        className="h-1.5 w-1.5 rounded-full shrink-0"
                        style={{ background: highlight ? "var(--accent)" : "var(--ink-muted)" }}
                      />
                      <span
                        className="font-mono-tabular font-semibold shrink-0"
                        style={{ color: highlight ? "var(--accent)" : "var(--ink-primary)" }}
                      >
                        {env.event.type}
                      </span>
                      {mergedParts > 1 && (
                        <span className="font-mono-tabular text-[10px] px-1.5 rounded-full shrink-0" style={{ background: "var(--accent-soft)", color: "var(--accent)" }}>
                          ×{mergedParts}
                        </span>
                      )}
                      <span className="truncate text-[11px]" style={{ color: "var(--ink-muted)" }}>
                        {eventBrief(env)}
                      </span>
                    </div>
                    <span className="font-mono-tabular text-[10.5px] shrink-0" style={{ color: "var(--ink-muted)" }}>
                      {formatClock(env.event.ts)}
                    </span>
                  </button>
                  {open && (
                    <pre
                      className="m-0 border-t p-2.5 text-[11px] font-mono-tabular overflow-x-auto max-h-52"
                      style={{ background: "var(--bg-subtle)", borderColor: "var(--border-hairline)", color: "var(--ink-secondary)" }}
                    >
                      {JSON.stringify(env.event.data, null, 2)}
                    </pre>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </section>
    </div>
  );
}
