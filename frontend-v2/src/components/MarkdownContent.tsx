import { Check, Code2, Copy, Eye } from "lucide-react";
import { useMemo, useState, type ReactNode } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

function buildPreviewDoc(lang: string, code: string): string {
  if (lang === "svg") {
    return `<!doctype html><html><head><meta charset="utf-8"/><style>html,body{margin:0;padding:8px 12px;background:#111114;display:flex;align-items:center;justify-content:center;width:100%;height:100vh;box-sizing:border-box;overflow:hidden;}svg{width:100%;height:100%;max-height:212px;display:block;}</style></head><body>${code}</body></html>`;
  }
  return code;
}

function CodeBlock({ lang, code }: { lang: string; code: string }) {
  const isPreviewable = lang === "html" || lang === "svg";
  const [tab, setTab] = useState<"preview" | "code">(isPreviewable ? "preview" : "code");
  const [copied, setCopied] = useState(false);

  const srcDoc = useMemo(() => (isPreviewable ? buildPreviewDoc(lang, code) : ""), [isPreviewable, lang, code]);

  const handleCopy = () => {
    void navigator.clipboard?.writeText(code);
    setCopied(true);
    window.setTimeout(() => setCopied(false), 1600);
  };

  return (
    <div
      className="my-3.5 overflow-hidden rounded-xl border"
      style={{ background: "var(--bg-rail)", borderColor: "var(--border-hairline)" }}
    >
      <div
        className="flex items-center justify-between px-3.5 py-2 text-xs border-b"
        style={{ borderColor: "var(--border-hairline)", background: "var(--bg-subtle)" }}
      >
        <div className="flex items-center gap-2">
          <span className="font-mono-tabular uppercase tracking-wider text-[11px]" style={{ color: "var(--ink-muted)" }}>
            {lang || "text"}
          </span>
          {isPreviewable && (
            <div
              className="inline-flex rounded-md p-0.5 border"
              style={{ borderColor: "var(--border-hairline)", background: "var(--bg-surface)" }}
            >
              <button
                type="button"
                onClick={() => setTab("preview")}
                className="inline-flex items-center gap-1 rounded px-2 py-0.5 text-[11px] transition-colors cursor-pointer"
                style={{
                  background: tab === "preview" ? "var(--accent-soft)" : "transparent",
                  color: tab === "preview" ? "var(--accent)" : "var(--ink-secondary)",
                }}
              >
                <Eye size={11} />
                预览
              </button>
              <button
                type="button"
                onClick={() => setTab("code")}
                className="inline-flex items-center gap-1 rounded px-2 py-0.5 text-[11px] transition-colors cursor-pointer"
                style={{
                  background: tab === "code" ? "var(--accent-soft)" : "transparent",
                  color: tab === "code" ? "var(--accent)" : "var(--ink-secondary)",
                }}
              >
                <Code2 size={11} />
                源码
              </button>
            </div>
          )}
        </div>
        <button
          type="button"
          onClick={handleCopy}
          className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-[11px] transition-colors cursor-pointer"
          style={{ color: copied ? "var(--emerald)" : "var(--ink-secondary)" }}
        >
          {copied ? <Check size={12} /> : <Copy size={12} />}
          {copied ? "已复制" : "复制"}
        </button>
      </div>

      {isPreviewable && tab === "preview" ? (
        <div className="w-full bg-[#111114]">
          <iframe
            title={`preview-${lang}`}
            sandbox="allow-scripts"
            srcDoc={srcDoc}
            className="w-full border-0 block"
            style={{ height: lang === "svg" ? 228 : 320 }}
          />
        </div>
      ) : (
        <pre className="m-0 overflow-x-auto p-3.5 text-[12.5px] leading-relaxed font-mono-tabular" style={{ color: "var(--ink-primary)" }}>
          <code>{code}</code>
        </pre>
      )}
    </div>
  );
}

export function MarkdownContent({ content }: { content: string }) {
  return (
    <div className="atelier-prose">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        components={{
          pre({ children }) {
            return <>{children}</>;
          },
          code({ className, children, ...rest }) {
            const match = /language-([\w-]+)/.exec(className || "");
            const raw = String(children ?? "").replace(/\n$/, "");
            const isBlock = Boolean(match) || raw.includes("\n");
            if (isBlock) {
              return <CodeBlock lang={(match?.[1] ?? "").toLowerCase()} code={raw} />;
            }
            return (
              <code className={className} {...rest}>
                {children as ReactNode}
              </code>
            );
          },
        }}
      >
        {content}
      </ReactMarkdown>
    </div>
  );
}
