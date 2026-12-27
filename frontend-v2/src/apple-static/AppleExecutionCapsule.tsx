import {
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Cpu,
  GitFork,
  Layers,
  Loader2,
  Terminal,
  Wrench,
  XCircle,
} from "lucide-react";
import { useMemo, useState } from "react";
import type { EventEnvelope, TaskSnapshot } from "../types/protocol";
import { formatDurationMs, formatPercent, isTaskActive } from "../utils/format";
import { deriveTaskTelemetry, extractToolSteps } from "../utils/telemetry";

interface AppleExecutionCapsuleProps {
  task: TaskSnapshot;
  events: EventEnvelope[];
  onInspectTrace: () => void;
  onForkFromTask: (taskId: string, seq: number) => void;
}

export function AppleExecutionCapsule({ task, events, onInspectTrace, onForkFromTask }: AppleExecutionCapsuleProps) {
  const running = isTaskActive(task.status);
  const [expanded, setExpanded] = useState(running);

  const telemetry = useMemo(() => deriveTaskTelemetry(events), [events]);
  const steps = useMemo(() => extractToolSteps(events), [events]);
  const latestThinking = useMemo(() => {
    const t = [...events].reverse().find((e) => e.event.type === "thinking");
    return t ? String(t.event.data.text ?? t.event.data.content ?? "") : "";
  }, [events]);

  const parallelCount = steps.filter((s) => s.parallel).length;
  const elapsedMs =
    task.started_at && task.ended_at
      ? Math.max(0, (task.ended_at - task.started_at) * 1000)
      : telemetry.totalLlmMs;
  const lastSeq = events[events.length - 1]?.event.seq ?? 1;

  if (events.length === 0 && !running) return null;

  return (
    <div
      className="rounded-[18px] border overflow-hidden"
      style={{
        background: "var(--bg-rail)",
        borderColor: running ? "var(--accent-focus)" : "var(--border-hairline)",
        borderWidth: running ? 1.5 : 1,
      }}
    >
      <button
        type="button"
        onClick={() => setExpanded((v) => !v)}
        className="w-full flex items-center justify-between gap-3 px-4 py-2.5 text-left cursor-pointer hover:bg-[var(--bg-hover)] transition-colors"
      >
        <div className="flex items-center gap-2 min-w-0">
          {expanded ? (
            <ChevronDown size={14} style={{ color: "var(--ink-muted)" }} />
          ) : (
            <ChevronRight size={14} style={{ color: "var(--ink-muted)" }} />
          )}
          {running ? (
            <Loader2 size={14} className="animate-spin shrink-0" style={{ color: "var(--accent)" }} />
          ) : task.status === "failed" || task.status === "error" ? (
            <XCircle size={14} className="shrink-0" style={{ color: "var(--ink-primary)" }} />
          ) : (
            <CheckCircle2 size={14} className="shrink-0" style={{ color: "var(--accent)" }} />
          )}
          <span className="text-[13.5px] font-semibold tracking-[-0.2px] truncate" style={{ color: "var(--ink-primary)" }}>
            {running ? "正在执行任务…" : `执行完成 · ${steps.length} 次工具调用`}
          </span>
          {parallelCount > 1 && (
            <span
              className="hidden sm:inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] font-mono-tabular"
              style={{ background: "var(--bg-surface)", borderColor: "var(--border-hairline)", color: "var(--ink-secondary)" }}
            >
              <Layers size={10} />
              并行 ×{parallelCount}
            </span>
          )}
        </div>

        <div className="flex items-center gap-2.5 shrink-0 font-mono-tabular text-[11.5px]">
          {telemetry.cacheHitRate > 0 && (
            <span
              className="inline-flex items-center rounded-full px-2.5 py-0.5"
              style={{ background: "var(--accent-soft)", color: "var(--accent)" }}
            >
              {formatPercent(telemetry.cacheHitRate, 0)} KV
            </span>
          )}
          {elapsedMs > 0 && <span style={{ color: "var(--ink-muted)" }}>{formatDurationMs(elapsedMs)}</span>}
        </div>
      </button>

      {expanded && (
        <div className="px-4 py-3.5 space-y-3 border-t" style={{ borderColor: "var(--border-hairline)" }}>
          {latestThinking && (
            <div
              className="rounded-[11px] px-3.5 py-2.5 text-[13px] leading-[1.45] border-l-2"
              style={{
                background: "var(--bg-surface)",
                borderLeftColor: "var(--accent)",
                color: "var(--ink-secondary)",
              }}
            >
              <span className="font-mono-tabular text-[10px] uppercase tracking-[0.06em] block mb-1" style={{ color: "var(--accent)" }}>
                Reasoning Summary
              </span>
              {latestThinking}
            </div>
          )}

          {steps.length > 0 && (
            <div className="space-y-1.5">
              {steps.map((step) => {
                const isShell = step.name.includes("shell") || step.name.includes("terminal");
                const argSummary = Object.entries(step.args)
                  .slice(0, 2)
                  .map(([k, v]) => `${k}=${typeof v === "string" ? v : JSON.stringify(v)}`)
                  .join(" · ");
                return (
                  <div
                    key={step.id}
                    className="rounded-[11px] border px-3 py-2 text-[12.5px]"
                    style={{ background: "var(--bg-surface)", borderColor: "var(--border-hairline)" }}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-2 min-w-0">
                        {isShell ? (
                          <Terminal size={12} style={{ color: "var(--ink-secondary)" }} />
                        ) : step.source === "mcp" ? (
                          <Cpu size={12} style={{ color: "var(--accent)" }} />
                        ) : (
                          <Wrench size={12} style={{ color: "var(--ink-muted)" }} />
                        )}
                        <span className="font-mono-tabular font-semibold truncate" style={{ color: "var(--ink-primary)" }}>
                          {step.name}
                        </span>
                        {step.parallel && (
                          <span className="rounded-full px-1.5 py-0.2 text-[10px] font-mono-tabular" style={{ background: "var(--accent-soft)", color: "var(--accent)" }}>
                            parallel
                          </span>
                        )}
                        {argSummary && (
                          <span className="font-mono-tabular text-[11px] truncate" style={{ color: "var(--ink-muted)" }}>
                            {argSummary}
                          </span>
                        )}
                      </div>
                      <span className="font-mono-tabular text-[11px] shrink-0" style={{ color: "var(--ink-muted)" }}>
                        {step.durationMs !== undefined ? formatDurationMs(step.durationMs) : running ? "…" : "ok"}
                      </span>
                    </div>
                    {step.result && (
                      <pre
                        className="mt-1.5 mb-0 whitespace-pre-wrap break-all text-[11.5px] font-mono-tabular line-clamp-3"
                        style={{ color: "var(--ink-secondary)" }}
                      >
                        {step.result}
                      </pre>
                    )}
                  </div>
                );
              })}
            </div>
          )}

          <div className="flex items-center justify-between pt-1 text-[12.5px]">
            <button
              type="button"
              onClick={onInspectTrace}
              className="hover:underline cursor-pointer"
              style={{ color: "var(--accent)" }}
            >
              查看完整 {events.length} 条事件轨迹 &rsaquo;
            </button>
            <button
              type="button"
              onClick={() => onForkFromTask(task.task_id, lastSeq)}
              className="inline-flex items-center gap-1 rounded-full border px-3 py-1 text-[12px] cursor-pointer apple-press"
              style={{ borderColor: "var(--accent)", color: "var(--accent)", background: "transparent" }}
            >
              <GitFork size={11} />
              从此处分叉
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
