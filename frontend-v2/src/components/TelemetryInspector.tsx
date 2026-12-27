import { Activity, BarChart3, Gauge, PanelRightClose } from "lucide-react";
import { useMemo } from "react";
import type { InspectorTab } from "../store/atelierReducer";
import { useActiveSessionBundle, useAtelier } from "../store/useAtelierStore";
import { deriveTaskTelemetry } from "../utils/telemetry";
import { InspectorAnalyticsTab } from "./InspectorAnalyticsTab";
import { InspectorTelemetryTab } from "./InspectorTelemetryTab";
import { InspectorTraceTab } from "./InspectorTraceTab";

const TABS: Array<{ id: InspectorTab; label: string; icon: typeof Activity }> = [
  { id: "trace", label: "轨迹", icon: Activity },
  { id: "telemetry", label: "计量", icon: Gauge },
  { id: "analytics", label: "统计", icon: BarChart3 },
];

export function TelemetryInspector() {
  const { state, dispatch, restartMcpServer, loadStats } = useAtelier();
  const { tasks, latestEvents } = useActiveSessionBundle();
  const telemetry = useMemo(() => deriveTaskTelemetry(latestEvents), [latestEvents]);

  return (
    <aside
      className="flex h-full w-[356px] shrink-0 flex-col border-l"
      style={{ background: "var(--bg-rail)", borderColor: "var(--border-hairline)" }}
    >
      <div className="flex items-center justify-between gap-2 px-3 py-2.5 border-b" style={{ borderColor: "var(--border-hairline)" }}>
        <div
          className="flex flex-1 rounded-xl p-0.5 border"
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
                className="flex-1 inline-flex items-center justify-center gap-1.5 rounded-lg py-1.5 text-[11.5px] font-medium transition-colors cursor-pointer"
                style={{
                  background: active ? "var(--accent-soft)" : "transparent",
                  color: active ? "var(--accent)" : "var(--ink-secondary)",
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
          onClick={() => dispatch({ type: "TOGGLE_INSPECTOR", open: false })}
          className="rounded-lg p-1.5 transition-colors cursor-pointer hover:bg-[var(--bg-hover)]"
          style={{ color: "var(--ink-muted)" }}
          title="折叠检视面板"
        >
          <PanelRightClose size={15} />
        </button>
      </div>

      <div className="flex-1 overflow-y-auto">
        {state.inspectorTab === "trace" && (
          <InspectorTraceTab events={latestEvents} todos={telemetry.todos} tasks={tasks} />
        )}
        {state.inspectorTab === "telemetry" && (
          <InspectorTelemetryTab telemetry={telemetry} mcp={state.mcp} onRestartMcp={restartMcpServer} />
        )}
        {state.inspectorTab === "analytics" && (
          <InspectorAnalyticsTab
            stats={state.stats}
            days={state.statsDays}
            onChangeDays={(d) => void loadStats(d)}
          />
        )}
      </div>
    </aside>
  );
}
