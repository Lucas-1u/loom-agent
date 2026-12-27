import { Button, SegmentedControl } from "glisse";
import { RotateCcw } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import type { ParsedMesh, Vec3 } from "../../utils/stlParser";

interface StlMeshViewerProps {
  mesh: ParsedMesh;
  height?: number;
}

const RENDER_MODES = [
  { value: "shaded", label: "实体着光" },
  { value: "wire", label: "线框结构" },
];

export function StlMeshViewer({ mesh, height = 280 }: StlMeshViewerProps) {
  const viewportRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const [rot, setRot] = useState({ rx: -0.62, ry: 0.65 });
  const [zoom, setZoom] = useState(1.0);
  const [mode, setMode] = useState("shaded");
  const [canvasWidth, setCanvasWidth] = useState(0);
  const dragRef = useRef<{ x: number; y: number; rx: number; ry: number } | null>(null);

  useEffect(() => {
    const el = viewportRef.current;
    if (!el) return;
    const handleWheel = (e: WheelEvent) => {
      e.preventDefault();
      e.stopPropagation();
      setZoom((z) => Math.max(0.45, Math.min(2.8, z * (e.deltaY > 0 ? 0.92 : 1.08))));
    };
    el.addEventListener("wheel", handleWheel, { passive: false });
    return () => el.removeEventListener("wheel", handleWheel);
  }, []);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ro = new ResizeObserver(() => setCanvasWidth(canvas.clientWidth));
    ro.observe(canvas);
    setCanvasWidth(canvas.clientWidth);
    return () => ro.disconnect();
  }, []);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    const w = canvas.clientWidth || 480;
    const h = canvas.clientHeight || height;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    canvas.width = Math.round(w * dpr);
    canvas.height = Math.round(h * dpr);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

    const isDark = document.documentElement.getAttribute("data-theme") === "dark";
    ctx.fillStyle = isDark ? "#0e131c" : "#eef2f8";
    ctx.fillRect(0, 0, w, h);

    // Subtle CAD grid backdrop
    ctx.strokeStyle = isDark ? "rgba(255,255,255,0.05)" : "rgba(29,29,31,0.06)";
    ctx.lineWidth = 1;
    for (let x = 24; x < w; x += 28) {
      ctx.beginPath();
      ctx.moveTo(x, 0);
      ctx.lineTo(x, h);
      ctx.stroke();
    }
    for (let y = 24; y < h; y += 28) {
      ctx.beginPath();
      ctx.moveTo(0, y);
      ctx.lineTo(w, y);
      ctx.stroke();
    }

    if (mesh.triangles.length === 0) return;

    const cx = mesh.center.x, cy = mesh.center.y, cz = mesh.center.z;
    const scale = ((Math.min(w, h) * 0.42) / mesh.radius) * zoom;
    const cosX = Math.cos(rot.rx), sinX = Math.sin(rot.rx);
    const cosY = Math.cos(rot.ry), sinY = Math.sin(rot.ry);

    const project = (p: Vec3) => {
      const dx = p.x - cx, dy = p.y - cy, dz = p.z - cz;
      const x1 = dx * cosY - dy * sinY;
      const y1 = dx * sinY + dy * cosY;
      const y2 = y1 * cosX - dz * sinX;
      const z2 = y1 * sinX + dz * cosX;
      return { sx: w / 2 + x1 * scale, sy: h / 2 - z2 * scale, depth: y2 };
    };

    const light = { x: 0.45, y: 0.6, z: 0.66 };
    const projected = mesh.triangles.map((t) => {
      const pa = project(t.a), pb = project(t.b), pc = project(t.c);
      const nx1 = t.normal.x * cosY - t.normal.y * sinY;
      const ny1 = t.normal.x * sinY + t.normal.y * cosY;
      const ny2 = ny1 * cosX - t.normal.z * sinX;
      const nz2 = ny1 * sinX + t.normal.z * cosX;
      const diffuse = Math.max(0.18, Math.abs(nx1 * light.x + ny2 * light.y + nz2 * light.z));
      return { pa, pb, pc, depth: (pa.depth + pb.depth + pc.depth) / 3, diffuse };
    });

    projected.sort((u, v) => u.depth - v.depth);

    for (const item of projected) {
      ctx.beginPath();
      ctx.moveTo(item.pa.sx, item.pa.sy);
      ctx.lineTo(item.pb.sx, item.pb.sy);
      ctx.lineTo(item.pc.sx, item.pc.sy);
      ctx.closePath();

      if (mode === "wire") {
        ctx.strokeStyle = isDark ? "rgba(41, 151, 255, 0.72)" : "rgba(0, 102, 204, 0.72)";
        ctx.lineWidth = 0.85;
        ctx.stroke();
      } else {
        const shade = Math.round(item.diffuse * 255);
        const r = Math.round(shade * (isDark ? 0.36 : 0.28) + (isDark ? 34 : 58));
        const g = Math.round(shade * (isDark ? 0.62 : 0.54) + (isDark ? 54 : 84));
        const b = Math.round(shade * (isDark ? 0.92 : 0.88) + (isDark ? 72 : 112));
        ctx.fillStyle = `rgb(${Math.min(245, r)}, ${Math.min(248, g)}, ${Math.min(255, b)})`;
        ctx.fill();
        ctx.strokeStyle = isDark ? "rgba(255,255,255,0.08)" : "rgba(0, 42, 92, 0.14)";
        ctx.lineWidth = 0.5;
        ctx.stroke();
      }
    }
  }, [mesh, rot, zoom, mode, height, canvasWidth]);

  return (
    <div className="space-y-2.5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <SegmentedControl
          aria-label="三维渲染模式"
          size="sm"
          items={RENDER_MODES}
          value={mode}
          onValueChange={setMode}
        />
        <div className="flex items-center gap-1.5">
          {[
            { label: "ISO", rx: -0.62, ry: 0.65 },
            { label: "前", rx: 0, ry: 0 },
            { label: "顶", rx: -Math.PI / 2, ry: 0 },
            { label: "右", rx: 0, ry: Math.PI / 2 },
          ].map((preset) => (
            <Button
              key={preset.label}
              size="sm"
              onClick={() => setRot({ rx: preset.rx, ry: preset.ry })}
            >
              {preset.label}
            </Button>
          ))}
          <Button
            size="sm"
            icon={<RotateCcw />}
            aria-label="重置视角"
            onClick={() => {
              setRot({ rx: -0.62, ry: 0.65 });
              setZoom(1);
            }}
          />
        </div>
      </div>

      <div
        ref={viewportRef}
        className="relative overflow-hidden rounded-[14px] border cursor-grab active:cursor-grabbing select-none"
        style={{ height, borderColor: "var(--border-hairline)", overscrollBehavior: "contain", touchAction: "none" }}
        onPointerDown={(e) => {
          dragRef.current = { x: e.clientX, y: e.clientY, rx: rot.rx, ry: rot.ry };
          e.currentTarget.setPointerCapture(e.pointerId);
        }}
        onPointerMove={(e) => {
          if (!dragRef.current) return;
          const dx = e.clientX - dragRef.current.x;
          const dy = e.clientY - dragRef.current.y;
          setRot({ rx: dragRef.current.rx + dy * 0.01, ry: dragRef.current.ry + dx * 0.01 });
        }}
        onPointerUp={() => {
          dragRef.current = null;
        }}
      >
        <canvas ref={canvasRef} className="block h-full w-full" />
        <div
          className="pointer-events-none absolute left-3 bottom-2.5 rounded-full px-2.5 py-0.5 font-mono-tabular text-[10.5px]"
          style={{ background: "rgba(14,19,28,0.76)", color: "#e6edf8" }}
        >
          {mesh.size.x.toFixed(1)} × {mesh.size.y.toFixed(1)} × {mesh.size.z.toFixed(1)} mm · {mesh.triangles.length} tris
        </div>
        {canvasWidth >= 420 && (
          <div
            className="pointer-events-none absolute right-3 bottom-2.5 rounded-full px-2.5 py-0.5 font-mono-tabular text-[10px]"
            style={{ background: "rgba(14,19,28,0.76)", color: "#a9bdd9" }}
          >
            拖拽旋转 · 滚轮缩放
          </div>
        )}
      </div>
    </div>
  );
}
