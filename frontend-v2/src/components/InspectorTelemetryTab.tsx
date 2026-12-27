import { Cpu, RefreshCw, ShieldCheck, Zap } from "lucide-react";
import { useState } from "react";
import type { McpStatus } from "../types/protocol";
import { formatCompactNumber, formatDurationMs, formatPercent } from "../utils/format";
import type { TaskTelemetry } from "../utils/telemetry";

interface InspectorTelemetryTabProps {
  telemetry: TaskTelemetry;
  mcp: McpStatus | null;
  onRestartMcp: (serverId: string) => Promise<void>;
}

export function InspectorTelemetryTab({ telemetry, mcp, onRestartMcp }: InspectorTelemetryTabProps) {
  const [restartingId, setRestartingId] = useState<string | null>(null);
  const radius = 38;
  const circumference = 2 * Math.PI * radius;
  const clamped = Math.max(0, Math.min(1, telemetry.cacheHitRate));
  const dashOffset = circumference * (1 - clamped);
  const maxLlmMs = Math.max(1, ...telemetry.latencies.map((l) => l.llmMs));

  const triggerRestart = async (id: string) => {
    setRestartingId(id);
    try {
      await onRestartMcp(id);
    } finally {
      setRestartingId(null);
    }
  };

  return (
    <div className="p-4 space-y-5">
      <section
        className="rounded-2xl border p-4 flex items-center gap-4"
        style={{ background: "var(--bg-surface)", borderColor: "var(--border-hairline)" }}
      >
        <div className="relative h-[92px] w-[92px] shrink-0">
          <svg width="92" height="92" viewBox="0 0 92 92" className="-rotate-90">
            <circle cx="46" cy="46" r={radius} fill="none" stroke="var(--bg-subtle)" strokeWidth="7" />
            <circle
              cx="46"
              cy="46"
              r={radius}
              fill="none"
              stroke="var(--emerald)"
              strokeWidth="7"
              strokeLinecap="round"
              strokeDasharray={circumference}
              strokeDashoffset={dashOffset}
              style={{ transition: "stroke-dashoffset 0.5s cubic-bezier(0.22,1,0.36,1)" }}
            />
          </svg>
          <div className="absolute inset-0 flex flex-col items-center justify-center">
            <span className="font-mono-tabular text-[17px] font-semibold leading-none" style={{ color: "var(--ink-primary)" }}>
              {formatPercent(clamped, 0)}
            </span>
            <span className="text-[9.5px] mt-1 font-mono-tabular uppercase" style={{ color: "var(--emerald)" }}>
              KV Hit
            </span>
          </div>
        </div>

        <div className="min-w-0 flex-1 space-y-1.5">
          <div className="inline-flex items-center gap-1.5 text-xs font-medium" style={{ color: "var(--ink-primary)" }}>
            <Zap size={13} style={{ color: "var(--emerald)" }} />
            Prompt 前缀缓存观测
          </div>
          <div className="font-mono-tabular text-[11.5px]" style={{ color: "var(--ink-secondary)" }}>
            命中 {formatCompactNumber(telemetry.cachedTokens)} / {formatCompactNumber(telemetry.promptTokens)} tok
          </div>
          <div className="flex flex-wrap gap-x-3 gap-y-1 font-mono-tabular text-[10.5px]" style={{ color: "var(--ink-muted)" }}>
            <span>输出 {formatCompactNumber(telemetry.completionTokens)}</span>
            {telemetry.reasoningTokens > 0 && <span>思考 {formatCompactNumber(telemetry.reasoningTokens)}</span>}
            {telemetry.avgTtftMs > 0 && <span>TTFT {formatDurationMs(telemetry.avgTtftMs)}</span>}
          </div>
        </div>
      </section>

      {telemetry.permissionMode && (
        <section
          className="rounded-xl border px-3.5 py-2.5 flex items-center justify-between text-xs"
          style={{ background: "var(--bg-surface)", borderColor: "var(--border-hairline)" }}
        >
          <span className="inline-flex items-center gap-2" style={{ color: "var(--ink-secondary)" }}>
            <ShieldCheck size={14} style={{ color: "var(--accent)" }} />
            沙箱权限契约
          </span>
          <span className="font-mono-tabular text-[11px] px-2 py-0.5 rounded-md" style={{ background: "var(--accent-soft)", color: "var(--accent)" }}>
            {telemetry.permissionMode}
            {telemetry.permissionEnforced ? " · enforced" : ""}
          </span>
        </section>
      )}

      {telemetry.latencies.length > 0 && (
        <section className="space-y-2">
          <div className="flex items-center justify-between text-[11px] font-mono-tabular">
            <span className="uppercase tracking-wider" style={{ color: "var(--ink-muted)" }}>
              各轮 LLM 延迟与缓存
            </span>
            <span style={{ color: "var(--ink-muted)" }}>{telemetry.llmCalls} calls</span>
          </div>
          <div className="space-y-1.5">
            {telemetry.latencies.map((pt, idx) => (
              <div key={`${pt.turn}-${idx}`} className="space-y-1">
                <div className="flex items-center justify-between font-mono-tabular text-[10.5px]">
                  <span style={{ color: "var(--ink-secondary)" }}>Turn {pt.turn || idx + 1}</span>
                  <span style={{ color: "var(--ink-muted)" }}>
                    {formatDurationMs(pt.llmMs)} · KV {formatPercent(pt.cacheRate, 0)}
                  </span>
                </div>
                <div className="h-1.5 w-full rounded-full overflow-hidden" style={{ background: "var(--bg-subtle)" }}>
                  <div
                    className="h-full rounded-full"
                    style={{ width: `${Math.max(8, (pt.llmMs / maxLlmMs) * 100)}%`, background: "var(--accent)" }}
                  />
                </div>
              </div>
            ))}
          </div>
        </section>
      )}

      <section className="space-y-2">
        <div className="flex items-center justify-between text-[11px] font-mono-tabular">
          <span className="uppercase tracking-wider inline-flex items-center gap-1.5" style={{ color: "var(--ink-muted)" }}>
            <Cpu size={12} /> MCP 服务节点
          </span>
          <span style={{ color: "var(--ink-muted)" }}>{mcp?.tools.length ?? 0} tools</span>
        </div>

        {!mcp || mcp.servers.length === 0 ? (
          <div
            className="rounded-xl border px-3 py-4 text-center text-xs"
            style={{ background: "var(--bg-surface)", borderColor: "var(--border-hairline)", color: "var(--ink-muted)" }}
          >
            当前未配置 MCP Server
          </div>
        ) : (
          <div className="space-y-2">
            {mcp.servers.map((srv) => {
              const healthy = srv.state === "connected";
              return (
                <div
                  key={srv.id}
                  className="rounded-xl border p-3 flex items-center justify-between gap-2"
                  style={{ background: "var(--bg-surface)", borderColor: "var(--border-hairline)" }}
                >
                  <div className="min-w-0">
                    <div className="flex items-center gap-2">
                      <span className="h-2 w-2 rounded-full shrink-0" style={{ background: healthy ? "var(--emerald)" : "var(--coral)" }} />
                      <span className="text-xs font-mono-tabular font-medium truncate" style={{ color: "var(--ink-primary)" }}>
                        {srv.id}
                      </span>
                    </div>
                    <div className="mt-1 text-[10.5px] font-mono-tabular truncate" style={{ color: "var(--ink-muted)" }}>
                      {srv.error ? srv.error : `${srv.tools.length} 个工具已挂载`}
                    </div>
                  </div>
                  <button
                    type="button"
                    disabled={restartingId === srv.id}
                    onClick={() => void triggerRestart(srv.id)}
                    className="inline-flex items-center gap-1 rounded-lg border px-2 py-1 text-[11px] cursor-pointer hover:bg-[var(--bg-hover)] disabled:opacity-45"
                    style={{ borderColor: "var(--border-hairline)", color: "var(--ink-secondary)" }}
                    title="热重启该 MCP Server"
                  >
                    <RefreshCw size={11} className={restartingId === srv.id ? "animate-spin" : ""} />
                    重启
                  </button>
                </div>
              );
            })}
          </div>
        )}
      </section>
    </div>
  );
}
