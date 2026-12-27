import { Button, ScrollArea, SegmentedControl, Select } from "glisse";
import { PanelRightClose, RotateCcw } from "lucide-react";
import { useMemo } from "react";
import type { InspectorTab } from "../store/atelierReducer";
import { useActiveSessionBundle, useAtelier } from "../store/useAtelierStore";
import { deriveTaskTelemetry } from "../utils/telemetry";
import { AppleInspectorAnalytics } from "./AppleInspectorAnalytics";
import { AppleInspectorArtifacts } from "./AppleInspectorArtifacts";
import { AppleInspectorTelemetry } from "./AppleInspectorTelemetry";
import { AppleInspectorTrace } from "./AppleInspectorTrace";

const TAB_ITEMS = [
  { value: "trace", label: "轨迹" },
  { value: "telemetry", label: "计量" },
  { value: "artifacts", label: "工件" },
  { value: "analytics", label: "统计" },
];

interface AppleInspectorProps {
  onOpenArtifactModal: (initialPath?: string, compareMode?: boolean) => void;
  onOpenGovernance: () => void;
}

export function AppleInspector({ onOpenArtifactModal, onOpenGovernance }: AppleInspectorProps) {
  const { state, dispatch, restartMcpServer, loadStats, inspectTask } = useAtelier();
  const { tasks, inspectedTask, inspectedEvents, isInspectingCustomTask } = useActiveSessionBundle();
  const telemetry = useMemo(() => deriveTaskTelemetry(inspectedEvents), [inspectedEvents]);

  const taskSelectItems = useMemo(
    () =>
      tasks.map((t, idx) => ({
        value: t.task_id,
        label: `${t.parent_task_id ? "↳ " : `#${idx + 1} `}${t.goal.slice(0, 26)}${t.goal.length > 26 ? "…" : ""}`,
      })),
    [tasks],
  );

  return (
    <aside
      className="relative flex h-full w-[380px] shrink-0 flex-col border-l"
      style={{ background: "var(--bg-rail)", borderColor: "var(--border-hairline)", zIndex: 2 }}
    >
      <div
        className="absolute inset-x-0 top-0 flex items-center justify-between gap-2 px-3 py-3"
        style={{ zIndex: 3 }}
      >
        <div className="flex-1 min-w-0">
          <SegmentedControl
            aria-label="检视面板切换"
            size="sm"
            items={TAB_ITEMS}
            value={state.inspectorTab}
            onValueChange={(tab) => dispatch({ type: "TOGGLE_INSPECTOR", open: true, tab: tab as InspectorTab })}
            style={{ width: "100%" }}
          />
        </div>
        <div className="shrink-0">
          <Button
            size="sm"
            icon={<PanelRightClose />}
            aria-label="收起检视栏"
            onClick={() => dispatch({ type: "TOGGLE_INSPECTOR", open: false })}
          />
        </div>
      </div>

      <ScrollArea bar={56} className="flex-1 min-h-0">
        {(state.inspectorTab === "trace" || state.inspectorTab === "telemetry") && tasks.length > 1 && inspectedTask && (
          <div className="px-4 pt-3 pb-0 space-y-2">
            <div className="flex items-center gap-2">
              <div className="flex-1 min-w-0">
                <Select
                  aria-label="切换检视的任务或子代理"
                  size="sm"
                  items={taskSelectItems}
                  value={inspectedTask.task_id}
                  onValueChange={(tid) => void inspectTask(tid)}
                  style={{ width: "100%" }}
                />
              </div>
              {isInspectingCustomTask && (
                <Button
                  size="sm"
                  icon={<RotateCcw />}
                  aria-label="返回最新主任务"
                  onClick={() => void inspectTask(null)}
                >
                  最新
                </Button>
              )}
            </div>
            {inspectedTask.parent_task_id && (
              <div
                className="rounded-[10px] px-2.5 py-1 text-[11px] font-mono-tabular"
                style={{ background: "var(--accent-soft)", color: "var(--accent)" }}
              >
                当前正在检视 Subagent 独立事件与缓存遥测
              </div>
            )}
          </div>
        )}

        {state.inspectorTab === "trace" && (
          <AppleInspectorTrace
            events={inspectedEvents}
            todos={telemetry.todos}
            tasks={tasks}
            inspectedTaskId={inspectedTask?.task_id ?? null}
            onSelectTask={(tid) => void inspectTask(tid)}
          />
        )}
        {state.inspectorTab === "telemetry" && (
          <AppleInspectorTelemetry telemetry={telemetry} mcp={state.mcp} onRestartMcp={restartMcpServer} />
        )}
        {state.inspectorTab === "artifacts" && (
          <AppleInspectorArtifacts
            onOpenLightbox={onOpenArtifactModal}
            onOpenGovernance={onOpenGovernance}
          />
        )}
        {state.inspectorTab === "analytics" && (
          <AppleInspectorAnalytics stats={state.stats} days={state.statsDays} onChangeDays={(d) => void loadStats(d)} />
        )}
      </ScrollArea>
    </aside>
  );
}
