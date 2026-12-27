import { CornerDownRight, Sparkles, WifiOff } from "lucide-react";
import { useEffect, useMemo, useRef } from "react";
import { useActiveSessionBundle, useAtelier } from "../store/useAtelierStore";
import { formatClock, isTaskActive } from "../utils/format";
import { deriveTaskTelemetry } from "../utils/telemetry";
import { AskUserCard } from "./AskUserCard";
import { ExecutionCapsule } from "./ExecutionCapsule";
import { LoomLogo } from "./LoomLogo";
import { MarkdownContent } from "./MarkdownContent";

interface ConversationCanvasProps {
  onQuickPrompt: (prompt: string) => void;
  onRequestFork: (taskId: string, seq: number) => void;
}

const STARTER_PROMPTS = [
  {
    tag: "HARNESS",
    title: "审计当前仓库的 Agent 循环与缓存命中",
    prompt: "检查当前工作区的 Agent 主循环与工具并发调度，分析 KV Cache 命中率优化空间并列出具体改动点。",
  },
  {
    tag: "EDIT & TEST",
    title: "多段原子重构并运行回归自检",
    prompt: "梳理核心模块中的边界条件缺陷，使用多段原子编辑修复并执行对应自检脚本验证通过。",
  },
  {
    tag: "VISUAL",
    title: "生成模块调用关系 SVG 交互架构图",
    prompt: "分析后端服务端点与事件总线的协作流，用清晰的分层 SVG 架构图可视化呈现出来。",
  },
];

