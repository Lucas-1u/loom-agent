import { Button, ScrollArea } from "glisse";
import { ArrowDown, CornerDownRight, Sparkles, WifiOff } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { MarkdownContent } from "../components/MarkdownContent";
import { useActiveSessionBundle, useAtelier } from "../store/useAtelierStore";
import { formatClock, isTaskActive } from "../utils/format";
import { extractPendingApprovals } from "../utils/mergeThinking";
import { deriveTaskTelemetry } from "../utils/telemetry";
import { AppleApprovalCard } from "./AppleApprovalCard";
import { AppleAskUserCard } from "./AppleAskUserCard";
import { AppleExecutionCapsule } from "./AppleExecutionCapsule";

interface AppleCanvasProps {
  onQuickPrompt: (prompt: string) => void;
  onRequestFork: (taskId: string, seq: number) => void;
}

const STARTERS = [
  {
    tag: "HARNESS",
    title: "审计主循环与 KV 缓存命中",
    prompt: "检查当前工作区的 Agent 主循环与工具并发调度，分析 KV Cache 命中率优化空间并列出具体改动点。",
  },
  {
    tag: "EDIT & TEST",
    title: "多段原子重构并执行回归自检",
    prompt: "梳理核心模块中的边界条件缺陷，使用多段原子编辑修复并执行对应自检脚本验证通过。",
  },
  {
    tag: "VISUAL",
    title: "绘制后端事件流 SVG 架构图",
    prompt: "分析后端服务端点与事件总线的协作流，用清晰的分层 SVG 架构图可视化呈现出来。",
  },
];

function AssistantGlyph() {
  return (
    <div
      className="flex h-[24px] w-[24px] shrink-0 items-center justify-center rounded-[7px]"
      style={{ background: "var(--ink-primary)" }}
    >
      <svg width="13" height="13" viewBox="0 0 24 24" fill="none" aria-hidden="true">
        <path d="M8 5v14M12 5v14M16 5v14" stroke="var(--accent)" strokeWidth="1.8" strokeLinecap="round" />
        <path d="M5 9.5h14M5 14.5h14" stroke="var(--bg-surface-solid)" strokeWidth="2" strokeLinecap="round" />
      </svg>
    </div>
  );
}

