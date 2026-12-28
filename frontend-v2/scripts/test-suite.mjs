import assert from "node:assert/strict";
import { existsSync, mkdirSync, readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { rolldown } from "rolldown";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const tmpDir = resolve(root, ".tmp");
mkdirSync(tmpDir, { recursive: true });

async function loadTs(relPath, outName) {
  const outFile = resolve(tmpDir, outName);
  const bundle = await rolldown({
    input: resolve(root, relPath),
    transform: { define: { "import.meta.env": "{}" } },
  });
  await bundle.write({ file: outFile, format: "esm" });
  await bundle.close();
  return import(`${pathToFileURL(outFile).href}?t=${Date.now()}`);
}

let passed = 0;
let failed = 0;
async function test(name, fn) {
  try {
    await fn();
    passed += 1;
    console.log(`  PASS  ${name}`);
  } catch (err) {
    failed += 1;
    console.error(`  FAIL  ${name}\n        ${err instanceof Error ? err.message : String(err)}`);
  }
}

const sseMod = await loadTs("src/services/sse.ts", "sse.mjs");
const mergeMod = await loadTs("src/utils/mergeThinking.ts", "mergeThinking.mjs");
const telMod = await loadTs("src/utils/telemetry.ts", "telemetry.mjs");
const fmtMod = await loadTs("src/utils/format.ts", "format.mjs");
const redMod = await loadTs("src/store/atelierReducer.ts", "atelierReducer.mjs");
const stlMod = await loadTs("src/utils/stlParser.ts", "stlParser.mjs");
const govMod = await loadTs("src/data/demoGovernance.ts", "demoGovernance.mjs");

console.log("\n[1] Backend <-> Frontend 26 EventType Contract");
await test("protocol.ts declares every backend EventType without drift", () => {
  const protoSrc = readFileSync(resolve(root, "src/types/protocol.ts"), "utf8");
  const backendEventsPath = resolve(root, "../backend/events.py");
  assert.ok(existsSync(backendEventsPath), "backend/events.py must exist");
  const pySrc = readFileSync(backendEventsPath, "utf8");
  const enumBlock = /class EventType[\s\S]*?(?=\r?\nclass |\r?\n@|\r?\n# ---|$)/.exec(pySrc)?.[0] ?? "";
  const backendTypes = [...enumBlock.matchAll(/^[ \t]+[A-Z0-9_]+\s*=\s*"([a-z0-9_.]+)"/gm)].map((m) => m[1]);
  assert.ok(backendTypes.length >= 26, `expected >= 26 backend event types, got ${backendTypes.length}`);
  const missing = backendTypes.filter((t) => !protoSrc.includes(`"${t}"`));
  assert.deepEqual(missing, [], `missing EventType(s) in protocol.ts: ${missing.join(", ")}`);
});

console.log("\n[2] Zero-Whitelist SSE Frame Parser");
await test("ignores keepalive comments and empty frames", () => {
  assert.equal(sseMod.parseSseBlock(": keepalive\n: ping"), null);
  assert.equal(sseMod.parseSseBlock(""), null);
});

await test("parses id, event, multi-line data, CRLF, and unknown future event types", () => {
  const frame = sseMod.parseSseBlock("id: 42\r\nevent: future.custom_event\r\ndata: {\"a\":1,\r\ndata: \"b\":2}");
  assert.deepEqual(frame, { id: "42", event: "future.custom_event", data: "{\"a\":1,\n\"b\":2}" });
  const gap = sseMod.parseSseBlock("event: stream.gap\ndata: {\"reason\":\"evicted\"}");
  assert.equal(gap?.event, "stream.gap");
});

console.log("\n[3] Streaming Thinking Merge, Approvals & KV Telemetry");
const env = (seq, type, data = {}, turn = 1, task_id = "t1", session_id = "s1") => ({
  id: seq,
  task_id,
  session_id,
  event: { seq, ts: 1700000000 + seq, task_id, turn, type, data },
});

await test("merges adjacent thinking deltas, absorbs empty done frame, and is idempotent", () => {
  const raw = [
    env(1, "thinking", { text: "先检查", phase: "plan" }, 1),
    env(2, "thinking", { text: "缓存逻辑", phase: "plan" }, 1),
    env(3, "thinking", { text: "", phase: "plan", done: true }, 1),
    env(4, "tool.call", { call_id: "c1", tool: "read_file", parallel: true, args: { path: "a.py" } }, 1),
    env(5, "thinking", { text: "第二段思考", phase: "act" }, 1),
  ];
  const merged = mergeMod.mergeThinkingEnvelopes(raw);
  assert.equal(merged.length, 3);
  assert.equal(merged[0].event.data.text, "先检查缓存逻辑");
  assert.equal(merged[0].event.data.parts, 2);
  assert.equal(merged[0].event.data.done, true);
  assert.equal(merged[0].event.seq, 1);
  assert.deepEqual(mergeMod.mergeThinkingEnvelopes(merged), merged);
});

await test("extractPendingApprovals tracks request/decision/expired lifecycle", () => {
  const list = [
    env(1, "approval.request", { approval_id: "ap1", tool: "run_shell", risk: "exec", action: "rm" }),
    env(2, "approval.request", { approval_id: "ap2", tool: "write_file", risk: "write", action: "save" }),
    env(3, "approval.decision", { approval_id: "ap1", approved: true, status: "approved" }),
  ];
  const pending = mergeMod.extractPendingApprovals(list);
  assert.equal(pending.length, 1);
  assert.equal(pending[0].approval_id, "ap2");
  assert.equal(fmtMod.isTaskActive("awaiting_approval"), true);
});

await test("deriveTaskTelemetry computes KV hit rate, TTFT, todo checklist, and parallel tool steps", () => {
  const evs = [
    env(1, "permission.mode", { mode: "workspace-write", enforced: true }),
    env(2, "llm.usage", { prompt_tokens: 1000, cached_tokens: 800, completion_tokens: 120, reasoning_tokens: 50, llm_ms: 900, first_token_ms: 240 }),
    env(3, "tool.call", { call_id: "u1", tool: "update_todo", args: { todos: [{ content: "step 1", status: "completed" }] } }),
    env(4, "tool.call", { call_id: "r1", tool: "read_file", parallel: true, args: { path: "x.py" } }),
    env(5, "tool.result", { call_id: "r1", tool: "read_file", ok: true, duration_ms: 15, output: "ok" }),
  ];
  const tel = telMod.deriveTaskTelemetry(evs);
  assert.equal(tel.cacheHitRate, 0.8);
  assert.equal(tel.avgTtftMs, 240);
  assert.equal(tel.permissionMode, "workspace-write");
  assert.equal(tel.permissionEnforced, true);
  assert.equal(tel.todos.length, 1);
  const steps = telMod.extractToolSteps(evs);
  assert.equal(steps.find((s) => s.id === "r1")?.durationMs, 15);
  assert.equal(steps.find((s) => s.id === "r1")?.parallel, true);
});

console.log("\n[4] Reducer Monotonic Merge, Steering Dedup & Session Isolation");
await test("deduplicates seq and steer bubbles, tracks approval status, and resets inspectedTaskId on switch", () => {
  const base = {
    demoMode: false, streamStatus: "live", theme: "dark", sidebarOpen: true, inspectorOpen: true,
    inspectorTab: "trace", branchDrawerOpen: false, settingsOpen: false, health: null, llmSettings: null,
    mcp: null, skills: [], stats: null, statsDays: 30, sessions: [], activeSessionId: "s1",
    inspectedTaskId: "t1", messagesBySession: {}, tasksBySession: { s1: [{ task_id: "t1", session_id: "s1", goal: "g", status: "running" }] },
    branchesBySession: {}, eventsByTask: {}, mode: "workspace-write", webSearch: false, selectedModel: "", toast: null,
  };
  let s = redMod.atelierReducer(base, { type: "INGEST_ENVELOPE", envelope: env(5, "user.steer", { steer_id: "st1", text: "纠偏A" }) });
  s = redMod.atelierReducer(s, { type: "INGEST_ENVELOPE", envelope: env(5, "user.steer", { steer_id: "st1", text: "纠偏A" }) });
  assert.equal(s.messagesBySession.s1.length, 1);
  assert.equal(s.messagesBySession.s1[0].kind, "steer");

  s = redMod.atelierReducer(s, { type: "INGEST_ENVELOPE", envelope: env(6, "approval.request", { approval_id: "ap1", tool: "run_shell" }) });
  assert.equal(s.tasksBySession.s1[0].status, "awaiting_approval");
  s = redMod.atelierReducer(s, { type: "INGEST_ENVELOPE", envelope: env(7, "approval.decision", { approval_id: "ap1", approved: true }) });
  assert.equal(s.tasksBySession.s1[0].status, "running");
  s = redMod.atelierReducer(s, { type: "INGEST_ENVELOPE", envelope: env(8, "task.end", { status: "done" }) });
  assert.equal(s.tasksBySession.s1[0].status, "done");

  s = redMod.atelierReducer(s, { type: "SELECT_SESSION", sessionId: "s2" });
  assert.equal(s.inspectedTaskId, null);
});

console.log("\n[5] Domain Artifact 3D STL/OBJ Parser");
await test("parses ASCII STL, OBJ, and builds procedural DN80 flange mesh accurately", () => {
  const ascii = "solid tri\nfacet normal 0 0 1\nouter loop\nvertex 0 0 0\nvertex 10 0 0\nvertex 0 20 0\nendloop\nendfacet\nendsolid tri\n";
  const m1 = stlMod.parseStlBuffer(new TextEncoder().encode(ascii).buffer);
  assert.equal(m1.triangles.length, 1);
  assert.equal(m1.size.x, 10);
  assert.equal(m1.size.y, 20);

  const obj = "v 0 0 0\nv 5 0 0\nv 5 5 0\nv 0 5 0\nf 1 2 3 4\n";
  const m2 = stlMod.parseObjText(obj);
  assert.equal(m2.triangles.length, 2);

  const flange = stlMod.buildDemoFlangeMesh();
  assert.ok(flange.triangles.length > 400);
  assert.ok(Math.abs(flange.size.x - 200) < 1);
  assert.ok(Math.abs(flange.size.z - 42) < 1);
});

console.log("\n[6] Capability Guard & Domain Verifier Governance Contract");
await test("demoGovernance covers all 4 tiers, 3 deterministic verifiers, and approval envelope builder", () => {
  const { DEMO_GOVERNANCE, DEMO_VERIFY_RESULT, buildDemoApprovalEnvelope } = govMod;
  const tiers = new Set(DEMO_GOVERNANCE.capabilities.rules.map((r) => r.tier));
  assert.deepEqual([...tiers].sort(), ["not_implemented", "pilot", "reference_only", "verified"]);
  assert.equal(DEMO_GOVERNANCE.verifiers.count, 4);
  assert.equal(DEMO_VERIFY_RESULT.ok, true);
  assert.equal(DEMO_VERIFY_RESULT.passed, 4);

  const pilotRule = DEMO_GOVERNANCE.capabilities.rules.find((r) => r.tier === "pilot");
  const envApproval = buildDemoApprovalEnvelope("s1", "t1", pilotRule);
  assert.equal(envApproval.event.type, "approval.request");
  assert.ok(String(envApproval.event.data.action).includes("pilot"));
});

console.log(`\nSummary: ${passed} passed, ${failed} failed`);
if (failed > 0) process.exit(1);