export function ConversationCanvas({ onQuickPrompt, onRequestFork }: ConversationCanvasProps) {
  const { state, dispatch, enterDemoMode, submitAskUser } = useAtelier();
  const { session, messages, tasks, activeRunningTask } = useActiveSessionBundle();
  const bottomRef = useRef<HTMLDivElement>(null);

  const taskMap = useMemo(() => new Map(tasks.map((t) => [t.task_id, t])), [tasks]);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [messages.length, activeRunningTask?.task_id, state.eventsByTask[activeRunningTask?.task_id ?? ""]?.length]);

  const renderedCapsuleTasks = new Set<string>();
  const latestRunningEvents = activeRunningTask ? (state.eventsByTask[activeRunningTask.task_id] ?? []) : [];
  const runningTelemetry = useMemo(() => deriveTaskTelemetry(latestRunningEvents), [latestRunningEvents]);

  if (!session || (messages.length === 0 && tasks.length === 0)) {
    return (
      <div className="flex-1 overflow-y-auto px-6 py-10 flex flex-col items-center justify-center">
        <div className="w-full max-w-[720px] space-y-8 animate-fade-up">
          <div className="space-y-3 text-center">
            <div className="inline-flex items-center justify-center mb-1">
              <LoomLogo size={40} />
            </div>
            <h1 className="font-serif-display text-4xl sm:text-[44px] leading-tight tracking-tight m-0" style={{ color: "var(--ink-primary)" }}>
              Weave intent into verified code.
            </h1>
            <p className="text-sm m-0 max-w-md mx-auto" style={{ color: "var(--ink-secondary)" }}>
              Loom Atelier · 面向前沿 Harness 工程的精工工作台。支持运行中插话纠偏、并行只读调度、分支实验与 KV 缓存观测。
            </p>
          </div>

          {state.streamStatus === "offline" && !state.demoMode && (
            <div
              className="rounded-xl border px-4 py-3 flex flex-wrap items-center justify-between gap-3 text-xs"
              style={{ background: "var(--bg-surface)", borderColor: "var(--border-accent)" }}
            >
              <div className="flex items-center gap-2.5" style={{ color: "var(--ink-secondary)" }}>
                <WifiOff size={15} style={{ color: "var(--accent)" }} />
                <span>未检测到本地 Loom 后端（127.0.0.1:8765），可立即预览完整交互演示工坊。</span>
              </div>
              <button
                type="button"
                onClick={enterDemoMode}
                className="inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 font-medium cursor-pointer"
                style={{ background: "var(--accent)", color: "var(--ink-inverse)" }}
              >
                <Sparkles size={13} />
                体验演示工坊
              </button>
            </div>
          )}

          <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
            {STARTER_PROMPTS.map((item) => (
              <button
                key={item.tag}
                type="button"
                onClick={() => onQuickPrompt(item.prompt)}
                className="group text-left rounded-xl border p-4 transition-all cursor-pointer hover:-translate-y-0.5"
                style={{ background: "var(--bg-surface)", borderColor: "var(--border-hairline)" }}
              >
                <span className="font-mono-tabular text-[10px] tracking-widest block mb-2" style={{ color: "var(--accent)" }}>
                  {item.tag}
                </span>
                <div className="text-[13.5px] font-medium leading-snug mb-1.5" style={{ color: "var(--ink-primary)" }}>
                  {item.title}
                </div>
                <p className="text-[12px] leading-relaxed m-0 line-clamp-2" style={{ color: "var(--ink-muted)" }}>
                  {item.prompt}
                </p>
              </button>
            ))}
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="flex-1 overflow-y-auto px-4 sm:px-8 pt-6 pb-52">
      <div className="mx-auto w-full max-w-[820px] space-y-6">
        {messages.map((msg) => {
          const isSteer = msg.kind === "steer";
          const isUser = msg.role === "user" && !isSteer;
          const isAssistant = msg.role === "assistant";
          const linkedTask = msg.task_id ? taskMap.get(msg.task_id) : undefined;
          const shouldRenderCapsule =
            isAssistant && linkedTask && !renderedCapsuleTasks.has(linkedTask.task_id);
          if (shouldRenderCapsule && linkedTask) renderedCapsuleTasks.add(linkedTask.task_id);

          if (isUser) {
            return (
              <div key={msg.message_id} className="flex justify-end animate-fade-up">
                <div
                  className="max-w-[82%] rounded-2xl rounded-br-sm border px-4 py-3 text-[14px] leading-relaxed"
                  style={{
                    background: "var(--bg-elevated)",
                    borderColor: "var(--border-strong)",
                    color: "var(--ink-primary)",
                  }}
                >
                  <div className="whitespace-pre-wrap break-words">{msg.content}</div>
                  <div className="mt-1.5 text-right font-mono-tabular text-[10.5px]" style={{ color: "var(--ink-muted)" }}>
                    {formatClock(msg.created_at)}
                  </div>
                </div>
              </div>
            );
          }

          if (isSteer) {
            return (
              <div key={msg.message_id} className="flex justify-end animate-fade-up">
                <div
                  className="max-w-[82%] rounded-2xl border px-4 py-2.5 text-[13.5px] leading-relaxed"
                  style={{
                    background: "var(--accent-soft)",
                    borderColor: "var(--border-accent)",
                    color: "var(--ink-primary)",
                  }}
                >
                  <div className="flex items-center gap-1.5 text-[11px] font-medium mb-1" style={{ color: "var(--accent)" }}>
                    <CornerDownRight size={12} />
                    <span>运行中插话纠偏 · 已实时注入上下文</span>
                  </div>
                  <div className="whitespace-pre-wrap break-words">{msg.content}</div>
                </div>
              </div>
            );
          }

          return (
            <div key={msg.message_id} className="space-y-3 animate-fade-up">
              {shouldRenderCapsule && linkedTask && (
                <ExecutionCapsule
                  task={linkedTask}
                  events={state.eventsByTask[linkedTask.task_id] ?? []}
                  onInspectTrace={() => dispatch({ type: "TOGGLE_INSPECTOR", open: true, tab: "trace" })}
                  onForkFromTask={onRequestFork}
                />
              )}

              <div className="flex items-start gap-3.5">
                <div className="mt-0.5 shrink-0">
                  <LoomLogo size={24} />
                </div>
                <div className="min-w-0 flex-1 space-y-2">
                  <div className="flex items-center gap-2 text-[11.5px]">
                    <span className="font-medium" style={{ color: "var(--ink-primary)" }}>
                      Loom
                    </span>
                    {linkedTask?.model && (
                      <span className="font-mono-tabular text-[11px]" style={{ color: "var(--ink-muted)" }}>
                        {linkedTask.model}
                      </span>
                    )}
                    <span className="font-mono-tabular text-[10.5px]" style={{ color: "var(--ink-muted)" }}>
                      · {formatClock(msg.created_at)}
                    </span>
                  </div>
                  <MarkdownContent content={msg.content} />
                </div>
              </div>
            </div>
          );
        })}

        {activeRunningTask && !renderedCapsuleTasks.has(activeRunningTask.task_id) && isTaskActive(activeRunningTask.status) && (
          <div className="space-y-3 animate-fade-up">
            <ExecutionCapsule
              task={activeRunningTask}
              events={latestRunningEvents}
              onInspectTrace={() => dispatch({ type: "TOGGLE_INSPECTOR", open: true, tab: "trace" })}
              onForkFromTask={onRequestFork}
            />
            {runningTelemetry.pendingAsk && (
              <AskUserCard
                taskId={activeRunningTask.task_id}
                askId={runningTelemetry.pendingAsk.askId}
                questions={runningTelemetry.pendingAsk.questions}
                onSubmit={submitAskUser}
              />
            )}
          </div>
        )}

        <div ref={bottomRef} />
      </div>
    </div>
  );
}
