import { useEffect, useRef } from "react";

interface TahoeBackdropProps {
  theme: "light" | "dark";
  ambient: boolean;
}

/**
 * Same-origin high-DPI canvas marked with `data-glisse-backdrop=""` so Glisse's
 * Liquid Glass bends, frosts, and catches rim specular highlights in every browser.
 */
export function TahoeBackdrop({ theme, ambient }: TahoeBackdropProps) {
  const canvasRef = useRef<HTMLCanvasElement>(null);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    const draw = () => {
      const w = Math.max(window.innerWidth, 1280);
      const h = Math.max(window.innerHeight, 800);
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      canvas.width = Math.round(w * dpr);
      canvas.height = Math.round(h * dpr);
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

      if (!ambient) {
        ctx.fillStyle = theme === "dark" ? "#16171a" : "#f5f5f7";
        ctx.fillRect(0, 0, w, h);
        return;
      }

      if (theme === "light") {
        // Restrained macOS Tahoe Morning Mist — luminous alabaster with coastal sky & warm sand light
        const base = ctx.createLinearGradient(0, 0, w, h);
        base.addColorStop(0, "#eef3fa");
        base.addColorStop(0.52, "#f6f7fa");
        base.addColorStop(1, "#f2eee8");
        ctx.fillStyle = base;
        ctx.fillRect(0, 0, w, h);

        const orbs: Array<[number, number, number, string, string]> = [
          [w * 0.16, h * 0.18, w * 0.44, "rgba(138, 196, 250, 0.34)", "rgba(138, 196, 250, 0)"],
          [w * 0.84, h * 0.16, w * 0.42, "rgba(148, 218, 224, 0.28)", "rgba(148, 218, 224, 0)"],
          [w * 0.52, h * 0.88, w * 0.46, "rgba(236, 212, 184, 0.32)", "rgba(236, 212, 184, 0)"],
          [w * 0.86, h * 0.82, w * 0.36, "rgba(164, 194, 244, 0.26)", "rgba(164, 194, 244, 0)"],
        ];
        for (const [cx, cy, r, inner, outer] of orbs) {
          const g = ctx.createRadialGradient(cx, cy, 0, cx, cy, r);
          g.addColorStop(0, inner);
          g.addColorStop(1, outer);
          ctx.fillStyle = g;
          ctx.fillRect(0, 0, w, h);
        }

        // Subtle alpine horizon ribbon so top/bottom Liquid Glass catches clean refractive curvature
        ctx.save();
        ctx.beginPath();
        ctx.moveTo(0, h * 0.68);
        ctx.bezierCurveTo(w * 0.28, h * 0.58, w * 0.64, h * 0.78, w, h * 0.62);
        ctx.lineTo(w, h);
        ctx.lineTo(0, h);
        ctx.closePath();
        const horizon = ctx.createLinearGradient(0, h * 0.56, 0, h);
        horizon.addColorStop(0, "rgba(196, 218, 244, 0.22)");
        horizon.addColorStop(1, "rgba(255, 255, 255, 0.04)");
        ctx.fillStyle = horizon;
        ctx.fill();
        ctx.restore();
      } else {
        // Restrained macOS Tahoe Midnight Dusk — deep slate obsidian with cobalt fjord horizon
        const base = ctx.createLinearGradient(0, 0, w, h);
        base.addColorStop(0, "#0c111b");
        base.addColorStop(0.55, "#11151f");
        base.addColorStop(1, "#0d1218");
        ctx.fillStyle = base;
        ctx.fillRect(0, 0, w, h);

        const orbs: Array<[number, number, number, string, string]> = [
          [w * 0.18, h * 0.2, w * 0.44, "rgba(38, 108, 212, 0.30)", "rgba(38, 108, 212, 0)"],
          [w * 0.82, h * 0.18, w * 0.42, "rgba(20, 118, 148, 0.24)", "rgba(20, 118, 148, 0)"],
          [w * 0.52, h * 0.88, w * 0.48, "rgba(56, 84, 168, 0.22)", "rgba(56, 84, 168, 0)"],
          [w * 0.88, h * 0.82, w * 0.34, "rgba(41, 151, 255, 0.16)", "rgba(41, 151, 255, 0)"],
        ];
        for (const [cx, cy, r, inner, outer] of orbs) {
          const g = ctx.createRadialGradient(cx, cy, 0, cx, cy, r);
          g.addColorStop(0, inner);
          g.addColorStop(1, outer);
          ctx.fillStyle = g;
          ctx.fillRect(0, 0, w, h);
        }

        ctx.save();
        ctx.beginPath();
        ctx.moveTo(0, h * 0.66);
        ctx.bezierCurveTo(w * 0.3, h * 0.56, w * 0.68, h * 0.76, w, h * 0.6);
        ctx.lineTo(w, h);
        ctx.lineTo(0, h);
        ctx.closePath();
        const horizon = ctx.createLinearGradient(0, h * 0.54, 0, h);
        horizon.addColorStop(0, "rgba(41, 151, 255, 0.11)");
        horizon.addColorStop(1, "rgba(10, 14, 22, 0.02)");
        ctx.fillStyle = horizon;
        ctx.fill();
        ctx.restore();
      }
    };

    draw();
    window.addEventListener("resize", draw);
    return () => window.removeEventListener("resize", draw);
  }, [theme, ambient]);

  return (
    <canvas
      ref={canvasRef}
      data-glisse-backdrop=""
      aria-hidden="true"
      className="pointer-events-none fixed inset-0 h-full w-full"
      style={{ zIndex: 0 }}
    />
  );
}
