/**
 * 会话隔离的 reducer 单元测试
 *
 * 跑法：npm run test:session
 * （先由 esbuild 把 store.tsx 打成 .tmp/store.mjs，再 import 纯函数 reducer）
 *
 * 覆盖的是「切会话不串线」的前端那一半：
 *   · 不同会话的消息各自归属
 *   · 旧任务的迟到事件只写回它自己的会话，不会污染当前会话
 *   · 不能把执行流切到别的会话的任务上
 *
 * 后端那一半（会话归属、任务工作目录、重启恢复）在
 * backend/selfcheck_server.py 的 [G] 段。
 */
import assert from "node:assert/strict";
import {
  reducer,
  emptyStore,
  mergeEvents,
  applyEventToTask,
  taskFromEvents,
} from "../.tmp/store.mjs";

let pass = 0;
let fail = 0;

function eq(actual, expected, label) {
  try {
    assert.deepEqual(actual, expected);
    pass += 1;
    console.log(`  [ok] ${label}`);
  } catch {
    fail += 1;
    console.log(`  [X]  ${label}\n       期望 ${JSON.stringify(expected)}，实际 ${JSON.stringify(actual)}`);
  }
}

function ok(cond, label) {
  if (cond) {
    pass += 1;
    console.log(`  [ok] ${label}`);
  } else {
    fail += 1;
    console.log(`  [X]  ${label}`);
  }
}

const now = 1_700_000_000;

function sess(id, ws) {
  return { session_id: id, title: id, workspace_path: ws, created_at: now, updated_at: now };
}
function task(id, sid, goal) {
  return { task_id: id, session_id: sid, goal, status: "running", started_at: now, turn: 0 };
}
function userMsg(id, sid, tid, content) {
  return { message_id: `m_${tid}_user`, session_id: sid, task_id: tid, role: "user", content, created_at: now };
}
function finalEvent(tid, text, seq = 1) {
  return {
    seq,
    ts: now + 1,
    task_id: tid,
    turn: 1,
    type: "final_answer",
    data: { text },
  };
}

console.log("会话隔离（前端 reducer）");

let s = emptyStore();

// ---------------------------------------------------------------- 建两个会话
s = reducer(s, { type: "CREATE_SESSION", session: sess("sA", "D:\\LLMstudy") });
s = reducer(s, { type: "CREATE_SESSION", session: sess("sB", "D:\\Try_agent") });
eq(Object.keys(s.sessions).sort(), ["sA", "sB"], "两个会话独立登记");
eq(s.activeSessionId, "sB", "最后创建的会话被选中");

// ---------------------------------------------------------------- 各自建任务
s = reducer(s, {
  type: "START_TASK",
  task: task("tA", "sA", "ALPHA"),
  userMessage: userMsg("m1", "sA", "tA", "ALPHA"),
});
s = reducer(s, {
  type: "START_TASK",
  task: task("tB", "sB", "BETA"),
  userMessage: userMsg("m2", "sB", "tB", "BETA"),
});
eq(s.messages.sA.map((m) => m.content), ["ALPHA"], "A 只有自己的消息");
eq(s.messages.sB.map((m) => m.content), ["BETA"], "B 只有自己的消息");

// ------------------------------------------------- 切到 B 后，A 的迟到事件回来
s = reducer(s, { type: "SET_ACTIVE_SESSION", sessionId: "sB" });
const beforeB = s.messages.sB.map((m) => m.content);
s = reducer(s, { type: "APPEND_STREAM_EVENT", sseId: 7, event: finalEvent("tA", "A-FINAL") });

eq(s.messages.sB.map((m) => m.content), beforeB, "★ 迟到事件没有写进当前会话 B");
ok(s.messages.sA.some((m) => m.content === "A-FINAL"), "★ 迟到事件回到了它自己的会话 A");
eq(s.events.tA.length, 1, "事件按 task_id 归档");
eq(s.activeSessionId, "sB", "当前会话没有被迟到事件改掉");

// ------------------------------------------------- 不能切到别的会话的任务上
const beforeTask = s.activeTaskId;
s = reducer(s, { type: "SET_ACTIVE_TASK", taskId: "tA" });
eq(s.activeTaskId, beforeTask, "★ 拒绝把执行流切到别的会话的任务");

// ---------------------------------------------------------------- 切回 A
s = reducer(s, { type: "SET_ACTIVE_SESSION", sessionId: "sA" });
// SET_ACTIVE_SESSION 会选该会话最后一个任务
eq(s.activeTaskId, "tA", "切回 A 后执行流指向 A 自己的任务");
eq(s.messages.sA.map((m) => m.content), ["ALPHA", "A-FINAL"], "A 的消息完整且顺序正确");

