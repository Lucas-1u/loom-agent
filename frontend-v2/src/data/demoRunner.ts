import type { Dispatch } from "react";
import type { AtelierAction } from "../store/atelierReducer";

interface ActiveDemoRun {
  taskId: string;
  sessionId: string;
  timers: number[];
  steers: string[];
  cancelled: boolean;
}

const activeRuns = new Map<string, ActiveDemoRun>();

export function runDemoTaskSimulation(
  dispatch: Dispatch<AtelierAction>,
  sessionId: string,
  goal: string,
  model: string,
): string {
  const taskId = `demo-task-${Date.now()}`;
  const now = Math.floor(Date.now() / 1000);
  const run: ActiveDemoRun = { taskId, sessionId, timers: [], steers: [], cancelled: false };
  activeRuns.set(taskId, run);

  dispatch({
    type: "UPSERT_TASK",
    task: {
      task_id: taskId,
      session_id: sessionId,
      goal,
      status: "running",
      model,
      created_at: now,
      started_at: now,
      turn: 1,
      events_available: true,
    },
  });
  dispatch({
    type: "APPEND_MESSAGE",
    sessionId,
    message: {
      message_id: `u-${taskId}`,
      session_id: sessionId,
      task_id: taskId,
      role: "user",
      content: goal,
      created_at: now,
    },
  });

  const emit = (delayMs: number, seq: number, turn: number, type: string, data: Record<string, unknown>) => {
    const id = window.setTimeout(() => {
      if (run.cancelled) return;
      dispatch({
        type: "INGEST_ENVELOPE",
        envelope: {
          id: Date.now() + seq,
          task_id: taskId,
          session_id: sessionId,
          event: { seq, ts: Math.floor(Date.now() / 1000), task_id: taskId, turn, type, data },
        },
      });
    }, delayMs);
    run.timers.push(id);
  };

  emit(120, 1, 1, "permission.mode", { mode: "workspace-write", enforced: true });
  emit(240, 2, 1, "tool.call", {
    call_id: `${taskId}-todo`,
    tool: "update_todo",
    args: {
      todos: [
        { content: "并行扫描工作区结构与 LOOM.md 记忆", status: "completed" },
        { content: "响应运行中 Mid-Run Steering 插话纠偏", status: "in_progress" },
        { content: "汇总验证结果并输出观测指标", status: "pending" },
      ],
    },
  });
  emit(360, 3, 1, "thinking", {
    text: `正在分析目标「${goal.slice(0, 48)}」，先并行检查工作区上下文与最近 KV Cache 基线。`,
    phase: "plan",
  });
  emit(540, 3.5, 1, "thinking", {
    text: "你可以在运行期间随时在底部输入框进行 Mid-Run 插话纠偏。",
    phase: "plan",
    done: true,
  });
  emit(780, 4, 1, "tool.call", { call_id: `${taskId}-1`, tool: "list_dir", parallel: true, args: { path: "." } });
  emit(820, 5, 1, "tool.call", { call_id: `${taskId}-2`, tool: "read_file", parallel: true, args: { path: "LOOM.md" } });
  emit(1500, 6, 1, "tool.result", { call_id: `${taskId}-1`, tool: "list_dir", ok: true, duration_ms: 12, output: "backend/ frontend/ frontend-v2/ docs/" });
  emit(1560, 7, 1, "tool.result", { call_id: `${taskId}-2`, tool: "read_file", ok: true, duration_ms: 16, output: "Loaded layered LOOM.md instructions (1.4 KB)" });
  emit(2100, 8, 1, "llm.usage", {
    prompt_tokens: 14200,
    completion_tokens: 410,
    reasoning_tokens: 210,
    cached_tokens: 12180,
    llm_ms: 1180,
    first_token_ms: 270,
  });

  const finishId = window.setTimeout(() => {
    if (run.cancelled) return;
    const steerNote =
      run.steers.length > 0
        ? `\n\n> **已即时吸收运行中插话纠偏（${run.steers.length} 条）**：${run.steers.map((s) => `「${s}」`).join("、")}`
        : "";
    dispatch({
      type: "INGEST_ENVELOPE",
      envelope: {
        id: Date.now() + 99,
        task_id: taskId,
        session_id: sessionId,
        event: {
          seq: 20,
          ts: Math.floor(Date.now() / 1000),
          task_id: taskId,
          turn: 2,
          type: "final_answer",
          data: {
            text: `**[演示工坊模拟响应]** 已完成对「${goal}」的分析与并行上下文检索，KV 前缀缓存命中率 **85.8%**。${steerNote}\n\n启动本地后端 \`python -m backend.server\` 后刷新即可无缝切回真实 Agent 执行。`,
          },
        },
      },
    });
    dispatch({
      type: "INGEST_ENVELOPE",
      envelope: {
        id: Date.now() + 100,
        task_id: taskId,
        session_id: sessionId,
        event: { seq: 21, ts: Math.floor(Date.now() / 1000), task_id: taskId, turn: 2, type: "task.end", data: { status: "done" } },
      },
    });
    activeRuns.delete(taskId);
  }, 5600);
  run.timers.push(finishId);
  return taskId;
}

export function steerDemoRun(dispatch: Dispatch<AtelierAction>, taskId: string, text: string): boolean {
  const run = activeRuns.get(taskId);
  if (!run || run.cancelled) return false;
  run.steers.push(text);
  dispatch({
    type: "INGEST_ENVELOPE",
    envelope: {
      id: Date.now(),
      task_id: taskId,
      session_id: run.sessionId,
      event: {
        seq: 10 + run.steers.length,
        ts: Math.floor(Date.now() / 1000),
        task_id: taskId,
        turn: 1,
        type: "user.steer",
        data: { steer_id: `demo-st-${Date.now()}`, text },
      },
    },
  });
  return true;
}

export function cancelDemoRun(dispatch: Dispatch<AtelierAction>, taskId: string): void {
  const run = activeRuns.get(taskId);
  if (!run) return;
  run.cancelled = true;
  for (const t of run.timers) window.clearTimeout(t);
  activeRuns.delete(taskId);
  dispatch({
    type: "INGEST_ENVELOPE",
    envelope: {
      id: Date.now(),
      task_id: taskId,
      session_id: run.sessionId,
      event: { seq: 99, ts: Math.floor(Date.now() / 1000), task_id: taskId, turn: 1, type: "task.end", data: { status: "aborted" } },
    },
  });
}
