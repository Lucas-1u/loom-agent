import { useEffect, useState } from "react";
import { branchTask, listBranches, type BranchNode } from "../services/api";
import type { Task } from "../features/session/types";

/**
 * 会话分支条（#57 P2 树 / #58 P3 摘要 / #59 连线图）。
 *
 * ★ 只做"看树 + 派生"，不做"原地跳转"：
 *   Loom 的任务绑着预算/计划/checkpoint/文件基线，挪指针会让模型
 *   以为回到过去但现实已经变了。派生是纯新增，可控。
 * ★ ★ 连线图只画"关系"，不改变任何数据：
 *   SVG 是背景层（pointer-events: none），节点还是 HTML 按钮 —— 交互一行没改。
 */

// ---- 布局常量（导出给自检用）----
export const BRANCH_COL_W = 250;
export const BRANCH_ROW_H = 44;
export const BRANCH_NODE_W = 224;
export const BRANCH_NODE_H = 34;

export interface PlacedBranch {
  node: BranchNode;
  depth: number;
  row: number;
}

export interface BranchEdge {
  from: PlacedBranch;
  to: PlacedBranch;
}

/**
 * 把节点列表排成树。纯函数，输入相同输出相同。
 *
 * ★ 用 DFS 分配 row：同一父的子节点连续排列，连线不会交叉。
 * ★ 找不到父节点的（脏数据 / 跨会话残留）当根处理，不静默丢弃。
 */
export function layoutBranchTree(nodes: BranchNode[]): {
  placed: PlacedBranch[];
  edges: BranchEdge[];
  width: number;
  height: number;
} {
  const byId = new Map(nodes.map((n) => [n.node_id, n]));
  const children = new Map<string, BranchNode[]>();
  const roots: BranchNode[] = [];

  for (const n of nodes) {
    const pid = n.parent_node_id;
    if (pid && byId.has(pid)) {
      const arr = children.get(pid) ?? [];
      arr.push(n);
      children.set(pid, arr);
    } else {
      roots.push(n);
    }
  }
  const byTime = (a: BranchNode, b: BranchNode) => a.created_at - b.created_at;
  roots.sort(byTime);
  for (const arr of children.values()) arr.sort(byTime);

  const placed: PlacedBranch[] = [];
  const edges: BranchEdge[] = [];
  let row = 0;
  const walk = (n: BranchNode, depth: number, parent?: PlacedBranch) => {
    const p: PlacedBranch = { node: n, depth, row: row++ };
    placed.push(p);
    if (parent) edges.push({ from: parent, to: p });
    for (const c of children.get(n.node_id) ?? []) walk(c, depth + 1, p);
  };
  for (const r of roots) walk(r, 0);

  const maxDepth = placed.reduce((m, p) => Math.max(m, p.depth), 0);
  return {
    placed,
    edges,
    width: (maxDepth + 1) * BRANCH_COL_W + 16,
    height: Math.max(placed.length * BRANCH_ROW_H, BRANCH_ROW_H),
  };
}

/** 贝塞尔曲线：从父节点右边缘中点 → 子节点左边缘中点 */
export function edgePath(e: BranchEdge): string {
  const x1 = e.from.depth * BRANCH_COL_W + BRANCH_NODE_W;
  const y1 = e.from.row * BRANCH_ROW_H + BRANCH_ROW_H / 2;
  const x2 = e.to.depth * BRANCH_COL_W;
  const y2 = e.to.row * BRANCH_ROW_H + BRANCH_ROW_H / 2;
  const mid = (x1 + x2) / 2;
  return `M ${x1} ${y1} C ${mid} ${y1}, ${mid} ${y2}, ${x2} ${y2}`;
}

// --------------------------------------------------------------------------- //

export interface BranchBarProps {
  sessionId: string;
  workspace: string;
  tasks: Task[];
  activeTaskId: string;
  onSelectTask: (taskId: string) => void;
  onBranched: (taskId: string) => void;
  disabled?: boolean;
}

