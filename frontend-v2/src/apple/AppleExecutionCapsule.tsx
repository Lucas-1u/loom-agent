import { Button, Spinner } from "glisse";
import {
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Cpu,
  GitFork,
  Layers,
  RotateCcw,
  Terminal,
  Wrench,
  XCircle,
} from "lucide-react";
import { useMemo, useState } from "react";
import type { EventEnvelope, TaskSnapshot } from "../types/protocol";
import { formatDurationMs, formatPercent, isTaskActive } from "../utils/format";
import { mergeThinkingEnvelopes } from "../utils/mergeThinking";
import { deriveTaskTelemetry, extractToolSteps } from "../utils/telemetry";

interface AppleExecutionCapsuleProps {
  task: TaskSnapshot;
  events: EventEnvelope[];
  onInspectTrace: (taskId: string) => void;
  onForkFromTask: (taskId: string, seq: number) => void;
  onResumeTask?: (taskId: string) => Promise<boolean>;
}

export function AppleExecutionCapsule({
  task,
  events,
  onInspectTrace,
  onForkFromTask,
  onResumeTask,
}: AppleExecutionCapsuleProps) {
  const running = isTaskActive(task.status);
  const canResume = !running && (task.status === "aborted" || task.status === "failed" || task.status === "error");
  const [expanded, setExpanded] = useState(running);
  const [resuming, setResuming] = useState(false);

  const telemetry = useMemo(() => deriveTaskTelemetry(events), [events]);
  const steps = useMemo(() => extractToolSteps(events), [events]);
  const mergedEvents = useMemo(() => mergeThinkingEnvelopes(events), [events]);
  const latestThinking = useMemo(() => {
    const t = [...mergedEvents].reverse().find((e) => e.event.type === "thinking");
    if (!t) return null;
    return {
      text: String(t.event.data.text ?? t.event.data.content ?? ""),
      parts: Number(t.event.data.parts ?? 1),
    };
  }, [mergedEvents]);

  const parallelCount = steps.filter((s) => s.parallel).length;
  const elapsedMs =
    task.started_at && task.ended_at
      ? Math.max(0, (task.ended_at - task.started_at) * 1000)
      : telemetry.totalLlmMs;
  const lastSeq = events[events.length - 1]?.event.seq ?? 1;

  if (events.length === 0 && !running) return null;

  return (
    <div
      className="tahoe-card overflow-hidden"
      style={{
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
            <Spinner size="sm" aria-label="任务运行中" />
          ) : task.status === "failed" || task.status === "error" ? (
            <XCircle size={14} className="shrink-0" style={{ color: "var(--coral)" }} />
          ) : (
            <CheckCircle2 size={14} className="shrink-0" style={{ color: "var(--accent)" }} />
          )}
          <span className="text-[13.5px] font-semibold tracking-[-0.2px] truncate" style={{ color: "var(--ink-primary)" }}>
            {task.status === "awaiting_approval"
              ? "等待高危操作审批…"
              : running
                ? "正在执行任务…"
                : task.status === "aborted"
                  ? `已中止 · ${steps.length} 次工具调用`
                  : task.status === "failed" || task.status === "error"
                    ? `执行异常 · ${steps.length} 次工具调用`
                    : `执行完成 · ${steps.length} 次工具调用`}
          </span>
          {parallelCount > 1 && (
            <span
              className="hidden sm:inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] font-mono-tabular"
              style={{ borderColor: "var(--border-hairline)", color: "var(--ink-secondary)" }}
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
          {latestThinking && latestThinking.text && (
            <div
              className="rounded-[12px] px-3.5 py-2.5 text-[13px] leading-[1.48] border-l-2"
              style={{
                background: "var(--bg-subtle)",
                borderLeftColor: "var(--accent)",
                color: "var(--ink-secondary)",
              }}
            >
              <span className="font-mono-tabular text-[10px] uppercase tracking-[0.06em] block mb-1" style={{ color: "var(--accent)" }}>
                Reasoning Summary{latestThinking.parts > 1 ? ` · 合并 ${latestThinking.parts} 段流式思考` : ""}
              </span>
              {latestThinking.text}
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
                  <div key={step.id} className="tahoe-subcard px-3 py-2 text-[12.5px]">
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

          <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
            <button
              type="button"
              onClick={() => onInspectTrace(task.task_id)}
              className="text-[12.5px] hover:underline cursor-pointer"
              style={{ color: "var(--accent)" }}
            >
              检视该任务轨迹（{events.length} 事件） &rsaquo;
            </button>
            <div className="flex items-center gap-2">
              {canResume && onResumeTask && (
                <Button
                  variant="filled"
                  size="sm"
                  icon={<RotateCcw />}
                  loading={resuming}
                  onClick={async () => {
                    setResuming(true);
                    try {
                      await onResumeTask(task.task_id);
                    } finally {
                      setResuming(false);
                    }
                  }}
                >
                  从断点继续
                </Button>
              )}
              <Button size="sm" icon={<GitFork />} onClick={() => onForkFromTask(task.task_id, lastSeq)}>
                从此处分叉
              </Button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
