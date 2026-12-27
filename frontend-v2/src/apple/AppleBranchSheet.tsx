import { Button, Sheet } from "glisse";
import { GitFork, Info, X } from "lucide-react";
import { useMemo, useState } from "react";
import type { BranchNode } from "../types/protocol";

interface AppleBranchSheetProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  branches: BranchNode[];
  activeTaskId: string | null;
  onFork: (sourceTaskId: string, fromSeq: number) => void;
}

interface PositionedNode {
  node: BranchNode;
  x: number;
  y: number;
  parent?: PositionedNode;
}

function layoutBranches(branches: BranchNode[]): { nodes: PositionedNode[]; width: number; height: number } {
  if (branches.length === 0) return { nodes: [], width: 420, height: 96 };
  const childrenMap = new Map<string | null, BranchNode[]>();
  for (const b of branches) {
    const key = b.parent_node_id ?? null;
    const arr = childrenMap.get(key) ?? [];
    arr.push(b);
    childrenMap.set(key, arr);
  }
  const roots = childrenMap.get(null) ?? [branches[0]];
  const positioned: PositionedNode[] = [];
  let nextRow = 0;

  function dfs(node: BranchNode, depth: number, parent?: PositionedNode) {
    const kids = childrenMap.get(node.node_id) ?? [];
    const row = nextRow;
    const p: PositionedNode = { node, x: 34 + depth * 225, y: 38 + row * 62, parent };
    positioned.push(p);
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

  const maxX = Math.max(...positioned.map((p) => p.x)) + 220;
  const maxY = Math.max(...positioned.map((p) => p.y)) + 34;
  return { nodes: positioned, width: Math.max(520, maxX), height: Math.max(120, maxY) };
}

export function AppleBranchSheet({ open, onOpenChange, branches, activeTaskId, onFork }: AppleBranchSheetProps) {
  const [selectedSummary, setSelectedSummary] = useState<BranchNode | null>(null);
  const { nodes, width, height } = useMemo(() => layoutBranches(branches), [branches]);

  const activeNode = branches.find((b) => b.task_id === activeTaskId) ?? branches[branches.length - 1] ?? null;

  return (
    <Sheet
      open={open}
      onOpenChange={onOpenChange}
      title={`会话分支图谱 (${branches.length})`}
      closeButton
      handle
      snapPoints={[0.42, 0.78]}
      fadeFromIndex={1}
      action={
        activeNode ? (
          <Button
            variant="filled"
            size="sm"
            icon={<GitFork />}
            onClick={() => {
              onOpenChange(false);
              onFork(activeNode.task_id, activeNode.from_seq ?? 1);
            }}
          >
            从当前分叉
          </Button>
        ) : undefined
      }
    >
      <div className="px-5 pb-6 pt-2 space-y-3.5">
        <p className="text-[12.5px] m-0" style={{ color: "var(--ink-muted)" }}>
          向上拖拽顶部抓手可展开大图视图；点击节点可查阅废弃分支教训或发起新的对照实验。
        </p>

        {selectedSummary && (
          <div className="tahoe-card p-3.5 flex items-start justify-between gap-3" style={{ borderColor: "var(--accent-focus)" }}>
            <div className="space-y-1">
              <div className="inline-flex items-center gap-1.5 text-[12.5px] font-semibold" style={{ color: "var(--accent)" }}>
                <Info size={13} />
                分支经验沉淀 · {selectedSummary.label}
              </div>
              <p className="text-[12.5px] m-0 leading-relaxed" style={{ color: "var(--ink-secondary)" }}>
                {selectedSummary.summary}
              </p>
            </div>
            <div className="flex items-center gap-2 shrink-0">
              <Button
                variant="filled"
                size="sm"
                icon={<GitFork />}
                onClick={() => {
                  onOpenChange(false);
                  onFork(selectedSummary.task_id, selectedSummary.from_seq ?? 1);
                }}
              >
                再分叉
              </Button>
              <Button
                size="sm"
                icon={<X />}
                aria-label="关闭经验摘要"
                onClick={() => setSelectedSummary(null)}
              />
            </div>
          </div>
        )}

        {branches.length === 0 ? (
          <div className="tahoe-card p-6 text-center text-[13px]" style={{ color: "var(--ink-muted)" }}>
            当前会话暂无分叉节点。展开对话中的任意执行胶囊即可点击「从此处分叉」。
          </div>
        ) : (
          <div className="tahoe-card p-4 overflow-x-auto" style={{ borderColor: "var(--border-hairline)" }}>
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
                    strokeWidth={isActive ? 2.2 : 1.5}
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
                    onClick={() =>
                      hasSummary
                        ? setSelectedSummary(item.node)
                        : (onOpenChange(false), onFork(item.node.task_id, item.node.from_seq ?? 1))
                    }
                  >
                    <circle
                      cx={item.x}
                      cy={item.y}
                      r={isActive ? 6.5 : 5.5}
                      fill={isActive ? "var(--accent)" : "var(--bg-surface-solid)"}
                      stroke={isActive ? "var(--accent)" : hasSummary ? "var(--ink-muted)" : "var(--ink-primary)"}
                      strokeWidth="2"
                    />
                    <text
                      x={item.x}
                      y={item.y - 13}
                      fontSize="12"
                      fill={isActive ? "var(--accent)" : "var(--ink-primary)"}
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
      </div>
    </Sheet>
  );
}
