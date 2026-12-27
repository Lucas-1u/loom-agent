import type { AskUserQuestion, EventEnvelope, PermissionMode } from "../types/protocol";

export interface TodoItem {
  content: string;
  status: "completed" | "in_progress" | "pending" | string;
}

export interface LatencyPoint {
  turn: number;
  llmMs: number;
  ttftMs: number;
  cacheRate: number;
}

export interface TaskTelemetry {
  promptTokens: number;
  completionTokens: number;
  reasoningTokens: number;
  cachedTokens: number;
  cacheHitRate: number;
  llmCalls: number;
  toolCalls: number;
  avgTtftMs: number;
  totalLlmMs: number;
  latencies: LatencyPoint[];
  todos: TodoItem[];
  permissionMode: PermissionMode | null;
  permissionEnforced: boolean | null;
  pendingAsk: { askId: string; questions: AskUserQuestion[] } | null;
}

export interface ToolExecutionStep {
  id: string;
  seq: number;
  turn: number;
  name: string;
  args: Record<string, unknown>;
  result?: string;
  ok?: boolean;
  durationMs?: number;
  parallel?: boolean;
  source?: "mcp" | "builtin";
}

export function deriveTaskTelemetry(events: EventEnvelope[]): TaskTelemetry {
  let promptTokens = 0;
  let completionTokens = 0;
  let reasoningTokens = 0;
  let cachedTokens = 0;
  let llmCalls = 0;
  let toolCalls = 0;
  let totalLlmMs = 0;
  let ttftSum = 0;
  let ttftCount = 0;
  const latencies: LatencyPoint[] = [];
  let todos: TodoItem[] = [];
  let permissionMode: PermissionMode | null = null;
  let permissionEnforced: boolean | null = null;
  let pendingAsk: { askId: string; questions: AskUserQuestion[] } | null = null;

  for (const env of events) {
    const { type, data, turn = 0 } = env.event;
    if (type === "llm.usage") {
      llmCalls += 1;
      const p = Number(data.prompt_tokens ?? 0);
      const c = Number(data.completion_tokens ?? 0);
      const r = Number(data.reasoning_tokens ?? 0);
      const cached = Number(data.cached_tokens ?? 0);
      const llmMs = Number(data.llm_ms ?? data.duration_ms ?? 0);
      const ttftMs = Number(data.first_token_ms ?? 0);
      promptTokens += p;
      completionTokens += c;
      reasoningTokens += r;
      cachedTokens += cached;
      totalLlmMs += llmMs;
      if (ttftMs > 0) {
        ttftSum += ttftMs;
        ttftCount += 1;
      }
      latencies.push({
        turn,
        llmMs,
        ttftMs,
        cacheRate: p > 0 ? cached / p : 0,
      });
    } else if (type === "tool.call") {
      toolCalls += 1;
      const name = String(data.tool ?? data.name ?? "");
      if (name === "update_todo") {
        const args = (data.args ?? data.arguments ?? {}) as Record<string, unknown>;
        if (Array.isArray(args.todos)) {
          todos = args.todos.map((item) => {
            const o = (item ?? {}) as Record<string, unknown>;
            return {
              content: String(o.content ?? o.title ?? ""),
              status: String(o.status ?? "pending"),
            };
          });
        }
      }
    } else if (type === "plan" && Array.isArray(data.steps)) {
      todos = (data.steps as unknown[]).map((s, idx) => ({
        content: typeof s === "string" ? s : String((s as Record<string, unknown>)?.title ?? `Step ${idx + 1}`),
        status: "pending",
      }));
    } else if (type === "permission.mode") {
      if (typeof data.mode === "string") permissionMode = data.mode as PermissionMode;
      if (typeof data.enforced === "boolean") permissionEnforced = data.enforced;
    } else if (type === "user_input.request") {
      const askId = String(data.ask_id ?? "");
      const qs = Array.isArray(data.questions) ? (data.questions as AskUserQuestion[]) : [];
      if (askId && qs.length > 0) pendingAsk = { askId, questions: qs };
    } else if (type === "user_input.response" || type === "user_input.expired") {
      if (pendingAsk && String(data.ask_id ?? "") === pendingAsk.askId) {
        pendingAsk = null;
      }
    }
  }

  return {
    promptTokens,
    completionTokens,
    reasoningTokens,
    cachedTokens,
    cacheHitRate: promptTokens > 0 ? cachedTokens / promptTokens : 0,
    llmCalls,
    toolCalls,
    avgTtftMs: ttftCount > 0 ? Math.round(ttftSum / ttftCount) : 0,
    totalLlmMs: Math.round(totalLlmMs),
    latencies,
    todos,
    permissionMode,
    permissionEnforced,
    pendingAsk,
  };
}

export function extractToolSteps(events: EventEnvelope[]): ToolExecutionStep[] {
  const steps: ToolExecutionStep[] = [];
  const pendingByCallId = new Map<string, ToolExecutionStep>();

  for (const env of events) {
    const { type, data, seq, turn = 0 } = env.event;
    if (type === "tool.call") {
      const name = String(data.tool ?? data.name ?? "tool");
      const callId = String(data.call_id ?? `${turn}-${name}-${seq}`);
      const step: ToolExecutionStep = {
        id: callId,
        seq,
        turn,
        name,
        args: (data.args ?? data.arguments ?? {}) as Record<string, unknown>,
        parallel: Boolean(data.parallel),
        source: name.startsWith("mcp__") ? "mcp" : "builtin",
      };
      steps.push(step);
      pendingByCallId.set(callId, step);
    } else if (type === "tool.result") {
      const callId = String(data.call_id ?? "");
      const name = String(data.tool ?? data.name ?? "");
      const target =
        pendingByCallId.get(callId) ??
        [...steps].reverse().find((s) => s.name === name && s.result === undefined);
      if (target) {
        target.result = String(data.output ?? data.result ?? data.preview ?? "");
        target.ok = data.ok !== false && !data.error;
        if (typeof data.duration_ms === "number") target.durationMs = Math.round(data.duration_ms);
      }
    }
  }
  return steps;
}