export function BranchBar({
  sessionId,
  workspace,
  tasks,
  activeTaskId,
  onSelectTask,
  onBranched,
  disabled = false,
}: BranchBarProps) {
  const [nodes, setNodes] = useState<BranchNode[]>([]);
  const [picking, setPicking] = useState(false);
  const [sourceId, setSourceId] = useState("");
  const [fromSeq, setFromSeq] = useState("");
  const [goal, setGoal] = useState("");
  const [label, setLabel] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [note, setNote] = useState("");
  const [withSummary, setWithSummary] = useState(true);
  const [expanded, setExpanded] = useState<string | null>(null);

  const refresh = () => {
    listBranches(sessionId).then(setNodes).catch(() => setNodes([]));
  };

  useEffect(() => {
    setNodes([]);
    setPicking(false);
    if (!sessionId) return;
    refresh();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sessionId]);

  useEffect(() => {
    if (activeTaskId && nodes.some((n) => n.task_id === activeTaskId)) return;
    if (nodes.length) refresh();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tasks.length]);

  const taskOf = (id: string) => tasks.find((t) => t.task_id === id);

  const doBranch = async (source: BranchNode) => {
    const seq = Number(fromSeq);
    if (!Number.isInteger(seq) || seq < 1) {
      setError("请输入正整数消息序号");
      return;
    }
    if (!goal.trim()) {
      setError("分支目标不能为空");
      return;
    }
    setBusy(true);
    setError("");
    setNote("");
    try {
      const result = await branchTask({
        source_task_id: source.task_id,
        from_seq: seq,
        session_id: sessionId,
        workspace,
        goal: goal.trim(),
        label: label.trim(),
        with_summary: withSummary,
      });
      setPicking(false);
      setFromSeq("");
      setGoal("");
      setLabel("");
      refresh();
      onBranched(result.task_id);
      let msg = result.cut_at_seq !== seq
        ? `已退到最近的完整轮次：实际从 seq ${result.cut_at_seq} 分叉`
        : `已从 seq ${result.cut_at_seq} 分叉`;
      if (result.summary) msg += " · 已带上被放弃路径的摘要";
      else if (result.goal_injected) msg += " · 已带上原任务目标";
      setNote(msg);
    } catch (e) {
      setError(e instanceof Error ? e.message : "派生失败");
    } finally {
      setBusy(false);
    }
  };

  const { placed, edges, width, height } = layoutBranchTree(nodes);
  const expandedNode = placed.find((p) => p.node.node_id === expanded)?.node;

  if (!sessionId) return null;

  return (
    <div className="shrink-0 border-b border-ink-800 bg-ink-900/60 px-3 py-1.5">
      <div className="mx-auto max-w-[1040px]">
        <div className="flex items-center gap-2">
          <span className="shrink-0 text-[10.5px] uppercase tracking-wide text-slate-600">
            分支
          </span>
          <span className="text-[10px] text-slate-600">
            {placed.length ? `${placed.length} 个节点 · ${edges.length} 条派生关系` : "还没有分支"}
          </span>
          <span className="flex-1" />
          {!disabled && placed.length > 0 && (
            <button
              type="button"
              onClick={() => {
                const root = placed.find((p) => p.depth === 0);
                if (!root) return;
                setPicking(true);
                setSourceId(root.node.task_id);
                setFromSeq(String(root.node.from_seq));
                setGoal("换个思路：");
                setLabel("");
                setError("");
              }}
              className="rounded border border-ink-600 px-2 py-0.5 text-[10px] text-slate-400 hover:border-tone-blue/40 hover:text-slate-200"
              title="从根节点派生一个新分支"
            >
              + 新分支
            </button>
          )}
        </div>

        {placed.length > 0 && (
          <div className="mt-1 overflow-auto" style={{ maxHeight: 200 }}>
            <div className="relative" style={{ width, height }}>
              {/* 连线层：纯装饰，不接收点击 */}
              <svg
                className="pointer-events-none absolute inset-0"
                width={width}
                height={height}
                aria-hidden="true"
              >
                {edges.map((e) => {
                  const hot = e.to.node.task_id === activeTaskId;
                  return (
                    <path
                      key={`${e.from.node.node_id}->${e.to.node.node_id}`}
                      d={edgePath(e)}
                      fill="none"
                      stroke={hot ? "#5b9dff" : "#4a5568"}
                      strokeWidth={hot ? 1.6 : 1.2}
                      strokeOpacity={hot ? 0.9 : 0.7}
                    />
                  );
                })}
              </svg>

              {/* 节点层：HTML 按钮，交互与之前完全一致 */}
              {placed.map((p) => {
                const n = p.node;
                const t = taskOf(n.task_id);
                const isActive = n.task_id === activeTaskId;
                const statusColor = t?.status === "done"
                  ? "#4ade80"
                  : t?.status === "failed"
                    ? "#f87171"
                    : "#64748b";
                return (
                  <div
                    key={n.node_id}
                    className={`absolute flex items-center gap-1.5 rounded-md border px-2 ${
                      isActive
                        ? "border-tone-blue/60 bg-tone-blue/15 text-slate-100"
                        : "border-ink-700 bg-ink-900 text-slate-400"
                    }`}
                    style={{
                      left: p.depth * BRANCH_COL_W,
                      top: p.row * BRANCH_ROW_H + (BRANCH_ROW_H - BRANCH_NODE_H) / 2,
                      width: BRANCH_NODE_W,
                      height: BRANCH_NODE_H,
                    }}
                  >
                    <span
                      className="h-1.5 w-1.5 shrink-0 rounded-full"
                      style={{ background: statusColor }}
                      title={t?.status ?? "未知状态"}
                    />
                    <button
                      type="button"
                      onClick={() => onSelectTask(n.task_id)}
                      className="min-w-0 flex-1 truncate text-left text-[11.5px]"
                      title={`${t?.goal ?? n.task_id} · 截止 seq ${n.from_seq}`}
                    >
                      {n.label || t?.goal || n.task_id.slice(-8)}
                      <span className="ml-1 text-[10px] text-slate-600">seq {n.from_seq}</span>
                    </button>
                    {n.summary && (
                      <button
                        type="button"
                        onClick={() => setExpanded(expanded === n.node_id ? null : n.node_id)}
                        className="shrink-0 rounded border border-tone-amber/40 px-1 py-0.5 text-[9.5px] text-tone-amber hover:bg-ink-800"
                        title="这个分支带来了被放弃路径的经验摘要，点开查看"
                      >
                        经验
                      </button>
                    )}
                    {!disabled && (
                      <button
                        type="button"
                        onClick={() => {
                          setPicking(true);
                          setSourceId(n.task_id);
                          setFromSeq(String(n.from_seq));
                          setGoal(`换个思路：${t?.goal ?? ""}`);
                          setLabel("");
                          setError("");
                        }}
                        className="shrink-0 rounded border border-ink-600 px-1 py-0.5 text-[9.5px] text-slate-400 hover:border-tone-blue/40 hover:text-slate-200"
                        title="从这个任务的旧消息继续，原任务不动"
                      >
                        派生
                      </button>
                    )}
                  </div>
                );
              })}
            </div>
          </div>
        )}

        {expandedNode?.summary && (
          <div className="mt-1 rounded border border-tone-amber/25 bg-ink-900 px-2 py-1.5 text-[11px] leading-relaxed text-slate-400">
            <button
              type="button"
              onClick={() => setExpanded(null)}
              className="float-right text-[10px] text-slate-500 hover:text-slate-300"
            >
              ✕
            </button>
            <span className="mr-1 text-tone-amber">
              被放弃路径（{expandedNode.label || expandedNode.task_id.slice(-8)}）：
            </span>
            {expandedNode.summary}
          </div>
        )}

        {picking && (
          <div className="mt-2 rounded-lg border border-ink-600 bg-ink-900 p-2.5 shadow-lg">
            <div className="mb-2 text-[11px] text-slate-400">
              从选中任务的第几条消息分叉？系统会退到最近的完整轮次边界，原任务保持不变。
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <label className="text-[11px] text-slate-500">
                消息序号
                <input
                  type="number"
                  min={1}
                  value={fromSeq}
                  onChange={(e) => setFromSeq(e.target.value)}
                  className="ml-1 w-20 rounded border border-ink-600 bg-ink-950 px-2 py-1 text-[12px] text-slate-200"
                />
              </label>
              <label className="min-w-[220px] flex-1 text-[11px] text-slate-500">
                新目标
                <input
                  value={goal}
                  onChange={(e) => setGoal(e.target.value)}
                  className="ml-1 w-full rounded border border-ink-600 bg-ink-950 px-2 py-1 text-[12px] text-slate-200"
                />
              </label>
              <label className="text-[11px] text-slate-500">
                标签（可选）
                <input
                  value={label}
                  onChange={(e) => setLabel(e.target.value)}
                  className="ml-1 w-28 rounded border border-ink-600 bg-ink-950 px-2 py-1 text-[12px] text-slate-200"
                />
              </label>
              <label className="flex items-center gap-1 text-[11px] text-slate-500">
                <input
                  type="checkbox"
                  checked={withSummary}
                  onChange={(e) => setWithSummary(e.target.checked)}
                  className="accent-blue-500"
                />
                带经验摘要
              </label>
              <button
                type="button"
                disabled={busy}
                onClick={() => {
                  const src = nodes.find((n) => n.task_id === sourceId);
                  if (src) void doBranch(src);
                  else setError("找不到源任务，请重新点派生");
                }}
                className="rounded bg-tone-blue px-2.5 py-1 text-[11px] text-white disabled:opacity-40"
              >
                {busy ? "派生中…" : "确认派生"}
              </button>
              <button
                type="button"
                onClick={() => setPicking(false)}
                className="rounded border border-ink-600 px-2 py-1 text-[11px] text-slate-400"
              >
                取消
              </button>
            </div>
            {error && <p className="mt-1.5 text-[11px] text-tone-red">{error}</p>}
            {note && <p className="mt-1.5 text-[11px] text-tone-green">{note}</p>}
          </div>
        )}
      </div>
    </div>
  );
}
