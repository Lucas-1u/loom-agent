import { GitBranch, GitFork, Info, X } from "lucide-react";
import { useMemo, useState } from "react";
import type { BranchNode } from "../types/protocol";

interface BranchTreeDrawerProps {
  branches: BranchNode[];
  activeTaskId: string | null;
  onFork: (sourceTaskId: string, fromSeq: number) => void;
  onClose: () => void;
}

interface PositionedNode {
  node: BranchNode;
  x: number;
  y: number;
  parent?: PositionedNode;
}

function layoutBranches(branches: BranchNode[]): { nodes: PositionedNode[]; width: number; height: number } {
  if (branches.length === 0) return { nodes: [], width: 320, height: 84 };
  const childrenMap = new Map<string | null, BranchNode[]>();
  for (const b of branches) {
    const key = b.parent_node_id ?? null;
    const arr = childrenMap.get(key) ?? [];
    arr.push(b);
    childrenMap.set(key, arr);
  }
  const roots = childrenMap.get(null) ?? [branches[0]];
  const positioned: PositionedNode[] = [];
  const byId = new Map<string, PositionedNode>();
  let nextRow = 0;

  function dfs(node: BranchNode, depth: number, parent?: PositionedNode) {
    const kids = childrenMap.get(node.node_id) ?? [];
    const row = nextRow;
    const p: PositionedNode = { node, x: 28 + depth * 195, y: 26 + row * 46, parent };
    positioned.push(p);
    byId.set(node.node_id, p);
    if (kids.length === 0) {
      nextRow += 1;
    } else {
      kids.forEach((child, idx) => {
        if (idx > 0) nextRow += 1;
        dfs(child, depth + 1, p);
      });
    }
  }

  roots.forEach((r, idx) => {
    if (idx > 0) nextRow += 1;
    dfs(r, 0);
  });

  const maxX = Math.max(...positioned.map((p) => p.x)) + 205;
  const maxY = Math.max(...positioned.map((p) => p.y)) + 44;
  return { nodes: positioned, width: Math.max(460, maxX), height: Math.max(96, maxY) };
}

export function BranchTreeDrawer({ branches, activeTaskId, onFork, onClose }: BranchTreeDrawerProps) {
  const [selectedSummary, setSelectedSummary] = useState<BranchNode | null>(null);
  const { nodes, width, height } = useMemo(() => layoutBranches(branches), [branches]);

  return (
    <div
      className="border-b px-5 py-3 animate-fade-up"
      style={{ background: "var(--bg-rail)", borderColor: "var(--border-hairline)" }}
    >
      <div className="flex items-center justify-between mb-2">
        <div className="flex items-center gap-2 text-xs font-medium" style={{ color: "var(--ink-primary)" }}>
          <GitBranch size={13} style={{ color: "var(--accent)" }} />
          <span>会话分支树</span>
          <span className="font-mono-tabular text-[11px]" style={{ color: "var(--ink-muted)" }}>
            ({branches.length} 节点)
          </span>
        </div>
        <button type="button" aria-label="关闭分支抽屉" onClick={onClose} className="p-1 cursor-pointer" style={{ color: "var(--ink-muted)" }}>
          <X size={14} />
        </button>
      </div>

      {branches.length === 0 ? (
        <div className="py-4 text-xs" style={{ color: "var(--ink-muted)" }}>
          当前会话暂无分叉节点。可在任意执行胶囊中点击「从此处分叉」发起对照实验。
        </div>
      ) : (
        <div className="overflow-x-auto pb-1">
          <svg width={width} height={height} className="block">
            {nodes.map((item) => {
              if (!item.parent) return null;
              const x1 = item.parent.x + 8;
              const y1 = item.parent.y;
              const x2 = item.x - 8;
              const y2 = item.y;
              const mid = (x1 + x2) / 2;
              const isActive = item.node.task_id === activeTaskId;
              return (
                <path
                  key={`e-${item.node.node_id}`}
                  d={`M ${x1} ${y1} C ${mid} ${y1}, ${mid} ${y2}, ${x2} ${y2}`}
                  fill="none"
                  stroke={isActive ? "var(--accent)" : "var(--border-strong)"}
                  strokeWidth={isActive ? 2 : 1.4}
                />
              );
            })}

            {nodes.map((item) => {
              const isActive = item.node.task_id === activeTaskId;
              const hasSummary = Boolean(item.node.summary);
              return (
                <g
                  key={item.node.node_id}
                  className="cursor-pointer"
                  onClick={() => (hasSummary ? setSelectedSummary(item.node) : onFork(item.node.task_id, item.node.from_seq ?? 1))}
                >
                  <circle
                    cx={item.x}
                    cy={item.y}
                    r={isActive ? 6.5 : 5}
                    fill={isActive ? "var(--accent)" : hasSummary ? "var(--bg-surface)" : "var(--emerald)"}
                    stroke={isActive ? "var(--accent)" : hasSummary ? "var(--coral)" : "var(--emerald)"}
                    strokeWidth="2"
                  />
                  <text
                    x={item.x + 13}
                    y={item.y + 4}
                    fontSize="11.5"
                    fill={isActive ? "var(--ink-primary)" : "var(--ink-secondary)"}
                    fontWeight={isActive ? 600 : 400}
                  >
                    {(item.node.label || item.node.task_id).slice(0, 22)}
                  </text>
                </g>
              );
            })}
          </svg>
        </div>
      )}

      {selectedSummary && (
        <div
          className="mt-2 rounded-xl border p-3 flex items-start justify-between gap-3 text-xs"
          style={{ background: "var(--bg-surface)", borderColor: "var(--border-accent)" }}
        >
          <div className="space-y-1">
            <div className="inline-flex items-center gap-1.5 font-medium" style={{ color: "var(--accent)" }}>
              <Info size={12} />
              分支经验沉淀 · {selectedSummary.label}
            </div>
            <p className="m-0 leading-relaxed" style={{ color: "var(--ink-secondary)" }}>
              {selectedSummary.summary}
            </p>
          </div>
          <div className="flex items-center gap-1.5 shrink-0">
            <button
              type="button"
              onClick={() => onFork(selectedSummary.task_id, selectedSummary.from_seq ?? 1)}
              className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-[11px] cursor-pointer"
              style={{ background: "var(--accent-soft)", color: "var(--accent)" }}
            >
              <GitFork size={11} />
              再分叉
            </button>
            <button type="button" onClick={() => setSelectedSummary(null)} className="p-1 cursor-pointer" style={{ color: "var(--ink-muted)" }}>
              <X size={12} />
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
