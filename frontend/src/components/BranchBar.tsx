import { useEffect, useState } from "react";
import { branchTask, listBranches, type BranchNode } from "../services/api";
import type { Task } from "../features/session/types";

/**
 * 会话分支条（#57 P2）。
 *
 * ★ 只做"看树 + 派生"，不做"原地跳转"：
 *   Loom 的任务绑着预算/计划/checkpoint/文件基线，挪指针会让模型
 *   以为回到过去但现实已经变了。派生是纯新增，可控。
 * ★ 分支节点 = 一个 task。所以点节点就是切 activeTaskId，
 *   时间线自然显示那个任务的事件，不需要单独的视图。
 */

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

  // 派生成功后刷新（新节点由后端登记）
  useEffect(() => {
    if (activeTaskId && nodes.some((n) => n.task_id === activeTaskId)) return;
    if (nodes.length) refresh();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tasks.length]);

  const taskOf = (id: string) => tasks.find((t) => t.task_id === id);
  const roots = nodes.filter((n) => !n.parent_node_id);
  const childrenOf = (nodeId: string) => nodes.filter((n) => n.parent_node_id === nodeId);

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
      // ★ P2 遗留：接口会回显"实际截在哪"——用户填的序号可能被安全边界退回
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

  const renderNode = (n: BranchNode, depth: number): React.ReactNode => {
    const t = taskOf(n.task_id);
    const isActive = n.task_id === activeTaskId;
    const kids = childrenOf(n.node_id);
    return (
      <div key={n.node_id}>
        <div
          className={`flex items-center gap-2 rounded-md px-2 py-1 ${
            isActive ? "bg-tone-blue/15 text-slate-100" : "text-slate-400 hover:bg-ink-850"
          }`}
          style={{ paddingLeft: 8 + depth * 14 }}
        >
          <button
            type="button"
            onClick={() => onSelectTask(n.task_id)}
            className="min-w-0 flex-1 truncate text-left text-[11.5px]"
            title={`${t?.goal ?? n.task_id} · 截止 seq ${n.from_seq}`}
          >
            <span className="mr-1.5 text-slate-600">{depth === 0 ? "●" : "└"}</span>
            {n.label || t?.goal || n.task_id.slice(-8)}
            <span className="ml-1.5 text-[10px] text-slate-600">
              seq {n.from_seq}
            </span>
          </button>
          {n.summary && (
            <button
              type="button"
              onClick={() => setExpanded(expanded === n.node_id ? null : n.node_id)}
              className="shrink-0 rounded border border-tone-amber/40 px-1.5 py-0.5 text-[10px] text-tone-amber hover:bg-ink-800"
              title="这个分支带来了被放弃路径的经验摘要，点开查看"
            >
              经验
            </button>
          )}
          <span
            className={`shrink-0 text-[10px] ${
              t?.status === "done"
                ? "text-tone-green"
                : t?.status === "failed"
                  ? "text-tone-red"
                  : "text-slate-500"
            }`}
          >
            {t?.status ?? "—"}
          </span>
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
              className="shrink-0 rounded border border-ink-600 px-1.5 py-0.5 text-[10px] text-slate-400 hover:border-tone-blue/40 hover:text-slate-200"
              title="从这个任务的旧消息继续，原任务不动"
            >
              派生
            </button>
          )}
        </div>
        {expanded === n.node_id && n.summary && (
          <div
            className="mx-2 mb-1 rounded border border-tone-amber/25 bg-ink-900 px-2 py-1.5 text-[11px] leading-relaxed text-slate-400"
            style={{ marginLeft: 20 + depth * 14 }}
          >
            <span className="mr-1 text-tone-amber">被放弃路径：</span>
            {n.summary}
          </div>
        )}
        {kids.map((k) => renderNode(k, depth + 1))}
      </div>
    );
  };

  if (!sessionId) return null;

  return (
    <div className="shrink-0 border-b border-ink-800 bg-ink-900/60 px-3 py-1.5">
      <div className="mx-auto flex max-w-[1040px] flex-wrap items-center gap-2">
        <span className="shrink-0 text-[10.5px] uppercase tracking-wide text-slate-600">
          分支
        </span>
        <div className="flex min-w-0 flex-1 flex-wrap items-center gap-1">
          {roots.length ? (
            roots.map((n) => renderNode(n, 0))
          ) : (
            <span className="text-[11px] text-slate-600">还没有分支</span>
          )}
        </div>
      </div>

      {picking && (
        <div className="mx-auto mt-2 max-w-[1040px] rounded-lg border border-ink-600 bg-ink-900 p-2.5 shadow-lg">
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
  );
}
