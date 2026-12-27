import { Activity, BarChart3, Gauge, PanelRightClose } from "lucide-react";
import { useMemo } from "react";
import type { InspectorTab } from "../store/atelierReducer";
import { useActiveSessionBundle, useAtelier } from "../store/useAtelierStore";
import { deriveTaskTelemetry } from "../utils/telemetry";
import { AppleInspectorAnalytics } from "./AppleInspectorAnalytics";
import { AppleInspectorTelemetry } from "./AppleInspectorTelemetry";
import { AppleInspectorTrace } from "./AppleInspectorTrace";

const TABS: Array<{ id: InspectorTab; label: string; icon: typeof Activity }> = [
  { id: "trace", label: "轨迹", icon: Activity },
  { id: "telemetry", label: "计量", icon: Gauge },
  { id: "analytics", label: "统计", icon: BarChart3 },
];

export function AppleInspector() {
  const { state, dispatch, restartMcpServer, loadStats } = useAtelier();
  const { tasks, latestEvents } = useActiveSessionBundle();
  const telemetry = useMemo(() => deriveTaskTelemetry(latestEvents), [latestEvents]);

  return (
    <aside
      className="flex h-full w-[348px] shrink-0 flex-col border-l apple-vibrancy"
      style={{ borderColor: "var(--border-hairline)" }}
    >
      <div className="flex h-[52px] shrink-0 items-center justify-between gap-2 px-3 border-b" style={{ borderColor: "var(--border-hairline)" }}>
        <div
          className="flex flex-1 rounded-full p-0.5 border"
          style={{ background: "var(--bg-surface)", borderColor: "var(--border-hairline)" }}
        >
          {TABS.map((t) => {
            const Icon = t.icon;
            const active = state.inspectorTab === t.id;
            return (
              <button
                key={t.id}
                type="button"
                onClick={() => dispatch({ type: "TOGGLE_INSPECTOR", open: true, tab: t.id })}
                className="flex-1 inline-flex items-center justify-center gap-1.5 rounded-full py-1 text-[12px] cursor-pointer apple-press"
                style={{
                  background: active ? "var(--accent)" : "transparent",
                  color: active ? "#ffffff" : "var(--ink-secondary)",
                  fontWeight: active ? 600 : 400,
                }}
              >
                <Icon size={12} />
                {t.label}
              </button>
            );
          })}
        </div>

        <button
          type="button"
          aria-label="收起检视栏"
          onClick={() => dispatch({ type: "TOGGLE_INSPECTOR", open: false })}
          className="rounded-[8px] p-1.5 cursor-pointer apple-press hover:bg-[var(--bg-hover)]"
          style={{ color: "var(--ink-muted)" }}
        >
          <PanelRightClose size={15} />
        </button>
      </div>

      <div className="flex-1 overflow-y-auto">
        {state.inspectorTab === "trace" && (
          <AppleInspectorTrace events={latestEvents} todos={telemetry.todos} tasks={tasks} />
        )}
        {state.inspectorTab === "telemetry" && (
          <AppleInspectorTelemetry telemetry={telemetry} mcp={state.mcp} onRestartMcp={restartMcpServer} />
        )}
        {state.inspectorTab === "analytics" && (
          <AppleInspectorAnalytics stats={state.stats} days={state.statsDays} onChangeDays={(d) => void loadStats(d)} />
        )}
      </div>
    </aside>
  );
}