// ------------------------------------------------- 后端刷新会话列表不能清掉消息
s = reducer(s, {
  type: "HYDRATE_SESSIONS",
  sessions: [sess("sA", "D:\\LLMstudy"), sess("sB", "D:\\Try_agent")],
});
eq(s.messages.sA.length, 2, "HYDRATE 不会清空已有消息");
eq(s.messages.sB.length, 1, "B 的消息也不受影响");
eq(s.activeSessionId, "sA", "刷新后仍停在原会话");

// ------------------------------------------------- 未知 task 的事件直接丢弃
const beforeUnknown = s.events;
s = reducer(s, { type: "APPEND_STREAM_EVENT", sseId: 9, event: finalEvent("t_ghost", "GHOST") });
ok(s.events.t_ghost === undefined, "★ 归属不明的任务事件被丢弃，不会落到当前会话");
eq(s.events, beforeUnknown, "丢弃时不产生新引用");

// ------------------------------------------- 后端说"未通过验证"，前端不能显示成功
// ★ 对应 M3 收尾的门禁修复：repair 任务零改动零命令时后端发
//   task.end(status=aborted, reason=verification_failed)。
//   这里验证前端只按事件如实映射，不会把"循环结束"当成"任务成功"。
function taskEndEvent(tid, status, reason, answer) {
  return { seq: 999, ts: now + 9, task_id: tid, turn: 3, type: "task.end",
           data: { status, reason, answer } };
}
const aborted = reducer(s, {
  type: "APPEND_STREAM_EVENT",
  sseId: 11,
  event: taskEndEvent("tA", "aborted", "verification_failed", "⚠ 未通过验证：没有文件改动"),
});
eq(aborted.tasks.tA.status, "aborted", "★ aborted 不被显示成 done");
eq(aborted.tasks.tA.end_reason, "verification_failed", "★ 原因码原样保留");
ok((aborted.tasks.tA.result || "").includes("未通过验证"), "答复里的机器标注被保留");

const finished = reducer(aborted, {
  type: "APPEND_STREAM_EVENT",
  sseId: 12,
  event: taskEndEvent("tB", "done", "agent_done", "已完成并通过测试"),
});
eq(finished.tasks.tB.status, "done", "正常完成仍是 done");
eq(finished.tasks.tB.end_reason, "agent_done", "正常原因码保留");

// --------------------------------------------------------------------------- //
// 步骤 7：权限模式（选择 / 实际 / 不被事件覆盖）
// --------------------------------------------------------------------------- //
let m = reducer(emptyStore(), {
  type: "START_TASK",
  task: {
    task_id: "tM",
    session_id: "s1",
    goal: "看看目录",
    status: "running",
    model: "",
    created_at: now,
    updated_at: now,
  },
  userMessage: {
    message_id: "mM",
    session_id: "s1",
    task_id: "tM",
    role: "user",
    content: "看看目录",
    created_at: now,
  },
});
eq(m.sessionMode, "workspace-write", "默认权限模式 workspace-write");
eq(m.taskModes.tM, undefined, "没收到事件时没有「实际模式」");

m = reducer(m, { type: "SET_SESSION_MODE", mode: "read-only" });
eq(m.sessionMode, "read-only", "SET_SESSION_MODE 生效");
eq(Object.keys(m.taskModes).length, 0, "★ 改选择不会凭空产生任务实际模式");

const modeEv = {
  seq: 1,
  ts: now + 1,
  task_id: "tM",
  turn: 0,
  type: "permission.mode",
  data: { mode: "read-only", source: "api", tools: 2, enforced: true },
};
m = reducer(m, { type: "APPEND_EVENT", event: modeEv });
eq(m.taskModes.tM.mode, "read-only", "permission.mode 记录到 taskModes");
eq(m.taskModes.tM.enforced, true, "enforced 原样保留（不改写后端结论）");
eq(m.sessionMode, "read-only", "★ 事件不覆盖用户选择（两者语义不同）");

// 反向：后端报告 workspace-write 时，用户选择仍是 read-only → UI 能发现偏差
const drifted = reducer(
  { ...m, sessionMode: "read-only" },
  {
    type: "APPEND_EVENT",
    event: { ...modeEv, seq: 2, task_id: "tM", data: { mode: "workspace-write", source: "default", tools: 7, enforced: false } },
  },
);
eq(drifted.sessionMode, "read-only", "★ 用户选择保持不变");
eq(drifted.taskModes.tM.mode, "workspace-write", "★ 实际模式如实记录（可被 UI 对比出来）");
eq(drifted.taskModes.tM.enforced, false, "★ enforced=false 不被美化");

// 演示模式进出不该重置权限选择（它属于用户偏好，不是会话数据）
const demoed = reducer(m, { type: "ENTER_DEMO" });
eq(demoed.sessionMode, "read-only", "★ 进演示模式保留权限选择");
const exited = reducer(demoed, { type: "EXIT_DEMO" });
eq(exited.sessionMode, "read-only", "★ 退出演示模式保留权限选择");


