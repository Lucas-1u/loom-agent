import { Progress, SegmentedControl } from "glisse";
import { useMemo, useState } from "react";

interface SpecRow {
  name: string;
  nominal: string;
  actual: string;
  tolerance: string;
  unit: string;
  status: "pass" | "warn" | "fail" | string;
  note?: string;
}

interface ParsedSpec {
  mode: "tolerance" | "csv" | "raw";
  title?: string;
  subtitle?: string;
  rows: SpecRow[];
  csvHeaders: string[];
  csvRows: string[][];
}

function parseSpecContent(text: string, ext: string): ParsedSpec {
  if (ext === ".csv" || ext === ".tsv") {
    const sep = ext === ".tsv" ? "\t" : ",";
    const lines = text.split(/\r?\n/).filter((l) => l.trim().length > 0);
    if (lines.length >= 1) {
      const headers = lines[0].split(sep).map((s) => s.trim().replace(/^"|"$/g, ""));
      const csvRows = lines.slice(1, 200).map((l) => l.split(sep).map((s) => s.trim().replace(/^"|"$/g, "")));
      return { mode: "csv", rows: [], csvHeaders: headers, csvRows };
    }
  }
  try {
    const obj = JSON.parse(text) as Record<string, unknown>;
    const list = Array.isArray(obj) ? obj : Array.isArray(obj.items) ? obj.items : Array.isArray(obj.checks) ? obj.checks : null;
    if (list && list.length > 0 && typeof list[0] === "object") {
      const rows: SpecRow[] = list.map((item, idx) => {
        const o = (item ?? {}) as Record<string, unknown>;
        return {
          name: String(o.name ?? o.parameter ?? o.metric ?? `项 ${idx + 1}`),
          nominal: String(o.nominal ?? o.target ?? o.expected ?? "—"),
          actual: String(o.actual ?? o.value ?? o.measured ?? "—"),
          tolerance: String(o.tolerance ?? o.limit ?? "—"),
          unit: String(o.unit ?? ""),
          status: String(o.status ?? (o.ok === false ? "fail" : "pass")).toLowerCase(),
          note: typeof o.note === "string" ? o.note : undefined,
        };
      });
      return {
        mode: "tolerance",
        title: typeof obj.part === "string" ? obj.part : undefined,
        subtitle: typeof obj.standard === "string" ? obj.standard : undefined,
        rows,
        csvHeaders: [],
        csvRows: [],
      };
    }
  } catch { /* fall back to raw */ }
  return { mode: "raw", rows: [], csvHeaders: [], csvRows: [] };
}

const FILTER_ITEMS = [
  { value: "all", label: "全部" },
  { value: "pass", label: "通过" },
  { value: "warn", label: "预警" },
  { value: "fail", label: "超差" },
];

