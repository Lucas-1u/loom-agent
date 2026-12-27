import type { EventEnvelope } from "../types/protocol";

const NOW = Math.floor(Date.now() / 1000);

export const DEMO_TASK_EVENTS: Record<string, EventEnvelope[]> = {
  "task-wave3-main": [
    {
      id: 101,
      task_id: "task-wave3-main",
      session_id: "sess-harness-audit",
      event: { seq: 1, ts: NOW - 420, task_id: "task-wave3-main", turn: 1, type: "task.start", data: { goal: "收口 Wave 3 KV Cache 命中率观测与子代理隔离配额", model: "deepseek-reasoner" } },
    },
    {
      id: 102,
      task_id: "task-wave3-main",
      session_id: "sess-harness-audit",
      event: { seq: 2, ts: NOW - 419, task_id: "task-wave3-main", turn: 1, type: "permission.mode", data: { mode: "workspace-write", enforced: true, source: "request" } },
    },
    {
      id: 103,
      task_id: "task-wave3-main",
      session_id: "sess-harness-audit",
      event: { seq: 3, ts: NOW - 418, task_id: "task-wave3-main", turn: 1, type: "thinking", data: { text: "先并行读取 llm/client.py、agent/subtask.py 与 server/stats.py，", phase: "plan" } },
    },
    {
      id: 1031,
      task_id: "task-wave3-main",
      session_id: "sess-harness-audit",
      event: { seq: 3.1, ts: NOW - 418, task_id: "task-wave3-main", turn: 1, type: "thinking", data: { text: "确认 cached_tokens 与只读工具白名单的当前接线位置，", phase: "plan" } },
    },
    {
      id: 1032,
      task_id: "task-wave3-main",
      session_id: "sess-harness-audit",
      event: { seq: 3.2, ts: NOW - 417, task_id: "task-wave3-main", turn: 1, type: "thinking", data: { text: "确保不会破坏现有 SQLite 统计投影兼容性。", phase: "plan", done: true } },
    },
    {
      id: 104,
      task_id: "task-wave3-main",
      session_id: "sess-harness-audit",
      event: { seq: 4, ts: NOW - 417, task_id: "task-wave3-main", turn: 1, type: "llm.usage", data: { prompt_tokens: 12480, completion_tokens: 460, reasoning_tokens: 280, cached_tokens: 8960, llm_ms: 1420, first_token_ms: 340 } },
    },
    {
      id: 105,
      task_id: "task-wave3-main",
      session_id: "sess-harness-audit",
      event: {
        seq: 5,
        ts: NOW - 416,
        task_id: "task-wave3-main",
        turn: 1,
        type: "tool.call",
        data: {
          call_id: "c-todo-1",
          tool: "update_todo",
          args: {
            todos: [
              { content: "补齐 llm.usage cached_tokens 采集与 /api/stats 聚合", status: "completed" },
              { content: "实现 spawn_subtask 只读隔离与硬配额常量", status: "completed" },
              { content: "全量回归 selfcheck_agent 与 selfcheck_subtask", status: "completed" },
            ],
          },
        },
      },
    },
    {
      id: 106,
      task_id: "task-wave3-main",
      session_id: "sess-harness-audit",
      event: { seq: 6, ts: NOW - 415, task_id: "task-wave3-main", turn: 1, type: "tool.call", data: { call_id: "c-r1", tool: "read_file", parallel: true, args: { path: "backend/llm/client.py", start_line: 120, end_line: 210 } } },
    },
    {
      id: 107,
      task_id: "task-wave3-main",
      session_id: "sess-harness-audit",
      event: { seq: 7, ts: NOW - 415, task_id: "task-wave3-main", turn: 1, type: "tool.call", data: { call_id: "c-r2", tool: "read_file", parallel: true, args: { path: "backend/agent/subtask.py", start_line: 1, end_line: 140 } } },
    },
    {
      id: 108,
      task_id: "task-wave3-main",
      session_id: "sess-harness-audit",
      event: { seq: 8, ts: NOW - 415, task_id: "task-wave3-main", turn: 1, type: "tool.call", data: { call_id: "c-r3", tool: "read_file", parallel: true, args: { path: "backend/server/stats.py", start_line: 40, end_line: 160 } } },
    },
    {
      id: 109,
      task_id: "task-wave3-main",
      session_id: "sess-harness-audit",
      event: { seq: 9, ts: NOW - 414, task_id: "task-wave3-main", turn: 1, type: "tool.result", data: { call_id: "c-r1", tool: "read_file", ok: true, duration_ms: 14, output: "91 lines read (prompt_tokens_details.cached_tokens)" } },
    },
    {
      id: 110,
      task_id: "task-wave3-main",
      session_id: "sess-harness-audit",
      event: { seq: 10, ts: NOW - 414, task_id: "task-wave3-main", turn: 1, type: "tool.result", data: { call_id: "c-r2", tool: "read_file", ok: true, duration_ms: 11, output: "140 lines read (SubtaskRunner + ToolRegistry)" } },
    },
    {
      id: 111,
      task_id: "task-wave3-main",
      session_id: "sess-harness-audit",
      event: { seq: 11, ts: NOW - 414, task_id: "task-wave3-main", turn: 1, type: "tool.result", data: { call_id: "c-r3", tool: "read_file", ok: true, duration_ms: 9, output: "120 lines read (SQLite stats aggregation)" } },
    },
    {
      id: 112,
      task_id: "task-wave3-main",
      session_id: "sess-harness-audit",
      event: { seq: 12, ts: NOW - 404, task_id: "task-wave3-main", turn: 2, type: "user.steer", data: { steer_id: "st-88a2", text: "顺便把子代理的配额上限做成显式常量，并附一张可视化的 Loom Harness 架构预览图。" } },
    },
    {
      id: 113,
      task_id: "task-wave3-main",
      session_id: "sess-harness-audit",
      event: { seq: 13, ts: NOW - 402, task_id: "task-wave3-main", turn: 2, type: "llm.usage", data: { prompt_tokens: 16240, completion_tokens: 720, reasoning_tokens: 410, cached_tokens: 14080, llm_ms: 1680, first_token_ms: 295 } },
    },
    {
      id: 114,
      task_id: "task-wave3-main",
      session_id: "sess-harness-audit",
      event: { seq: 14, ts: NOW - 399, task_id: "task-wave3-main", turn: 2, type: "tool.call", data: { call_id: "c-edit-1", tool: "edit_file", args: { path: "backend/agent/subtask.py", edits: 2 } } },
    },
    {
      id: 115,
      task_id: "task-wave3-main",
      session_id: "sess-harness-audit",
      event: { seq: 15, ts: NOW - 398, task_id: "task-wave3-main", turn: 2, type: "tool.result", data: { call_id: "c-edit-1", tool: "edit_file", ok: true, duration_ms: 24, output: "Atomic 2-hunk edit applied (SUBTASK_MAX_TURNS=12, SUBTASK_MAX_TOKENS=60000)" } },
    },
    {
      id: 116,
      task_id: "task-wave3-main",
      session_id: "sess-harness-audit",
      event: { seq: 16, ts: NOW - 394, task_id: "task-wave3-main", turn: 3, type: "tool.call", data: { call_id: "c-sh-1", tool: "run_shell", args: { command: "python -m tests.selfcheck_subtask && python -m tests.selfcheck_agent" } } },
    },
    {
      id: 117,
      task_id: "task-wave3-main",
      session_id: "sess-harness-audit",
      event: { seq: 17, ts: NOW - 386, task_id: "task-wave3-main", turn: 3, type: "tool.result", data: { call_id: "c-sh-1", tool: "run_shell", ok: true, duration_ms: 4820, output: "selfcheck_subtask: 45/45 PASSED\nselfcheck_agent: 977/977 PASSED\n0 failed" } },
    },
    {
      id: 118,
      task_id: "task-wave3-main",
      session_id: "sess-harness-audit",
      event: { seq: 18, ts: NOW - 383, task_id: "task-wave3-main", turn: 3, type: "llm.usage", data: { prompt_tokens: 18420, completion_tokens: 890, reasoning_tokens: 340, cached_tokens: 16890, llm_ms: 1310, first_token_ms: 260 } },
    },
    {
      id: 119,
      task_id: "task-wave3-main",
      session_id: "sess-harness-audit",
      event: { seq: 19, ts: NOW - 380, task_id: "task-wave3-main", turn: 3, type: "task.end", data: { status: "done", reason: "completed" } },
    },
  ],
  "task-wave3-sub1": [
    {
      id: 151,
      task_id: "task-wave3-sub1",
      session_id: "sess-harness-audit",
      event: { seq: 1, ts: NOW - 414, task_id: "task-wave3-sub1", turn: 1, type: "permission.mode", data: { mode: "read-only", enforced: true, source: "subagent" } },
    },
    {
      id: 152,
      task_id: "task-wave3-sub1",
      session_id: "sess-harness-audit",
      event: { seq: 2, ts: NOW - 413, task_id: "task-wave3-sub1", turn: 1, type: "tool.call", data: { call_id: "sub-1", tool: "grep_search", parallel: true, args: { query: "cached_tokens", path: "backend/server" } } },
    },
    {
      id: 153,
      task_id: "task-wave3-sub1",
      session_id: "sess-harness-audit",
      event: { seq: 3, ts: NOW - 412, task_id: "task-wave3-sub1", turn: 1, type: "tool.result", data: { call_id: "sub-1", tool: "grep_search", ok: true, duration_ms: 18, output: "Found 4 references in stats.py and store.py (backward-compatible COALESCE)" } },
    },
    {
      id: 154,
      task_id: "task-wave3-sub1",
      session_id: "sess-harness-audit",
      event: { seq: 4, ts: NOW - 410, task_id: "task-wave3-sub1", turn: 2, type: "llm.usage", data: { prompt_tokens: 4120, completion_tokens: 185, cached_tokens: 3180, llm_ms: 640, first_token_ms: 210 } },
    },
    {
      id: 155,
      task_id: "task-wave3-sub1",
      session_id: "sess-harness-audit",
      event: { seq: 5, ts: NOW - 409, task_id: "task-wave3-sub1", turn: 2, type: "task.end", data: { status: "done", reason: "completed" } },
    },
  ],
  "task-cad-flange": [
    {
      id: 201,
      task_id: "task-cad-flange",
      session_id: "sess-solidworks-cad",
      event: { seq: 1, ts: NOW - 3900, task_id: "task-cad-flange", turn: 1, type: "permission.mode", data: { mode: "workspace-write", enforced: true } },
    },
    {
      id: 202,
      task_id: "task-cad-flange",
      session_id: "sess-solidworks-cad",
      event: { seq: 2, ts: NOW - 3895, task_id: "task-cad-flange", turn: 1, type: "tool.call", data: { call_id: "m-1", tool: "mcp__solidworks__inspect_part", args: { file: "flange_dn80.SLDPRT" } } },
    },
    {
      id: 203,
      task_id: "task-cad-flange",
      session_id: "sess-solidworks-cad",
      event: { seq: 3, ts: NOW - 3890, task_id: "task-cad-flange", turn: 1, type: "tool.result", data: { call_id: "m-1", tool: "mcp__solidworks__inspect_part", ok: true, duration_ms: 610, output: "OD=200mm, BoltCircle=160mm, 8x Ø18mm holes verified." } },
    },
    {
      id: 204,
      task_id: "task-cad-flange",
      session_id: "sess-solidworks-cad",
      event: { seq: 4, ts: NOW - 3885, task_id: "task-cad-flange", turn: 1, type: "llm.usage", data: { prompt_tokens: 8600, completion_tokens: 390, reasoning_tokens: 180, cached_tokens: 6820, llm_ms: 1120, first_token_ms: 280 } },
    },
    {
      id: 205,
      task_id: "task-cad-flange",
      session_id: "sess-solidworks-cad",
      event: { seq: 5, ts: NOW - 3882, task_id: "task-cad-flange", turn: 1, type: "task.end", data: { status: "done" } },
    },
  ],
};