// --------------------------------------------------------------------------- //
// 历史事件回填：不能被全局游标吞掉（对比表 #49 的配套修复）
// --------------------------------------------------------------------------- //
{
  const thinkEv = (seq) => ({
    seq,
    ts: now + seq,
    task_id: "tH",
    turn: 1,
    type: "thinking",
    data: { text: `片段${seq}`, phase: "act", done: false },
  });

  const st0 = reducer(emptyStore(), { type: "START_TASK", task: task("tH", "s1", "历史回填"), userMessage: userMsg("u", "s1", "tH", "历史回填") });

  // 模拟"此刻别处有事件在流"：游标已经跑到 100
  let ahead = reducer(st0, {
    type: "APPEND_STREAM_EVENT",
    sseId: 100,
    event: { ...thinkEv(1), task_id: "tOther" },
  });
  eq(ahead.lastEventId, 100, "游标已推进到 100（别的任务在流）");

  // 对照组：用 STREAM 入口回填历史 → 被当成重复投递丢掉（这就是修之前的 bug）
  const wrong = reducer(ahead, { type: "APPEND_STREAM_EVENT", sseId: 2, event: thinkEv(2) });
  eq((wrong.events.tH ?? []).length, 0, "★ 对照组：历史走 STREAM 入口会被游标吞掉（bug 是真的）");

  // 正确做法：历史走 APPEND_EVENT（按 (task_id, seq) 去重，不看全局游标）
  let right = ahead;
  for (const seq of [1, 2, 3]) {
    right = reducer(right, { type: "APPEND_EVENT", event: thinkEv(seq) });
  }
  eq((right.events.tH ?? []).map((e) => e.seq), [1, 2, 3], "★★ 历史走 APPEND_EVENT 三条都在");
  eq(right.lastEventId, 100, "★ 回填历史不改全局游标（SSE 补发基准不能被动）");

  // 幂等：同一批历史再灌一次不会翻倍
  const again = reducer(right, { type: "APPEND_EVENT", event: thinkEv(2) });
  eq((again.events.tH ?? []).length, 3, "★ 重复回填按 seq 去重");
}