export function SpecToleranceTable({ text, ext }: { text: string; ext: string }) {
  const [view, setView] = useState("table");
  const [statusFilter, setStatusFilter] = useState("all");
  const parsed = useMemo(() => parseSpecContent(text, ext), [text, ext]);

  if (parsed.mode === "raw" || view === "raw") {
    return (
      <div className="space-y-2.5">
        {parsed.mode !== "raw" && (
          <SegmentedControl
            aria-label="视图切换"
            size="sm"
            items={[{ value: "table", label: "结构化核验表" }, { value: "raw", label: "原始数据" }]}
            value={view}
            onValueChange={setView}
          />
        )}
        <pre
          className="m-0 rounded-[12px] border p-3.5 text-[12px] font-mono-tabular overflow-auto max-h-[380px]"
          style={{ background: "var(--bg-subtle)", borderColor: "var(--border-hairline)", color: "var(--ink-secondary)" }}
        >
          {text}
        </pre>
      </div>
    );
  }

  if (parsed.mode === "csv") {
    return (
      <div className="space-y-2.5">
        <SegmentedControl
          aria-label="视图切换"
          size="sm"
          items={[{ value: "table", label: "数据表" }, { value: "raw", label: "源码" }]}
          value={view}
          onValueChange={setView}
        />
        <div className="overflow-x-auto rounded-[12px] border" style={{ borderColor: "var(--border-hairline)" }}>
          <table className="w-full border-collapse text-[12px] font-mono-tabular">
            <thead>
              <tr style={{ background: "var(--bg-subtle)" }}>
                {parsed.csvHeaders.map((h, i) => (
                  <th key={i} className="px-3 py-2 text-left font-semibold border-b" style={{ borderColor: "var(--border-hairline)" }}>
                    {h}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {parsed.csvRows.map((row, rIdx) => (
                <tr key={rIdx} className="border-b last:border-b-0" style={{ borderColor: "var(--border-hairline)" }}>
                  {row.map((cell, cIdx) => (
                    <td key={cIdx} className="px-3 py-1.5" style={{ color: "var(--ink-secondary)" }}>
                      {cell}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    );
  }

  const passCount = parsed.rows.filter((r) => r.status === "pass" || r.status === "ok").length;
  const filtered = parsed.rows.filter((r) => statusFilter === "all" || r.status === statusFilter);

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          {parsed.title && <div className="text-[13.5px] font-semibold" style={{ color: "var(--ink-primary)" }}>{parsed.title}</div>}
          {parsed.subtitle && <div className="font-mono-tabular text-[11px]" style={{ color: "var(--ink-muted)" }}>{parsed.subtitle}</div>}
        </div>
        <SegmentedControl
          aria-label="核验视图切换"
          size="sm"
          items={[{ value: "table", label: "核验表" }, { value: "raw", label: "JSON" }]}
          value={view}
          onValueChange={setView}
        />
      </div>

      <div className="space-y-1.5">
        <div className="flex items-center justify-between text-[11.5px] font-mono-tabular">
          <span style={{ color: "var(--ink-secondary)" }}>几何与公差达标率</span>
          <span style={{ color: "var(--accent)" }}>
            {passCount}/{parsed.rows.length} PASS
          </span>
        </div>
        <Progress aria-label="公差核验通过率" value={passCount} max={Math.max(1, parsed.rows.length)} />
      </div>

      <SegmentedControl
        aria-label="按核验结果筛选"
        size="sm"
        items={FILTER_ITEMS}
        value={statusFilter}
        onValueChange={setStatusFilter}
      />

      <div className="overflow-x-auto rounded-[12px] border" style={{ borderColor: "var(--border-hairline)" }}>
        <table className="w-full border-collapse text-[12px]">
          <thead>
            <tr style={{ background: "var(--bg-subtle)", color: "var(--ink-muted)" }}>
              <th className="px-3 py-2 text-left font-semibold">检验项</th>
              <th className="px-2.5 py-2 text-right font-semibold">标称</th>
              <th className="px-2.5 py-2 text-right font-semibold">实测</th>
              <th className="px-2.5 py-2 text-right font-semibold">公差</th>
              <th className="px-3 py-2 text-center font-semibold">判定</th>
            </tr>
          </thead>
          <tbody>
            {filtered.map((row, idx) => {
              const isFail = row.status === "fail" || row.status === "error";
              const isWarn = row.status === "warn" || row.status === "warning";
              return (
                <tr key={idx} className="border-t" style={{ borderColor: "var(--border-hairline)" }}>
                  <td className="px-3 py-2 min-w-[116px]">
                    <div className="font-semibold" style={{ color: "var(--ink-primary)" }}>{row.name}</div>
                    {row.note && <div className="text-[11px] mt-0.5" style={{ color: "var(--ink-muted)" }}>{row.note}</div>}
                  </td>
                  <td className="px-2.5 py-2 text-right font-mono-tabular whitespace-nowrap" style={{ color: "var(--ink-secondary)" }}>
                    {row.nominal} {row.unit}
                  </td>
                  <td className="px-2.5 py-2 text-right font-mono-tabular font-semibold whitespace-nowrap" style={{ color: "var(--ink-primary)" }}>
                    {row.actual} {row.unit}
                  </td>
                  <td className="px-2.5 py-2 text-right font-mono-tabular whitespace-nowrap" style={{ color: "var(--ink-muted)" }}>
                    {row.tolerance}
                  </td>
                  <td className="px-3 py-2 text-center">
                    <span
                      className="inline-block rounded-full px-2 py-0.5 font-mono-tabular text-[10.5px] font-semibold uppercase"
                      style={{
                        background: isFail ? "var(--coral-soft)" : isWarn ? "var(--bg-hover)" : "var(--accent-soft)",
                        color: isFail ? "var(--coral)" : isWarn ? "var(--ink-primary)" : "var(--accent)",
                      }}
                    >
                      {row.status}
                    </span>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}
