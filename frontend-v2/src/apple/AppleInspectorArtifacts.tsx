import { Button, SegmentedControl, Spinner } from "glisse";
import { Box, Columns2, FileCode2, FileSpreadsheet, FileText, Image as ImageIcon, Maximize2, RefreshCw, ShieldCheck } from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import { ArtifactPreviewStage } from "../components/artifacts/ArtifactPreviewStage";
import { BeforeAfterCompare, type CompareOption } from "../components/artifacts/BeforeAfterCompare";
import { DEMO_ARTIFACTS, DEMO_ARTIFACT_CONTENT } from "../data/demoArtifacts";
import { api } from "../services/api";
import { useActiveSessionBundle, useAtelier } from "../store/useAtelierStore";
import type { ArtifactItem, ArtifactKind } from "../types/protocol";

interface AppleInspectorArtifactsProps {
  onOpenLightbox: (initialPath?: string, compareMode?: boolean) => void;
  onOpenGovernance?: () => void;
}

const FILTER_ITEMS = [
  { value: "all", label: "全部" },
  { value: "mesh3d", label: "3D" },
  { value: "visual", label: "图纸" },
  { value: "spec_table", label: "核验" },
];

function formatBytes(n: number): string {
  if (n >= 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(1)} MB`;
  if (n >= 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${n} B`;
}

export function artifactIcon(kind: ArtifactKind) {
  if (kind === "mesh3d" || kind === "cad_binary") return Box;
  if (kind === "image" || kind === "svg") return ImageIcon;
  if (kind === "spec_table") return FileSpreadsheet;
  if (kind === "pdf") return FileText;
  return FileCode2;
}

