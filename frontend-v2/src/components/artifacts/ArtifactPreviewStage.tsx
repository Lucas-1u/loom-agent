import { Button, Spinner } from "glisse";
import { Box, Download, ExternalLink } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { DEMO_ARTIFACT_CONTENT } from "../../data/demoArtifacts";
import { api, getAuthHeaders } from "../../services/api";
import type { ArtifactItem } from "../../types/protocol";
import { buildDemoFlangeMesh, parseObjText, parseStlBuffer, type ParsedMesh } from "../../utils/stlParser";
import { MarkdownContent } from "../MarkdownContent";
import { SpecToleranceTable } from "./SpecToleranceTable";
import { StlMeshViewer } from "./StlMeshViewer";

interface ArtifactPreviewStageProps {
  sessionId: string;
  artifact: ArtifactItem;
  demoMode: boolean;
  compact?: boolean;
}

export function ArtifactPreviewStage({ sessionId, artifact, demoMode, compact = false }: ArtifactPreviewStageProps) {
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [textData, setTextData] = useState<string | null>(null);
  const [meshData, setMeshData] = useState<ParsedMesh | null>(null);
  const [blobUrl, setBlobUrl] = useState<string | null>(null);

  const rawUrl = useMemo(() => api.artifactRawUrl(sessionId, artifact.path), [sessionId, artifact.path]);

  useEffect(() => {
    let cancelled = false;
    let createdUrl: string | null = null;
    setError("");
    setTextData(null);
    setMeshData(null);
    setBlobUrl(null);

    if (demoMode) {
      if (artifact.kind === "mesh3d") {
        setMeshData(buildDemoFlangeMesh());
      } else if (artifact.kind === "image" || artifact.kind === "svg") {
        setBlobUrl(DEMO_ARTIFACT_CONTENT[artifact.path] ?? null);
      } else if (artifact.kind === "spec_table" || artifact.kind === "document") {
        setTextData(DEMO_ARTIFACT_CONTENT[artifact.path] ?? "");
      }
      return;
    }

    if (!artifact.previewable) return;

    setLoading(true);
    void (async () => {
      try {
        const res = await fetch(rawUrl, { headers: getAuthHeaders() });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        if (artifact.kind === "mesh3d") {
          if (artifact.ext === ".obj") {
            const txt = await res.text();
            if (!cancelled) setMeshData(parseObjText(txt));
          } else {
            const buf = await res.arrayBuffer();
            if (!cancelled) setMeshData(parseStlBuffer(buf));
          }
        } else if (artifact.kind === "spec_table" || artifact.kind === "document") {
          const txt = await res.text();
          if (!cancelled) setTextData(txt);
        } else {
          const blob = await res.blob();
          createdUrl = URL.createObjectURL(blob);
          if (!cancelled) setBlobUrl(createdUrl);
        }
      } catch (err) {
        if (!cancelled) setError(err instanceof Error ? err.message : "加载工件失败");
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();

    return () => {
      cancelled = true;
      if (createdUrl) URL.revokeObjectURL(createdUrl);
    };
  }, [artifact, demoMode, rawUrl]);

  if (loading) {
    return (
      <div className="py-10 flex flex-col items-center justify-center gap-2 text-[12px]" style={{ color: "var(--ink-muted)" }}>
        <Spinner aria-label="加载领域工件" />
        <span>正在加载 {artifact.name}…</span>
      </div>
    );
  }

  if (error) {
    return (
      <div className="tahoe-subcard p-4 text-[12.5px]" style={{ color: "var(--coral)" }}>
        无法预览 {artifact.name}：{error}
      </div>
    );
  }

  if (artifact.kind === "mesh3d" && meshData) {
    return <StlMeshViewer mesh={meshData} height={compact ? 220 : 380} />;
  }

  if ((artifact.kind === "image" || artifact.kind === "svg") && blobUrl) {
    return (
      <div
        className="overflow-hidden rounded-[14px] border flex items-center justify-center"
        style={{ background: "#0f141e", borderColor: "var(--border-hairline)", minHeight: compact ? 180 : 340 }}
      >
        <img
          src={blobUrl}
          alt={artifact.name}
          className="block max-w-full object-contain"
          style={{ maxHeight: compact ? 240 : 480 }}
        />
      </div>
    );
  }

  if (artifact.kind === "pdf" && blobUrl) {
    return (
      <div className="space-y-2">
        <div className="flex justify-end">
          <Button size="sm" icon={<ExternalLink />} onClick={() => window.open(blobUrl, "_blank", "noopener")}>
            新窗口全屏审图
          </Button>
        </div>
        <iframe
          title={artifact.name}
          src={blobUrl}
          className="w-full rounded-[14px] border"
          style={{ height: compact ? 260 : 480, borderColor: "var(--border-hairline)", background: "#ffffff" }}
        />
      </div>
    );
  }

  if (artifact.kind === "spec_table" && textData !== null) {
    return <SpecToleranceTable text={textData} ext={artifact.ext} />;
  }

  if (artifact.kind === "document" && textData !== null) {
    if (artifact.ext === ".md") {
      return (
        <div className="tahoe-subcard p-4 max-h-[420px] overflow-y-auto">
          <MarkdownContent content={textData} />
        </div>
      );
    }
    if (artifact.ext === ".html") {
      return (
        <iframe
          title={artifact.name}
          sandbox="allow-scripts"
          srcDoc={textData}
          className="w-full rounded-[14px] border bg-white"
          style={{ height: compact ? 240 : 420, borderColor: "var(--border-hairline)" }}
        />
      );
    }
    return (
      <pre
        className="m-0 rounded-[12px] border p-3.5 text-[12px] font-mono-tabular overflow-auto max-h-[400px]"
        style={{ background: "var(--bg-subtle)", borderColor: "var(--border-hairline)", color: "var(--ink-secondary)" }}
      >
        {textData}
      </pre>
    );
  }

  return (
    <div className="tahoe-subcard p-5 space-y-3 text-[13px]">
      <div className="flex items-center gap-2 font-semibold" style={{ color: "var(--ink-primary)" }}>
        <Box size={16} style={{ color: "var(--accent)" }} />
        <span>CAD 原生二进制工件 · {artifact.name}</span>
      </div>
      <p className="m-0 text-[12.5px] leading-relaxed" style={{ color: "var(--ink-secondary)" }}>
        浏览器不直接解析 {artifact.ext.toUpperCase()} 原生参数化装配体。可下载原件在 SolidWorks 中打开，或切换至同目录导出的 <code>.stl</code> 三维网格、渲染对比图与公差核验表进行在线验收。
      </p>
      <div className="flex items-center justify-between pt-1 font-mono-tabular text-[11.5px]" style={{ color: "var(--ink-muted)" }}>
        <span>路径：{artifact.path}</span>
        {!demoMode && (
          <Button size="sm" icon={<Download />} onClick={() => window.open(rawUrl, "_blank", "noopener")}>
            下载原件
          </Button>
        )}
      </div>
    </div>
  );
}