export function AppleCanvas({ onQuickPrompt, onRequestFork }: AppleCanvasProps) {
  const { state, enterDemoMode, submitAskUser, resolveApproval, checkAndResumeTask, inspectTask } = useAtelier();
  const { session, messages, tasks, activeRunningTask } = useActiveSessionBundle();
  const scrollRef = useRef<HTMLDivElement>(null);
  const [atBottom, setAtBottom] = useState(true);
  const [missedCount, setMissedCount] = useState(0);
  const lastSessionRef = useRef<string | null>(null);
  const lastSignalRef = useRef(0);

  const taskMap = useMemo(() => new Map(tasks.map((t) => [t.task_id, t])), [tasks]);

  const renderedCapsuleTasks = new Set<string>();
  const latestRunningEvents = activeRunningTask ? (state.eventsByTask[activeRunningTask.task_id] ?? []) : [];
  const runningTelemetry = useMemo(() => deriveTaskTelemetry(latestRunningEvents), [latestRunningEvents]);
  const pendingApprovals = useMemo(() => extractPendingApprovals(latestRunningEvents), [latestRunningEvents]);

  const streamSignal = messages.length + latestRunningEvents.length;

  const handleScroll = useCallback(() => {
    const el = scrollRef.current;
    if (!el) return;
    const distance = el.scrollHeight - el.scrollTop - el.clientHeight;
    const nearBottom = distance <= 56;
    setAtBottom(nearBottom);
    if (nearBottom) setMissedCount(0);
  }, []);

  const scrollToLatest = useCallback(() => {
    const el = scrollRef.current;
    if (!el) return;
    el.scrollTo({ top: el.scrollHeight, behavior: "smooth" });
    setAtBottom(true);
    setMissedCount(0);
  }, []);

  useEffect(() => {
    const sid = session?.session_id ?? null;
    const el = scrollRef.current;
    if (lastSessionRef.current !== sid) {
      lastSessionRef.current = sid;
      lastSignalRef.current = streamSignal;
      setAtBottom(true);
      setMissedCount(0);
      if (el) {
        requestAnimationFrame(() => {
          el.scrollTop = el.scrollHeight;
        });
      }
      return;
    }
    const delta = streamSignal - lastSignalRef.current;
    lastSignalRef.current = streamSignal;
    if (delta <= 0 || !el) return;
    if (atBottom) {
      requestAnimationFrame(() => {
        el.scrollTop = el.scrollHeight;
      });
    } else {
      setMissedCount((n) => n + delta);
    }
  }, [session?.session_id, streamSignal, atBottom]);

  useEffect(() => {
    if (pendingApprovals.length > 0 && scrollRef.current) {
      requestAnimationFrame(() => {
        if (scrollRef.current) {
          scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
        }
      });
      setAtBottom(true);
      setMissedCount(0);
    }
  }, [pendingApprovals.length]);

  if (!session || (messages.length === 0 && tasks.length === 0)) {
    return (
      <ScrollArea bar={64} foot={160} className="flex-1 min-h-0">
        <div className="min-h-full px-6 py-10 flex flex-col items-center justify-center">
          <div className="w-full max-w-[700px] space-y-7">
            <div className="text-center space-y-2">
              <h1 className="apple-display text-[32px] font-semibold tracking-[-0.02em] m-0" style={{ color: "var(--ink-primary)" }}>
                今天想推进哪项工程？
              </h1>
              <p className="text-[15px] font-normal m-0" style={{ color: "var(--ink-muted)" }}>
                Liquid Glass 工作台已就绪 · 支持运行中实时插话纠偏与底部可拖拽分支图谱。
              </p>
            </div>

            {state.streamStatus === "offline" && !state.demoMode && (
              <div className="tahoe-card px-4 py-3 flex flex-wrap items-center justify-between gap-3 text-[13px]">
                <div className="flex items-center gap-2" style={{ color: "var(--ink-secondary)" }}>
                  <WifiOff size={14} style={{ color: "var(--accent)" }} />
                  <span>本地后端（127.0.0.1:8765）未连接，可先加载完整交互演示数据。</span>
                </div>
                <Button variant="filled" size="sm" icon={<Sparkles />} onClick={enterDemoMode}>
                  加载演示数据
                </Button>
              </div>
            )}

            <div className="grid grid-cols-1 sm:grid-cols-3 gap-3.5">
              {STARTERS.map((item) => (
                <button
                  key={item.tag}
                  type="button"
                  onClick={() => onQuickPrompt(item.prompt)}
                  className="tahoe-card text-left p-4 cursor-pointer transition-colors hover:border-[var(--accent)]"
                >
                  <span className="font-mono-tabular text-[10.5px] block mb-2" style={{ color: "var(--accent)" }}>
                    {item.tag}
                  </span>
                  <div className="text-[14.5px] font-semibold leading-snug mb-1.5" style={{ color: "var(--ink-primary)" }}>
                    {item.title}
                  </div>
                  <p className="text-[12.5px] font-normal leading-relaxed m-0 line-clamp-2" style={{ color: "var(--ink-muted)" }}>
                    {item.prompt}
                  </p>
                </button>
              ))}
            </div>
          </div>
        </div>
      </ScrollArea>
    );
  }

  return (
    <div className="relative flex-1 min-h-0 flex flex-col">
      <ScrollArea
        ref={scrollRef}
        onScroll={handleScroll}
        bar={72}
        foot={activeRunningTask ? 212 : 164}
        className="flex-1 min-h-0"
      >
        <div className="mx-auto w-full max-w-[800px] px-5 sm:px-8 py-4 space-y-6">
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
              <div key={msg.message_id} className="flex justify-end">
                <div className="tahoe-card max-w-[80%] px-4 py-3 text-[15px] font-normal leading-[1.48] tracking-[-0.2px]">
                  <div className="whitespace-pre-wrap break-words">{msg.content}</div>
                  <div className="mt-1.5 text-right font-mono-tabular text-[11px]" style={{ color: "var(--ink-muted)" }}>
                    {formatClock(msg.created_at)}
                  </div>
                </div>
              </div>
            );
          }

          if (isSteer) {
            return (
              <div key={msg.message_id} className="flex justify-end">
                <div
                  className="max-w-[80%] rounded-[18px] border px-4 py-2.5 text-[14.5px] font-normal leading-[1.48]"
                  style={{
                    background: "var(--accent-soft)",
                    borderColor: "var(--accent-focus)",
                    color: "var(--ink-primary)",
                  }}
                >
                  <div className="flex items-center gap-1.5 text-[11.5px] font-semibold mb-1" style={{ color: "var(--accent)" }}>
                    <CornerDownRight size={12} />
                    <span>运行中插话纠偏 · 已实时注入上下文</span>
                  </div>
                  <div className="whitespace-pre-wrap break-words">{msg.content}</div>
                </div>
              </div>
            );
          }

          return (
            <div key={msg.message_id} className="space-y-3.5">
              {shouldRenderCapsule && linkedTask && (
                <AppleExecutionCapsule
                  task={linkedTask}
                  events={state.eventsByTask[linkedTask.task_id] ?? []}
                  onInspectTrace={(tid) => void inspectTask(tid, "trace")}
                  onForkFromTask={onRequestFork}
                  onResumeTask={checkAndResumeTask}
                />
              )}

              <div className="tahoe-card p-5 flex items-start gap-3.5">
                <div className="mt-0.5">
                  <AssistantGlyph />
                </div>
                <div className="min-w-0 flex-1 space-y-2">
                  <div className="flex items-center gap-2 text-[12px]">
                    <span className="font-semibold" style={{ color: "var(--ink-primary)" }}>
                      Loom
                    </span>
                    {linkedTask?.model && (
                      <span className="font-mono-tabular text-[11.5px]" style={{ color: "var(--ink-muted)" }}>
                        {linkedTask.model}
                      </span>
                    )}
                    <span className="font-mono-tabular text-[11px]" style={{ color: "var(--ink-muted)" }}>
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
          <div className="space-y-3">
            <AppleExecutionCapsule
              task={activeRunningTask}
              events={latestRunningEvents}
              onInspectTrace={(tid) => void inspectTask(tid, "trace")}
              onForkFromTask={onRequestFork}
              onResumeTask={checkAndResumeTask}
            />
          </div>
        )}

        {activeRunningTask && pendingApprovals.length > 0 && (
          <div className="space-y-3">
            {pendingApprovals.map((ap) => (
              <AppleApprovalCard key={ap.approval_id} item={ap} onResolve={resolveApproval} />
            ))}
          </div>
        )}

        {activeRunningTask && runningTelemetry.pendingAsk && (
          <AppleAskUserCard
            taskId={activeRunningTask.task_id}
            askId={runningTelemetry.pendingAsk.askId}
            questions={runningTelemetry.pendingAsk.questions}
            onSubmit={submitAskUser}
          />
        )}

        </div>
      </ScrollArea>

      {!atBottom && (
        <div
          className="pointer-events-none absolute inset-x-0 flex justify-center"
          style={{ bottom: activeRunningTask ? 214 : 168, zIndex: 4 }}
        >
          <div className="pointer-events-auto">
            <Button size="sm" icon={<ArrowDown />} onClick={scrollToLatest}>
              {missedCount > 0 ? `回到最新 (+${missedCount})` : "回到最新"}
            </Button>
          </div>
        </div>
      )}
    </div>
  );
}
