import { Cpu, RefreshCw, ShieldCheck } from "lucide-react";
import { useState } from "react";
import type { McpStatus } from "../types/protocol";
import { formatCompactNumber, formatDurationMs, formatPercent } from "../utils/format";
import type { TaskTelemetry } from "../utils/telemetry";

interface AppleInspectorTelemetryProps {
  telemetry: TaskTelemetry;
  mcp: McpStatus | null;
  onRestartMcp: (serverId: string) => Promise<void>;
}

export function AppleInspectorTelemetry({ telemetry, mcp, onRestartMcp }: AppleInspectorTelemetryProps) {
  const [restartingId, setRestartingId] = useState<string | null>(null);
  const radius = 38;
  const circumference = 2 * Math.PI * radius;
  const clamped = Math.max(0, Math.min(1, telemetry.cacheHitRate));
  const dashOffset = circumference * (1 - clamped);
  const maxLlmMs = Math.max(1, ...telemetry.latencies.map((l) => l.llmMs));
  const totalTools = mcp ? (mcp.tools.length || mcp.servers.reduce((acc, s) => acc + s.tools.length, 0)) : 0;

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
      {/* 18px White Hairline Utility Card — Single Action Blue KV Ring */}
      <section
        className="rounded-[18px] border p-4 flex items-center gap-4"
        style={{ background: "var(--bg-surface)", borderColor: "var(--border-hairline)" }}
      >
        <div className="relative h-[90px] w-[90px] shrink-0">
          <svg width="90" height="90" viewBox="0 0 90 90" className="-rotate-90">
            <circle cx="45" cy="45" r={radius} fill="none" stroke="var(--border-hairline)" strokeWidth="6" />
            <circle
              cx="45"
              cy="45"
              r={radius}
              fill="none"
              stroke="var(--accent)"
              strokeWidth="6"
              strokeLinecap="round"
              strokeDasharray={circumference}
              strokeDashoffset={dashOffset}
              style={{ transition: "stroke-dashoffset 0.45s ease" }}
            />
          </svg>
          <div className="absolute inset-0 flex flex-col items-center justify-center">
            <span className="font-mono-tabular text-[17px] font-semibold leading-none" style={{ color: "var(--ink-primary)" }}>
              {formatPercent(clamped, 0)}
            </span>
            <span className="text-[9.5px] mt-1 font-mono-tabular uppercase" style={{ color: "var(--accent)" }}>
              KV Hit
            </span>
          </div>
        </div>

        <div className="min-w-0 flex-1 space-y-1.5">
          <div className="text-[13.5px] font-semibold" style={{ color: "var(--ink-primary)" }}>
            Prompt 前缀缓存
          </div>
          <div className="font-mono-tabular text-[12px]" style={{ color: "var(--ink-secondary)" }}>
            {formatCompactNumber(telemetry.cachedTokens)} / {formatCompactNumber(telemetry.promptTokens)} tok
          </div>
          <div className="flex flex-wrap gap-x-3 gap-y-0.5 font-mono-tabular text-[11px]" style={{ color: "var(--ink-muted)" }}>
            <span>输出 {formatCompactNumber(telemetry.completionTokens)}</span>
            {telemetry.reasoningTokens > 0 && <span>思考 {formatCompactNumber(telemetry.reasoningTokens)}</span>}
            {telemetry.avgTtftMs > 0 && <span>TTFT {formatDurationMs(telemetry.avgTtftMs)}</span>}
          </div>
        </div>
      </section>

      {telemetry.permissionMode && (
        <section
          className="rounded-[11px] border px-3.5 py-2.5 flex items-center justify-between text-[12.5px]"
          style={{ background: "var(--bg-surface)", borderColor: "var(--border-hairline)" }}
        >
          <span className="inline-flex items-center gap-1.5" style={{ color: "var(--ink-secondary)" }}>
            <ShieldCheck size={14} style={{ color: "var(--accent)" }} />
            沙箱权限契约
          </span>
          <span className="font-mono-tabular text-[11.5px] font-semibold" style={{ color: "var(--accent)" }}>
            {telemetry.permissionMode}
            {telemetry.permissionEnforced ? " · enforced" : ""}
          </span>
        </section>
      )}

      {telemetry.latencies.length > 0 && (
        <section
          className="rounded-[18px] border p-4 space-y-3"
          style={{ background: "var(--bg-surface)", borderColor: "var(--border-hairline)" }}
        >
          <div className="flex items-center justify-between text-[12px]">
            <span className="font-semibold" style={{ color: "var(--ink-primary)" }}>
              各轮 LLM 延迟与缓存
            </span>
            <span className="font-mono-tabular text-[11px]" style={{ color: "var(--ink-muted)" }}>
              {telemetry.llmCalls} calls
            </span>
          </div>
          <div className="space-y-2">
            {telemetry.latencies.map((pt, idx) => (
              <div key={`${pt.turn}-${idx}`} className="space-y-1">
                <div className="flex items-center justify-between font-mono-tabular text-[11px]">
                  <span style={{ color: "var(--ink-secondary)" }}>Turn {pt.turn || idx + 1}</span>
                  <span style={{ color: "var(--ink-muted)" }}>
                    {formatDurationMs(pt.llmMs)} · KV {formatPercent(pt.cacheRate, 0)}
                  </span>
                </div>
                <div className="h-1.5 w-full rounded-full overflow-hidden" style={{ background: "var(--border-hairline)" }}>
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
        <div className="flex items-center justify-between text-[12px]">
          <span className="inline-flex items-center gap-1.5 font-semibold" style={{ color: "var(--ink-primary)" }}>
            <Cpu size={13} style={{ color: "var(--accent)" }} /> MCP 服务节点
          </span>
          <span className="font-mono-tabular text-[11px]" style={{ color: "var(--ink-muted)" }}>
            {totalTools} tools
          </span>
        </div>

        {!mcp || mcp.servers.length === 0 ? (
          <div
            className="rounded-[18px] border px-3 py-5 text-center text-[12.5px]"
            style={{ background: "var(--bg-surface)", borderColor: "var(--border-hairline)", color: "var(--ink-muted)" }}
          >
            当前未挂载 MCP 服务
          </div>
        ) : (
          <div className="space-y-2">
            {mcp.servers.map((srv) => {
              const healthy = srv.state === "connected";
              return (
                <div
                  key={srv.id}
                  className="rounded-[18px] border p-3.5 flex items-center justify-between gap-2"
                  style={{ background: "var(--bg-surface)", borderColor: "var(--border-hairline)" }}
                >
                  <div className="min-w-0">
                    <div className="flex items-center gap-2">
                      <span
                        className="h-2 w-2 rounded-full shrink-0"
                        style={{ background: healthy ? "var(--accent)" : "var(--ink-muted)" }}
                      />
                      <span className="text-[13px] font-mono-tabular font-semibold truncate" style={{ color: "var(--ink-primary)" }}>
                        {srv.id}
                      </span>
                    </div>
                    <div className="mt-1 text-[11px] font-mono-tabular truncate" style={{ color: "var(--ink-muted)" }}>
                      {srv.error ? srv.error : `${srv.tools.length} 个工具已就绪`}
                    </div>
                  </div>
                  <button
                    type="button"
                    disabled={restartingId === srv.id}
                    onClick={() => void triggerRestart(srv.id)}
                    className="inline-flex items-center gap-1 rounded-[11px] border px-2.5 py-1.5 text-[11.5px] cursor-pointer apple-press disabled:opacity-45"
                    style={{
                      background: "var(--bg-pearl)",
                      borderColor: "var(--border-hairline)",
                      color: "var(--ink-secondary)",
                    }}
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
