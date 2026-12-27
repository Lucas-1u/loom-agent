import type { StatsResponse } from "../types/protocol";
import { formatCompactNumber, formatDurationMs, formatPercent } from "../utils/format";

interface InspectorAnalyticsTabProps {
  stats: StatsResponse | null;
  days: number;
  onChangeDays: (days: number) => void;
}

const DAY_CHOICES = [7, 14, 30, 90];

export function InspectorAnalyticsTab({ stats, days, onChangeDays }: InspectorAnalyticsTabProps) {
  const totals = stats?.totals;
  const rows = stats?.by_day ?? [];
  const maxDayTasks = Math.max(1, ...rows.map((r) => r.tasks));

  return (
    <div className="p-4 space-y-5">
      <div className="flex items-center justify-between">
        <span className="text-[11px] font-mono-tabular uppercase tracking-wider" style={{ color: "var(--ink-muted)" }}>
          工程效能总览
        </span>
        <div className="inline-flex rounded-lg border p-0.5" style={{ background: "var(--bg-surface)", borderColor: "var(--border-hairline)" }}>
          {DAY_CHOICES.map((d) => (
            <button
              key={d}
              type="button"
              onClick={() => onChangeDays(d)}
              className="rounded-md px-2 py-0.5 text-[10.5px] font-mono-tabular cursor-pointer transition-colors"
              style={{
                background: days === d ? "var(--accent-soft)" : "transparent",
                color: days === d ? "var(--accent)" : "var(--ink-muted)",
              }}
            >
              {d}d
            </button>
          ))}
        </div>
      </div>

      {!totals ? (
        <div className="py-12 text-center text-xs" style={{ color: "var(--ink-muted)" }}>
          暂无统计数据
        </div>
      ) : (
        <>
          <div className="grid grid-cols-2 gap-2.5">
            {[
              { label: "完成率", value: formatPercent(totals.success_rate, 1), sub: `${totals.done}/${totals.tasks} 任务`, tone: "var(--emerald)" },
              { label: "全局 KV 命中", value: formatPercent(totals.cache_hit_rate, 1), sub: `${formatCompactNumber(totals.cached_tokens)} cached`, tone: "var(--accent)" },
              { label: "平均首字 TTFT", value: formatDurationMs(totals.avg_first_token_ms), sub: `LLM 均值 ${formatDurationMs(totals.avg_llm_ms)}`, tone: "var(--teal)" },
              { label: "总 Token 吞吐", value: formatCompactNumber(totals.prompt_tokens + totals.completion_tokens), sub: `均 ${totals.avg_turns.toFixed(1)} 轮/任务`, tone: "var(--ink-primary)" },
            ].map((card) => (
              <div
                key={card.label}
                className="rounded-xl border p-3 space-y-1"
                style={{ background: "var(--bg-surface)", borderColor: "var(--border-hairline)" }}
              >
                <div className="text-[10.5px]" style={{ color: "var(--ink-muted)" }}>
                  {card.label}
                </div>
                <div className="font-mono-tabular text-[18px] font-semibold leading-tight" style={{ color: card.tone }}>
                  {card.value}
                </div>
                <div className="font-mono-tabular text-[10px]" style={{ color: "var(--ink-muted)" }}>
                  {card.sub}
                </div>
              </div>
            ))}
          </div>

          <section
            className="rounded-xl border p-3.5 space-y-2"
            style={{ background: "var(--bg-surface)", borderColor: "var(--border-hairline)" }}
          >
            <div className="flex items-center justify-between text-[11px]">
              <span style={{ color: "var(--ink-secondary)" }}>耗时占比 · LLM vs Tool</span>
              <span className="font-mono-tabular" style={{ color: "var(--ink-muted)" }}>
                {Math.round(totals.llm_ratio * 100)}% / {Math.round(totals.tool_ratio * 100)}%
              </span>
            </div>
            <div className="h-2 w-full rounded-full overflow-hidden flex" style={{ background: "var(--bg-subtle)" }}>
              <div style={{ width: `${totals.llm_ratio * 100}%`, background: "var(--accent)" }} />
              <div style={{ width: `${totals.tool_ratio * 100}%`, background: "var(--teal)" }} />
            </div>
          </section>

          {rows.length > 0 && (
            <section
              className="rounded-xl border p-3.5 space-y-2.5"
              style={{ background: "var(--bg-surface)", borderColor: "var(--border-hairline)" }}
            >
              <div className="flex items-center justify-between text-[11px]">
                <span style={{ color: "var(--ink-secondary)" }}>每日任务量分布</span>
                <span className="font-mono-tabular text-[10px]" style={{ color: "var(--ink-muted)" }}>
                  近 {rows.length} 天
                </span>
              </div>
              <svg viewBox={`0 0 ${rows.length * 22} 92`} className="w-full h-[104px] overflow-visible">
                {rows.map((row, idx) => {
                  const x = idx * 22 + 4;
                  const hTotal = Math.max(3, (row.tasks / maxDayTasks) * 66);
                  const hDone = (row.done / Math.max(1, row.tasks)) * hTotal;
                  const hFail = (row.failed / Math.max(1, row.tasks)) * hTotal;
                  return (
                    <g key={row.date}>
                      <title>{`${row.date}: ${row.done} 完成 / ${row.failed} 失败 / ${row.aborted} 中止`}</title>
                      <rect x={x} y={72 - hTotal} width="14" height={hTotal} rx="3" fill="var(--bg-hover)" />
                      <rect x={x} y={72 - hDone} width="14" height={hDone} rx="3" fill="var(--emerald)" opacity="0.88" />
                      {hFail > 0 && (
                        <rect x={x} y={72 - hDone - hFail} width="14" height={hFail} rx="2" fill="var(--coral)" />
                      )}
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
