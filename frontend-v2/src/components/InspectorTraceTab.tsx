import { CheckCircle2, ChevronDown, ChevronRight, Circle, GitCommitHorizontal, Loader2 } from "lucide-react";
import { useState } from "react";
import type { EventEnvelope, TaskSnapshot } from "../types/protocol";
import { formatClock, isTaskActive } from "../utils/format";
import type { TodoItem } from "../utils/telemetry";

interface InspectorTraceTabProps {
  events: EventEnvelope[];
  todos: TodoItem[];
  tasks: TaskSnapshot[];
}

function eventTone(type: string): string {
  if (type === "user.steer" || type === "permission.mode") return "var(--accent)";
  if (type === "error" || type === "budget.exceeded") return "var(--coral)";
  if (type === "tool.call" || type === "tool.result") return "var(--teal)";
  if (type === "llm.usage" || type === "task.end" || type === "final_answer") return "var(--emerald)";
  if (type === "thinking" || type === "plan") return "var(--violet)";
  return "var(--ink-muted)";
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
  if (type === "user.steer") return String(data.text ?? "").slice(0, 44);
  if (type === "permission.mode") return `${String(data.mode ?? "")}${data.enforced ? " · enforced" : ""}`;
  if (type === "thinking") return String(data.text ?? "").slice(0, 42);
  if (type === "task.end") return String(data.status ?? "done");
  return "";
}

export function InspectorTraceTab({ events, todos, tasks }: InspectorTraceTabProps) {
  const [openSeq, setOpenSeq] = useState<number | null>(null);
  const doneCount = todos.filter((t) => t.status === "completed" || t.status === "done").length;
  const subtasks = tasks.filter((t) => Boolean(t.parent_task_id));

  return (
    <div className="p-4 space-y-5">
      {todos.length > 0 && (
        <section className="space-y-2">
          <div className="flex items-center justify-between text-[11px]">
            <span className="font-mono-tabular uppercase tracking-wider" style={{ color: "var(--ink-muted)" }}>
              任务锚点 Checklist
            </span>
            <span className="font-mono-tabular" style={{ color: "var(--emerald)" }}>
              {doneCount}/{todos.length}
            </span>
          </div>
          <div className="h-1 w-full rounded-full overflow-hidden" style={{ background: "var(--bg-subtle)" }}>
            <div
              className="h-full rounded-full transition-all duration-300"
              style={{ width: `${(doneCount / Math.max(1, todos.length)) * 100}%`, background: "var(--emerald)" }}
            />
          </div>
          <div className="space-y-1.5 pt-1">
            {todos.map((item, idx) => {
              const completed = item.status === "completed" || item.status === "done";
              const inProg = item.status === "in_progress";
              return (
                <div
                  key={`${idx}-${item.content}`}
                  className="flex items-start gap-2 rounded-lg border px-2.5 py-2 text-[12px]"
                  style={{ background: "var(--bg-surface)", borderColor: "var(--border-hairline)" }}
                >
                  {completed ? (
                    <CheckCircle2 size={13} className="mt-0.5 shrink-0" style={{ color: "var(--emerald)" }} />
                  ) : inProg ? (
                    <Loader2 size={13} className="mt-0.5 shrink-0 animate-spin" style={{ color: "var(--accent)" }} />
                  ) : (
                    <Circle size={13} className="mt-0.5 shrink-0" style={{ color: "var(--ink-muted)" }} />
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
          <div className="text-[11px] font-mono-tabular uppercase tracking-wider" style={{ color: "var(--ink-muted)" }}>
            Subagent 子代理树 ({subtasks.length})
          </div>
          <div className="space-y-1.5">
            {subtasks.map((st) => (
              <div
                key={st.task_id}
                className="rounded-lg border px-2.5 py-2 text-[11.5px] space-y-1"
                style={{ background: "var(--bg-surface)", borderColor: "var(--border-hairline)" }}
              >
                <div className="flex items-center justify-between gap-3">
                  <span className="min-w-0 flex-1 inline-flex items-center gap-1.5 font-medium" style={{ color: "var(--ink-primary)" }}>
                    <GitCommitHorizontal size={12} className="shrink-0" style={{ color: "var(--teal)" }} />
                    <span className="truncate">{st.goal}</span>
                  </span>
                  <span
                    className="font-mono-tabular text-[10px] shrink-0 pl-1"
                    style={{ color: isTaskActive(st.status) ? "var(--accent)" : "var(--emerald)" }}
                  >
                    {st.status}
                  </span>
                </div>
                <div className="font-mono-tabular text-[10.5px]" style={{ color: "var(--ink-muted)" }}>
                  {st.model || "subagent"} · turn {st.turn ?? 1}
                </div>
              </div>
            ))}
          </div>
        </section>
      )}

      <section className="space-y-2">
        <div className="flex items-center justify-between text-[11px]">
          <span className="font-mono-tabular uppercase tracking-wider" style={{ color: "var(--ink-muted)" }}>
            实时事件流
          </span>
          <span className="font-mono-tabular" style={{ color: "var(--ink-muted)" }}>
            {events.length} events
          </span>
        </div>

        {events.length === 0 ? (
          <div className="py-8 text-center text-xs" style={{ color: "var(--ink-muted)" }}>
            发起任务后此处实时呈现 26 类结构化事件
          </div>
        ) : (
          <div className="space-y-1">
            {events.map((env) => {
              const seq = env.event.seq;
              const open = openSeq === seq;
              const tone = eventTone(env.event.type);
              return (
                <div
                  key={`${env.task_id}-${seq}`}
                  className="rounded-lg border overflow-hidden"
                  style={{ background: "var(--bg-surface)", borderColor: "var(--border-hairline)" }}
                >
                  <button
                    type="button"
                    onClick={() => setOpenSeq(open ? null : seq)}
                    className="w-full flex items-center justify-between gap-2 px-2.5 py-1.5 text-left text-[11.5px] cursor-pointer hover:bg-[var(--bg-hover)]"
                  >
                    <div className="flex items-center gap-2 min-w-0">
                      {open ? <ChevronDown size={11} /> : <ChevronRight size={11} />}
                      <span className="h-1.5 w-1.5 rounded-full shrink-0" style={{ background: tone }} />
                      <span className="font-mono-tabular font-medium shrink-0" style={{ color: tone }}>
                        {env.event.type}
                      </span>
                      <span className="truncate text-[11px]" style={{ color: "var(--ink-muted)" }}>
                        {eventBrief(env)}
                      </span>
                    </div>
                    <span className="font-mono-tabular text-[10px] shrink-0" style={{ color: "var(--ink-muted)" }}>
                      {formatClock(env.event.ts)}
                    </span>
                  </button>
                  {open && (
                    <pre
                      className="m-0 border-t p-2.5 text-[10.5px] font-mono-tabular overflow-x-auto max-h-52"
                      style={{ background: "var(--bg-rail)", borderColor: "var(--border-hairline)", color: "var(--ink-secondary)" }}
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
