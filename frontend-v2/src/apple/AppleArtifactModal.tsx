import { Button, Modal, SegmentedControl, Spinner } from "glisse";
import { RefreshCw } from "lucide-react";
import { useCallback, useEffect, useMemo, useState, type CSSProperties } from "react";
import { ArtifactPreviewStage } from "../components/artifacts/ArtifactPreviewStage";
import { BeforeAfterCompare, type CompareOption } from "../components/artifacts/BeforeAfterCompare";
import { DEMO_ARTIFACTS, DEMO_ARTIFACT_CONTENT } from "../data/demoArtifacts";
import { api } from "../services/api";
import { useActiveSessionBundle, useAtelier } from "../store/useAtelierStore";
import type { ArtifactItem } from "../types/protocol";
import { artifactIcon } from "./AppleInspectorArtifacts";

interface AppleArtifactModalProps {
  open: boolean;
  initialPath?: string;
  initialCompare?: boolean;
  onOpenChange: (open: boolean) => void;
}

export function AppleArtifactModal({
  open,
  initialPath,
  initialCompare = false,
  onOpenChange,
}: AppleArtifactModalProps) {
  const { state } = useAtelier();
  const { session } = useActiveSessionBundle();
  const [artifacts, setArtifacts] = useState<ArtifactItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [selectedPath, setSelectedPath] = useState("");
  const [viewMode, setViewMode] = useState<"single" | "compare">("single");

  const load = useCallback(async () => {
    if (!session) return;
    if (state.demoMode) {
      setArtifacts(DEMO_ARTIFACTS);
      setSelectedPath(initialPath || DEMO_ARTIFACTS[0]?.path || "");
      return;
    }
    setLoading(true);
    try {
      const res = await api.listArtifacts(session.session_id);
      const list = res.artifacts ?? [];
      setArtifacts(list);
      setSelectedPath(initialPath && list.some((a) => a.path === initialPath) ? initialPath : list[0]?.path ?? "");
    } finally {
      setLoading(false);
    }
  }, [session, state.demoMode, initialPath]);

  useEffect(() => {
    if (!open) return;
    setViewMode(initialCompare ? "compare" : "single");
    void load();
  }, [open, initialCompare, load]);

  const active = artifacts.find((a) => a.path === selectedPath) ?? artifacts[0] ?? null;

  const compareOptions = useMemo<CompareOption[]>(() => {
    if (!session) return [];
    return artifacts
      .filter((a) => a.kind === "image" || a.kind === "svg")
      .map((a) => ({
        id: a.path,
        label: a.name,
        src: state.demoMode ? (DEMO_ARTIFACT_CONTENT[a.path] ?? "") : api.artifactRawUrl(session.session_id, a.path),
      }))
      .filter((o) => Boolean(o.src));
  }, [artifacts, session, state.demoMode]);

  return (
    <Modal
      open={open}
      onOpenChange={onOpenChange}
      size="sm"
      style={{ "--lg-modal-width": "980px" } as CSSProperties}
    >
      <Modal.Header>
        <Modal.Title>领域工件可视化验收</Modal.Title>
        <Modal.Close />
      </Modal.Header>
      <Modal.Body>
        <div className="grid grid-cols-1 md:grid-cols-12 gap-5 w-full" style={{ minHeight: 460 }}>
          {/* Left Artifact List */}
          <div className="md:col-span-3 space-y-2.5 md:border-r md:pr-4" style={{ borderColor: "var(--border-hairline)" }}>
            <div className="flex items-center justify-between">
              <span className="text-[12px] font-semibold" style={{ color: "var(--ink-secondary)" }}>
                工作区工件（{artifacts.length}）
              </span>
              <Button size="sm" icon={<RefreshCw />} loading={loading} aria-label="刷新工件" onClick={() => void load()} />
            </div>

            {loading && artifacts.length === 0 ? (
              <div className="py-10 flex justify-center">
                <Spinner aria-label="加载工件列表" />
              </div>
            ) : (
              <div className="space-y-1.5 max-h-[430px] overflow-y-auto pr-1">
                {artifacts.map((item) => {
                  const Icon = artifactIcon(item.kind);
                  const selected = viewMode === "single" && active?.path === item.path;
                  return (
                    <button
                      key={item.path}
                      type="button"
                      onClick={() => {
                        setSelectedPath(item.path);
                        setViewMode("single");
                      }}
                      className="w-full text-left tahoe-subcard px-3 py-2 flex items-center gap-2 cursor-pointer transition-colors hover:border-[var(--accent)]"
                      style={{
                        borderColor: selected ? "var(--accent-focus)" : "var(--border-hairline)",
                        background: selected ? "var(--accent-soft)" : "var(--bg-surface)",
                      }}
                    >
                      <Icon size={13} className="shrink-0" style={{ color: selected ? "var(--accent)" : "var(--ink-muted)" }} />
                      <div className="min-w-0 flex-1">
                        <div className="text-[12.5px] font-mono-tabular font-semibold truncate" style={{ color: "var(--ink-primary)" }}>
                          {item.name}
                        </div>
                        <div className="text-[10.5px] font-mono-tabular truncate" style={{ color: "var(--ink-muted)" }}>
                          {item.path}
                        </div>
                      </div>
                    </button>
                  );
                })}
              </div>
            )}
          </div>

          {/* Right Inspection Stage */}
          <div className="md:col-span-9 space-y-3 min-w-0">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <SegmentedControl
                aria-label="验收模式"
                size="sm"
                items={[
                  { value: "single", label: "单工件检视" },
                  { value: "compare", label: `前后对比 (${compareOptions.length})` },
                ]}
                value={viewMode}
                onValueChange={(v) => setViewMode(v as "single" | "compare")}
              />
              {active && viewMode === "single" && (
                <span className="font-mono-tabular text-[11.5px]" style={{ color: "var(--ink-muted)" }}>
                  {active.path}
                </span>
              )}
            </div>

            {!session ? (
              <div className="tahoe-card p-8 text-center text-[13px]" style={{ color: "var(--ink-muted)" }}>
                请先选择或创建会话
              </div>
            ) : viewMode === "compare" ? (
              <BeforeAfterCompare
                options={compareOptions}
                initialBeforeId={compareOptions.find((o) => o.label.includes("before"))?.id ?? compareOptions[0]?.id}
                initialAfterId={compareOptions.find((o) => o.label.includes("after"))?.id ?? compareOptions[1]?.id}
                height={370}
              />
            ) : active ? (
              <ArtifactPreviewStage sessionId={session.session_id} artifact={active} demoMode={state.demoMode} />
            ) : (
              <div className="tahoe-card p-8 text-center text-[13px]" style={{ color: "var(--ink-muted)" }}>
                暂无可预览工件
              </div>
            )}
          </div>
        </div>
      </Modal.Body>
      <Modal.Footer>
        <span className="text-[11.5px] font-mono-tabular" style={{ color: "var(--ink-muted)" }}>
          支持 3D STL/OBJ · Before/After 对比 · 公差 JSON/CSV · PDF 工程图 · Markdown
        </span>
        <div className="flex-1" />
        <Modal.Close>完成</Modal.Close>
      </Modal.Footer>
    </Modal>
  );
}
