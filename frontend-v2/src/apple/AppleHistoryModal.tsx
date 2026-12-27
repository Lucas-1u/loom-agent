import { Button, Input, Modal, SegmentedControl, Spinner } from "glisse";
import { Download, Folder, Search } from "lucide-react";
import { useCallback, useEffect, useState, type CSSProperties } from "react";
import { useAtelier } from "../store/useAtelierStore";
import type { HistoryItem } from "../types/protocol";
import { formatCompactNumber, formatRelativeTime, workspaceBasename } from "../utils/format";

interface AppleHistoryModalProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}

const STATUS_ITEMS = [
  { value: "", label: "全部" },
  { value: "done", label: "完成" },
  { value: "failed", label: "失败" },
  { value: "aborted", label: "中止" },
];

export function AppleHistoryModal({ open, onOpenChange }: AppleHistoryModalProps) {
  const { searchHistory, jumpToHistoryTask, exportTaskBundle } = useAtelier();
  const [query, setQuery] = useState("");
  const [status, setStatus] = useState("");
  const [loading, setLoading] = useState(false);
  const [total, setTotal] = useState(0);
  const [items, setItems] = useState<HistoryItem[]>([]);
  const [error, setError] = useState("");

  const runSearch = useCallback(async (q: string, st: string) => {
    setLoading(true);
    setError("");
    try {
      const res = await searchHistory({ q, status: st });
      setItems(res.items ?? []);
      setTotal(res.total ?? 0);
    } catch (err) {
      setItems([]);
      setTotal(0);
      setError(err instanceof Error ? err.message : "历史查询暂不可用");
    } finally {
      setLoading(false);
    }
  }, [searchHistory]);

  useEffect(() => {
    if (!open) return;
    const timer = window.setTimeout(() => {
      void runSearch(query, status);
    }, 140);
    return () => window.clearTimeout(timer);
  }, [open, query, status, runSearch]);

  const handleJump = async (item: HistoryItem) => {
    await jumpToHistoryTask(item.session_id, item.task_id);
    onOpenChange(false);
  };

  return (
    <Modal
      open={open}
      onOpenChange={onOpenChange}
      size="sm"
      style={{ "--lg-modal-width": "600px" } as CSSProperties}
    >
      <Modal.Header>
        <Modal.Title>跨会话历史检索</Modal.Title>
        <Modal.Close />
      </Modal.Header>
      <Modal.Body>
        <div className="space-y-3.5 w-full">
          <Input
            aria-label="搜索历史任务"
            icon={<Search />}
            value={query}
            onValueChange={setQuery}
            placeholder="输入关键词检索任务目标、答复或工作区…"
            clearable
            style={{ width: "100%" }}
          />

          <div className="flex items-center justify-between gap-3">
            <SegmentedControl
              aria-label="按状态筛选"
              items={STATUS_ITEMS}
              value={status}
              onValueChange={setStatus}
            />
            <span className="font-mono-tabular text-[11px] shrink-0" style={{ color: "var(--ink-muted)" }}>
              {loading ? "检索中…" : `共 ${total} 条`}
            </span>
          </div>

          {error ? (
            <div className="tahoe-subcard p-4 text-center text-[12.5px]" style={{ color: "var(--coral)" }}>
              {error}
            </div>
          ) : loading && items.length === 0 ? (
            <div className="py-8 flex justify-center">
              <Spinner aria-label="正在检索历史任务" />
            </div>
          ) : items.length === 0 ? (
            <div className="tahoe-subcard p-6 text-center text-[12.5px]" style={{ color: "var(--ink-muted)" }}>
              未找到匹配的历史任务
            </div>
          ) : (
            <div className="space-y-2 max-h-[340px] overflow-y-auto pr-1">
              {items.map((item) => (
                <div
                  key={item.task_id}
                  onClick={() => void handleJump(item)}
                  className="tahoe-subcard p-3 space-y-1.5 cursor-pointer transition-colors hover:border-[var(--accent)]"
                >
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0 flex-1">
                      <div className="text-[13.5px] font-semibold leading-snug line-clamp-1" style={{ color: "var(--ink-primary)" }}>
                        {item.goal}
                      </div>
                      {item.answer_preview && (
                        <p className="text-[12px] m-0 mt-0.5 line-clamp-1" style={{ color: "var(--ink-muted)" }}>
                          {item.answer_preview}
                        </p>
                      )}
                    </div>
                    <div className="flex items-center gap-1.5 shrink-0" onClick={(e) => e.stopPropagation()}>
                      <span
                        className="rounded-full px-2 py-0.5 font-mono-tabular text-[10.5px]"
                        style={{
                          background: item.has_error ? "var(--coral-soft)" : "var(--accent-soft)",
                          color: item.has_error ? "var(--coral)" : "var(--accent)",
                        }}
                      >
                        {item.status}
                      </span>
                      <Button
                        size="sm"
                        icon={<Download />}
                        aria-label={`导出任务 ${item.task_id}`}
                        onClick={() => void exportTaskBundle(item.task_id)}
                      />
                    </div>
                  </div>

                  <div className="flex flex-wrap items-center gap-x-3 gap-y-0.5 font-mono-tabular text-[10.5px]" style={{ color: "var(--ink-muted)" }}>
                    <span className="inline-flex items-center gap-1">
                      <Folder size={10} />
                      {workspaceBasename(item.workspace)}
                    </span>
                    <span>{item.turn} turns · {item.tool_calls} tools</span>
                    {item.prompt_tokens > 0 && (
                      <span>{formatCompactNumber(item.prompt_tokens + item.completion_tokens)} tok</span>
                    )}
                    <span>{formatRelativeTime(item.last_event_ts || item.created_at)}</span>
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      </Modal.Body>
      <Modal.Footer>
        <span className="text-[11.5px] font-mono-tabular" style={{ color: "var(--ink-muted)" }}>
          快捷键 Ctrl/⌘ + K · 点击任意条目定位回放
        </span>
        <div className="flex-1" />
        <Modal.Close>关闭</Modal.Close>
      </Modal.Footer>
    </Modal>
  );
}