export function AppleInspectorArtifacts({ onOpenLightbox, onOpenGovernance }: AppleInspectorArtifactsProps) {
  const { state } = useAtelier();
  const { session } = useActiveSessionBundle();
  const [artifacts, setArtifacts] = useState<ArtifactItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [filter, setFilter] = useState("all");
  const [compareMode, setCompareMode] = useState(false);
  const [selectedPath, setSelectedPath] = useState<string>("");

  const load = useCallback(async () => {
    if (!session) {
      setArtifacts([]);
      return;
    }
    if (state.demoMode) {
      setArtifacts(DEMO_ARTIFACTS);
      setSelectedPath((prev) => (DEMO_ARTIFACTS.some((a) => a.path === prev) ? prev : DEMO_ARTIFACTS[0]?.path ?? ""));
      return;
    }
    setLoading(true);
    try {
      const res = await api.listArtifacts(session.session_id);
      const list = res.artifacts ?? [];
      setArtifacts(list);
      setSelectedPath((prev) => (list.some((a) => a.path === prev) ? prev : list[0]?.path ?? ""));
    } catch {
      setArtifacts([]);
    } finally {
      setLoading(false);
    }
  }, [session, state.demoMode]);

  useEffect(() => {
    void load();
  }, [load]);

  const filtered = useMemo(() => {
    if (filter === "all") return artifacts;
    if (filter === "mesh3d") return artifacts.filter((a) => a.kind === "mesh3d" || a.kind === "cad_binary");
    if (filter === "visual") return artifacts.filter((a) => a.kind === "image" || a.kind === "svg" || a.kind === "pdf");
    return artifacts.filter((a) => a.kind === filter);
  }, [artifacts, filter]);

  const active = filtered.find((a) => a.path === selectedPath) ?? filtered[0] ?? null;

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
    <div className="p-4 space-y-4">
      <div className="flex items-center justify-between gap-2">
        <span className="text-[12.5px] font-semibold" style={{ color: "var(--ink-primary)" }}>
          领域工件验收（{artifacts.length}）
        </span>
        <div className="flex items-center gap-1.5">
          {compareOptions.length >= 2 && (
            <Button
              size="sm"
              variant={compareMode ? "filled" : "glass"}
              icon={<Columns2 />}
              aria-label="切换 Before/After 对比"
              onClick={() => setCompareMode((v) => !v)}
            />
          )}
          {onOpenGovernance && (
            <Button
              size="sm"
              icon={<ShieldCheck />}
              aria-label="打开能力门禁与领域验证器"
              onClick={onOpenGovernance}
            />
          )}
          <Button
            size="sm"
            icon={<Maximize2 />}
            aria-label="大屏工件验收"
            onClick={() => onOpenLightbox(active?.path, compareMode)}
          />
          <Button
            size="sm"
            icon={<RefreshCw />}
            loading={loading}
            aria-label="刷新工件列表"
            onClick={() => void load()}
          />
        </div>
      </div>

      <SegmentedControl
        aria-label="按工件类型筛选"
        size="sm"
        items={FILTER_ITEMS}
        value={filter}
        onValueChange={(v) => {
          setFilter(v);
          setCompareMode(false);
        }}
        style={{ width: "100%" }}
      />

      {loading && artifacts.length === 0 ? (
        <div className="py-10 flex justify-center">
          <Spinner aria-label="扫描工作区工件" />
        </div>
      ) : compareMode ? (
        <BeforeAfterCompare
          options={compareOptions}
          initialBeforeId={compareOptions.find((o) => o.label.includes("before"))?.id ?? compareOptions[0]?.id}
          initialAfterId={compareOptions.find((o) => o.label.includes("after"))?.id ?? compareOptions[1]?.id}
          height={210}
        />
      ) : !session || filtered.length === 0 ? (
        <div className="tahoe-card p-6 text-center text-[12.5px]" style={{ color: "var(--ink-muted)" }}>
          当前工作区暂无可验收的领域工件（支持 STL / OBJ / PNG / SVG / PDF / 公差 JSON / CSV / CAD 原件）
        </div>
      ) : (
        <>
          {active && (
            <div className="space-y-2">
              <div className="flex items-center justify-between text-[11.5px]">
                <span className="font-mono-tabular font-semibold truncate" style={{ color: "var(--ink-primary)" }}>
                  {active.name}
                </span>
                <button
                  type="button"
                  onClick={() => onOpenLightbox(active.path, false)}
                  className="shrink-0 cursor-pointer hover:underline"
                  style={{ color: "var(--accent)" }}
                >
                  大屏检视 &rsaquo;
                </button>
              </div>
              <ArtifactPreviewStage sessionId={session.session_id} artifact={active} demoMode={state.demoMode} compact />
            </div>
          )}

          <div className="space-y-1.5">
            {filtered.map((item) => {
              const Icon = artifactIcon(item.kind);
              const selected = active?.path === item.path;
              return (
                <button
                  key={item.path}
                  type="button"
                  onClick={() => setSelectedPath(item.path)}
                  className="w-full text-left tahoe-subcard px-3 py-2 flex items-center justify-between gap-2 cursor-pointer transition-colors hover:border-[var(--accent)]"
                  style={{
                    borderColor: selected ? "var(--accent-focus)" : "var(--border-hairline)",
                    background: selected ? "var(--accent-soft)" : "var(--bg-surface)",
                  }}
                >
                  <div className="flex items-center gap-2 min-w-0">
                    <Icon size={13} className="shrink-0" style={{ color: selected ? "var(--accent)" : "var(--ink-muted)" }} />
                    <div className="min-w-0">
                      <div className="text-[12px] font-mono-tabular font-semibold truncate" style={{ color: "var(--ink-primary)" }}>
                        {item.name}
                      </div>
                      <div className="text-[10.5px] font-mono-tabular truncate" style={{ color: "var(--ink-muted)" }}>
                        {item.source === "session" ? "本会话产出" : "工作区"} · {formatBytes(item.bytes)}
                      </div>
                    </div>
                  </div>
                  <span className="font-mono-tabular text-[10px] uppercase shrink-0" style={{ color: "var(--accent)" }}>
                    {item.kind === "mesh3d" ? "3D" : item.kind === "spec_table" ? "SPEC" : item.ext.replace(".", "")}
                  </span>
                </button>
              );
            })}
          </div>
        </>
      )}
    </div>
  );
}