// --------------------------------------------------------------------------- //
// P1 §3.4：高频 SSE Delta Reducer 复杂度与引用稳定性
// --------------------------------------------------------------------------- //
{
  const mkEv = (seq, type = "thinking", data = { text: `d${seq}` }, turn = 1, tid = "tPerf") => ({
    seq,
    ts: now + seq,
    task_id: tid,
    turn,
    type,
    data,
  });

  // ---- 1. mergeEvents 快路径、去重与乱序二分插入 ----
  const e1 = mkEv(1);
  const e2 = mkEv(2);
  const e4 = mkEv(4);
  const e3 = mkEv(3);
  const seq12 = mergeEvents([e1], [e2]);
  eq(seq12.map((e) => e.seq), [1, 2], "★ mergeEvents 单调递增尾部追加正确");
  const dupTail = mergeEvents(seq12, [e2]);
  ok(dupTail === seq12, "★ mergeEvents 尾部重复 O(1) 返回原引用");

  const seq124 = mergeEvents(seq12, [e4]);
  const seq1234 = mergeEvents(seq124, [e3]);
  eq(seq1234.map((e) => e.seq), [1, 2, 3, 4], "★ mergeEvents 乱序单条二分插入保持有序");
  const dupMid = mergeEvents(seq1234, [mkEv(2)]);
  ok(dupMid === seq1234, "★ mergeEvents 乱序重复返回原引用");

  const batchMerged = mergeEvents([e1, e4], [mkEv(4), mkEv(3), mkEv(2), mkEv(3), mkEv(5)]);
  eq(batchMerged.map((e) => e.seq), [1, 2, 3, 4, 5], "★ mergeEvents 批量合并含批内重复与乱序正确去重排序");

  // ---- 2. applyEventToTask 与 taskFromEvents 等价性及引用稳定性 ----
  const baseTask = task("tPerf", "s1", "性能压测");
  baseTask.turn = 1;
  const tAfterThink = applyEventToTask(baseTask, mkEv(10, "thinking", { text: "tok" }, 1));
  ok(tAfterThink === baseTask, "★ 同轮 thinking delta 不改变 Task 引用");

  const stream = [
    mkEv(1, "thinking", { text: "a" }, 1),
    mkEv(2, "approval.request", { approval_id: "ap1" }, 1),
    mkEv(3, "approval.decision", { approval_id: "ap1", status: "approved" }, 2),
    mkEv(4, "final_answer", { text: "阶段结论" }, 2),
    mkEv(5, "task.end", { status: "done", reason: "agent_done", answer: "最终答案" }, 2),
  ];
  let incTask = baseTask;
  for (const ev of stream) incTask = applyEventToTask(incTask, ev);
  const fullTask = taskFromEvents(baseTask, stream);
  eq(incTask, fullTask, "★ applyEventToTask 增量序列与 taskFromEvents 全量重放完全一致");

  // ---- 3. reducer APPEND_EVENT：引用稳定 / 乱序回退 / 3000 条高压耗时 ----
  let st = reducer(emptyStore(), {
    type: "START_TASK",
    task: task("tPerf", "s1", "压测"),
    userMessage: userMsg("uPerf", "s1", "tPerf", "压测"),
  });
  st = reducer(st, { type: "APPEND_EVENT", event: mkEv(1, "thinking", { text: "start" }, 1) });
  const tasksRefBeforeDelta = st.tasks;
  st = reducer(st, { type: "APPEND_EVENT", event: mkEv(2, "thinking", { text: "delta" }, 1) });
  ok(st.tasks === tasksRefBeforeDelta, "★ 同轮高频 thinking delta 保持 state.tasks 引用稳定");

  // 乱序回退：先到 seq=5 approval.decision，后到 seq=3 approval.request
  let stOop = reducer(emptyStore(), {
    type: "START_TASK",
    task: task("tOop", "s1", "乱序"),
    userMessage: userMsg("uOop", "s1", "tOop", "乱序"),
  });
  stOop = reducer(stOop, {
    type: "APPEND_EVENT",
    event: mkEv(5, "approval.decision", { approval_id: "ap_oop", status: "approved" }, 1, "tOop"),
  });
  stOop = reducer(stOop, {
    type: "APPEND_EVENT",
    event: mkEv(3, "approval.request", { approval_id: "ap_oop" }, 1, "tOop"),
  });
  eq(stOop.events.tOop.map((e) => e.seq), [3, 5], "乱序审批事件按 seq 排好");
  eq(stOop.tasks.tOop.status, "running", "★ 乱序补发走 taskFromEvents 回退，最终状态仍为 running");

  // 高频 3,000 条递增 delta 压测
  let stStress = reducer(emptyStore(), {
    type: "START_TASK",
    task: task("t3k", "s1", "3000条delta"),
    userMessage: userMsg("u3k", "s1", "t3k", "3000条delta"),
  });
  const t0 = performance.now();
  for (let i = 1; i <= 3000; i += 1) {
    stStress = reducer(stStress, {
      type: "APPEND_EVENT",
      event: mkEv(i, "thinking", { text: `chunk-${i}` }, 1, "t3k"),
    });
  }
  const elapsedMs = performance.now() - t0;
  const ev3k = stStress.events.t3k ?? [];
  ok(
    ev3k.length === 3000 && ev3k[0].seq === 1 && ev3k[2999].seq === 3000 && elapsedMs < 500,
    `★ 3000 条高频递增 APPEND_EVENT 用时 ${elapsedMs.toFixed(1)}ms (< 500ms)`,
  );

  // ---- 4. Wave 2：user.steer 事件投影到 ChatView 消息（queued + applied 幂等去重 + 会话隔离）----
  let stSteer = reducer(emptyStore(), { type: "CREATE_SESSION", session: sess("sS1", "D:\\P1") });
  stSteer = reducer(stSteer, { type: "CREATE_SESSION", session: sess("sS2", "D:\\P2") });
  stSteer = reducer(stSteer, {
    type: "START_TASK",
    task: task("tS1", "sS1", "原任务"),
    userMessage: userMsg("uS1", "sS1", "tS1", "原任务"),
  });
  stSteer = reducer(stSteer, { type: "SET_ACTIVE_SESSION", sessionId: "sS2" });
  stSteer = reducer(stSteer, {
    type: "APPEND_EVENT",
    event: mkEv(1, "user.steer", { steer_id: "st_abc", text: "改查 b.py", status: "queued" }, 1, "tS1"),
  });
  stSteer = reducer(stSteer, {
    type: "APPEND_EVENT",
    event: mkEv(2, "user.steer", { steer_id: "st_abc", text: "改查 b.py", status: "applied" }, 2, "tS1"),
  });
  const s1Steers = (stSteer.messages.sS1 ?? []).filter((m) => m.kind === "steer");
  const s2Msgs = stSteer.messages.sS2 ?? [];
  ok(
    s1Steers.length === 1
      && s1Steers[0].message_id === "m_tS1_steer_st_abc"
      && s1Steers[0].content === "改查 b.py"
      && s2Msgs.length === 0,
    "★★ user.steer queued+applied 按 steer_id 幂等生成 1 条插话消息且严格隔离在所属会话",
  );
}

console.log(`\n结果：${pass}/${pass + fail} 通过`);
if (fail > 0) process.exitCode = 1;
