import { Button, Select, Slider } from "glisse";
import { ArrowLeftRight } from "lucide-react";
import { useState } from "react";

export interface CompareOption {
  id: string;
  label: string;
  src: string;
}

interface BeforeAfterCompareProps {
  options: CompareOption[];
  initialBeforeId?: string;
  initialAfterId?: string;
  height?: number;
}

export function BeforeAfterCompare({
  options,
  initialBeforeId,
  initialAfterId,
  height = 290,
}: BeforeAfterCompareProps) {
  const [beforeId, setBeforeId] = useState(initialBeforeId || options[0]?.id || "");
  const [afterId, setAfterId] = useState(initialAfterId || options[1]?.id || options[0]?.id || "");
  const [split, setSplit] = useState(50);

  const before = options.find((o) => o.id === beforeId) ?? options[0];
  const after = options.find((o) => o.id === afterId) ?? options[1] ?? options[0];

  if (!before || !after) {
    return (
      <div className="tahoe-card p-6 text-center text-[12.5px]" style={{ color: "var(--ink-muted)" }}>
        至少需要 2 张图像或工程图工件才能启用 Before / After 滑杆对比
      </div>
    );
  }

  const selectItems = options.map((o) => ({ value: o.id, label: o.label }));

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-2">
        <div className="flex-1 min-w-[120px]">
          <Select
            aria-label="选择优化前工件"
            size="sm"
            items={selectItems}
            value={before.id}
            onValueChange={setBeforeId}
            style={{ width: "100%" }}
          />
        </div>
        <Button
          size="sm"
          icon={<ArrowLeftRight />}
          aria-label="交换前后对比图"
          onClick={() => {
            setBeforeId(after.id);
            setAfterId(before.id);
          }}
        />
        <div className="flex-1 min-w-[120px]">
          <Select
            aria-label="选择优化后工件"
            size="sm"
            items={selectItems}
            value={after.id}
            onValueChange={setAfterId}
            style={{ width: "100%" }}
          />
        </div>
      </div>

      <div
        className="relative overflow-hidden rounded-[14px] border select-none"
        style={{ height, borderColor: "var(--border-hairline)", background: "#0f141e" }}
      >
        <img
          src={after.src}
          alt={after.label}
          className="absolute inset-0 h-full w-full object-contain pointer-events-none"
        />

        <div
          className="absolute inset-0 overflow-hidden pointer-events-none"
          style={{ clipPath: `inset(0 ${100 - split}% 0 0)` }}
        >
          <img
            src={before.src}
            alt={before.label}
            className="h-full w-full object-contain"
          />
        </div>

        <div
          className="pointer-events-none absolute top-0 bottom-0 w-[2px]"
          style={{ left: `${split}%`, background: "var(--accent)" }}
        >
          <div
            className="absolute top-1/2 -translate-x-1/2 -translate-y-1/2 flex h-7 w-7 items-center justify-center rounded-full font-mono-tabular text-[10px] font-semibold"
            style={{ background: "var(--accent)", color: "#ffffff" }}
          >
            ⇆
          </div>
        </div>

        <span
          className="pointer-events-none absolute left-3 top-2.5 rounded-full px-2.5 py-0.5 font-mono-tabular text-[10.5px]"
          style={{ background: "rgba(15,20,30,0.78)", color: "#e6edf8" }}
        >
          BEFORE · {before.label}
        </span>
        <span
          className="pointer-events-none absolute right-3 top-2.5 rounded-full px-2.5 py-0.5 font-mono-tabular text-[10.5px]"
          style={{ background: "rgba(0,102,204,0.86)", color: "#ffffff" }}
        >
          AFTER · {after.label}
        </span>
      </div>

      <div className="flex items-center gap-3 px-1">
        <span className="font-mono-tabular text-[11px] shrink-0" style={{ color: "var(--ink-muted)" }}>
          对比分割 {Math.round(split)}%
        </span>
        <div className="flex-1">
          <Slider aria-label="Before/After 对比分割比例" value={split} onValueChange={setSplit} min={0} max={100} />
        </div>
      </div>
    </div>
  );
}
