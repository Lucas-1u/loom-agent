import type { StatsResponse } from "../types/protocol";
import { formatCompactNumber, formatDurationMs, formatPercent } from "../utils/format";

interface AppleInspectorAnalyticsProps {
  stats: StatsResponse | null;
  days: number;
  onChangeDays: (days: number) => void;
}

const DAY_CHOICES = [7, 14, 30, 90];

export function AppleInspectorAnalytics({ stats, days, onChangeDays }: AppleInspectorAnalyticsProps) {
  const totals = stats?.totals;
  const rows = stats?.by_day ?? [];
  const maxDayTasks = Math.max(1, ...rows.map((r) => r.tasks));

  return (
    <div className="p-4 space-y-5">
      <div className="flex items-center justify-between">
        <span className="text-[12.5px] font-semibold" style={{ color: "var(--ink-primary)" }}>
          效能统计
        </span>
        <div
          className="inline-flex rounded-full border p-0.5"
          style={{ background: "var(--bg-surface)", borderColor: "var(--border-hairline)" }}
        >
          {DAY_CHOICES.map((d) => (
            <button
              key={d}
              type="button"
              onClick={() => onChangeDays(d)}
              className="rounded-full px-2.5 py-0.5 text-[11px] font-mono-tabular cursor-pointer apple-press"
              style={{
                background: days === d ? "var(--accent)" : "transparent",
                color: days === d ? "#ffffff" : "var(--ink-muted)",
              }}
            >
              {d}d
            </button>
          ))}
        </div>
      </div>

      {!totals ? (
        <div className="py-12 text-center text-[12.5px]" style={{ color: "var(--ink-muted)" }}>
          暂无统计数据
        </div>
      ) : (
        <>
          <div className="grid grid-cols-2 gap-2.5">
            {[
              { label: "任务完成率", value: formatPercent(totals.success_rate, 1), sub: `${totals.done}/${totals.tasks} 任务`, accent: false },
              { label: "全局 KV 命中", value: formatPercent(totals.cache_hit_rate, 1), sub: `${formatCompactNumber(totals.cached_tokens)} cached`, accent: true },
              { label: "平均 TTFT", value: formatDurationMs(totals.avg_first_token_ms), sub: `LLM ${formatDurationMs(totals.avg_llm_ms)}`, accent: false },
              { label: "Token 总吞吐", value: formatCompactNumber(totals.prompt_tokens + totals.completion_tokens), sub: `均 ${totals.avg_turns.toFixed(1)} 轮/次`, accent: false },
            ].map((card) => (
              <div
                key={card.label}
                className="rounded-[18px] border p-3.5 space-y-1"
                style={{ background: "var(--bg-surface)", borderColor: "var(--border-hairline)" }}
              >
                <div className="text-[11px]" style={{ color: "var(--ink-muted)" }}>
                  {card.label}
                </div>
                <div
                  className="font-mono-tabular text-[19px] font-semibold leading-tight"
                  style={{ color: card.accent ? "var(--accent)" : "var(--ink-primary)" }}
                >
                  {card.value}
                </div>
                <div className="font-mono-tabular text-[10.5px]" style={{ color: "var(--ink-muted)" }}>
                  {card.sub}
                </div>
              </div>
            ))}
          </div>

          <section
            className="rounded-[18px] border p-4 space-y-2.5"
            style={{ background: "var(--bg-surface)", borderColor: "var(--border-hairline)" }}
          >
            <div className="flex items-center justify-between text-[12px]">
              <span className="font-semibold" style={{ color: "var(--ink-primary)" }}>
                耗时分布 · LLM / Tool
              </span>
              <span className="font-mono-tabular text-[11px]" style={{ color: "var(--ink-muted)" }}>
                {Math.round(totals.llm_ratio * 100)}% / {Math.round(totals.tool_ratio * 100)}%
              </span>
            </div>
            <div className="h-2 w-full rounded-full overflow-hidden flex" style={{ background: "var(--border-hairline)" }}>
              <div style={{ width: `${totals.llm_ratio * 100}%`, background: "var(--accent)" }} />
              <div style={{ width: `${totals.tool_ratio * 100}%`, background: "var(--ink-muted)" }} />
            </div>
          </section>

          {rows.length > 0 && (
            <section
              className="rounded-[18px] border p-4 space-y-3"
              style={{ background: "var(--bg-surface)", borderColor: "var(--border-hairline)" }}
            >
              <div className="flex items-center justify-between text-[12px]">
                <span className="font-semibold" style={{ color: "var(--ink-primary)" }}>
                  每日任务趋势
                </span>
                <span className="font-mono-tabular text-[11px]" style={{ color: "var(--ink-muted)" }}>
                  近 {rows.length} 天
                </span>
              </div>
              <svg viewBox={`0 0 ${rows.length * 22} 92`} className="w-full h-[104px] overflow-visible">
                {rows.map((row, idx) => {
                  const x = idx * 22 + 4;
                  const hTotal = Math.max(3, (row.tasks / maxDayTasks) * 66);
                  const hDone = (row.done / Math.max(1, row.tasks)) * hTotal;
                  return (
                    <g key={row.date}>
                      <title>{`${row.date}: ${row.done} 完成 / ${row.failed} 失败 / ${row.aborted} 中止`}</title>
                      <rect x={x} y={72 - hTotal} width="14" height={hTotal} rx="4" fill="var(--border-strong)" />
                      <rect x={x} y={72 - hDone} width="14" height={hDone} rx="4" fill="var(--accent)" />
                      {idx % Math.max(1, Math.floor(rows.length / 5)) === 0 && (
                        <text x={x + 7} y="88" textAnchor="middle" fontSize="8" fill="var(--ink-muted)" className="font-mono-tabular">
                          {row.date.slice(-5)}
                        </text>
                      )}
                    </g>
                  );
                })}
              </svg>
            </section>
          )}
        </>
      )}
    </div>
  );
}
