import type { ArtifactItem } from "../types/protocol";

const NOW = Math.floor(Date.now() / 1000);

const BEFORE_BLUEPRINT_SVG = `<svg viewBox="0 0 640 380" xmlns="http://www.w3.org/2000/svg" style="background:#0f141e;font-family:Inter,system-ui,sans-serif">
  <rect x="16" y="16" width="608" height="348" rx="10" fill="none" stroke="#2c3a52" stroke-width="1.5"/>
  <text x="36" y="46" fill="#ff6b6b" font-size="13" font-weight="600">BEFORE · v1 原始草图（存在干涉告警）</text>
  <circle cx="240" cy="200" r="118" fill="#182234" stroke="#6d86aa" stroke-width="2"/>
  <circle cx="240" cy="200" r="88" fill="none" stroke="#3b5170" stroke-dasharray="6 5" stroke-width="1.5"/>
  <circle cx="240" cy="200" r="56" fill="#0f141e" stroke="#6d86aa" stroke-width="2"/>
  <circle cx="328" cy="200" r="13" fill="#ff453a" fill-opacity="0.32" stroke="#ff453a" stroke-width="2"/>
  <circle cx="152" cy="200" r="11" fill="#0f141e" stroke="#6d86aa" stroke-width="1.8"/>
  <circle cx="240" cy="112" r="11" fill="#0f141e" stroke="#6d86aa" stroke-width="1.8"/>
  <circle cx="240" cy="288" r="11" fill="#0f141e" stroke="#6d86aa" stroke-width="1.8"/>
  <line x1="336" y1="190" x2="404" y2="128" stroke="#ff453a" stroke-width="1.5"/>
  <rect x="404" y="102" width="194" height="72" rx="8" fill="#2a1519" stroke="#ff453a"/>
  <text x="418" y="126" fill="#ff6b6b" font-size="12" font-weight="600">⚠ 螺栓孔偏心 + 无倒角</text>
  <text x="418" y="146" fill="#d8c3c6" font-size="11">Ø19.4 mm（超差 +1.4 mm）</text>
  <text x="418" y="164" fill="#d8c3c6" font-size="11">颈部过渡 R0 应力集中</text>
</svg>`;

const AFTER_BLUEPRINT_SVG = `<svg viewBox="0 0 640 380" xmlns="http://www.w3.org/2000/svg" style="background:#0f141e;font-family:Inter,system-ui,sans-serif">
  <rect x="16" y="16" width="608" height="348" rx="10" fill="none" stroke="#2c3a52" stroke-width="1.5"/>
  <text x="36" y="46" fill="#2997ff" font-size="13" font-weight="600">AFTER · v2 自动修复后（HG/T 20592 PN16 验收通过）</text>
  <circle cx="240" cy="200" r="118" fill="#16263d" stroke="#2997ff" stroke-width="2.2"/>
  <circle cx="240" cy="200" r="94" fill="none" stroke="#2997ff" stroke-dasharray="6 5" stroke-opacity="0.7" stroke-width="1.5"/>
  <circle cx="240" cy="200" r="56" fill="#0f141e" stroke="#5ac8fa" stroke-width="2.2"/>
  <circle cx="334" cy="200" r="10.5" fill="#0f141e" stroke="#2997ff" stroke-width="2"/>
  <circle cx="146" cy="200" r="10.5" fill="#0f141e" stroke="#2997ff" stroke-width="2"/>
  <circle cx="240" cy="106" r="10.5" fill="#0f141e" stroke="#2997ff" stroke-width="2"/>
  <circle cx="240" cy="294" r="10.5" fill="#0f141e" stroke="#2997ff" stroke-width="2"/>
  <circle cx="306" cy="134" r="10.5" fill="#0f141e" stroke="#2997ff" stroke-width="2"/>
  <circle cx="174" cy="134" r="10.5" fill="#0f141e" stroke="#2997ff" stroke-width="2"/>
  <circle cx="306" cy="266" r="10.5" fill="#0f141e" stroke="#2997ff" stroke-width="2"/>
  <circle cx="174" cy="266" r="10.5" fill="#0f141e" stroke="#2997ff" stroke-width="2"/>
  <line x1="342" y1="192" x2="404" y2="128" stroke="#2997ff" stroke-width="1.5"/>
  <rect x="404" y="102" width="194" height="86" rx="8" fill="#12243b" stroke="#2997ff"/>
  <text x="418" y="126" fill="#2997ff" font-size="12" font-weight="600">✓ 几何与公差全项达标</text>
  <text x="418" y="146" fill="#d7e7fb" font-size="11">8 × Ø18.0 mm 均布 K=160</text>
  <text x="418" y="164" fill="#d7e7fb" font-size="11">颈部增设 R3.0 过渡圆角</text>
  <text x="418" y="180" fill="#5ac8fa" font-size="11">零干涉 · 质量 4.18 kg</text>
</svg>`;

const TOLERANCE_SPEC_JSON = JSON.stringify(
  {
    standard: "HG/T 20592-2009 DN80 PN16",
    part: "flange_dn80.SLDPRT",
    checked_at: "2026-12-27 17:35",
    items: [
      { name: "法兰外径 D", nominal: "200.0", actual: "200.0", tolerance: "±0.5", unit: "mm", status: "pass" },
      { name: "螺栓孔中心圆 K", nominal: "160.0", actual: "160.0", tolerance: "±0.3", unit: "mm", status: "pass" },
      { name: "螺栓孔直径 d", nominal: "18.0", actual: "18.0", tolerance: "+0.2 / 0", unit: "mm", status: "pass" },
      { name: "法兰厚度 C", nominal: "20.0", actual: "20.0", tolerance: "±0.4", unit: "mm", status: "pass" },
      { name: "颈部圆角 R", nominal: "3.0", actual: "2.8", tolerance: "±0.3", unit: "mm", status: "warn", note: "接近下差，建议复核刀尖半径" },
      { name: "静干涉检测", nominal: "0", actual: "0", tolerance: "0", unit: "处", status: "pass" },
    ],
  },
  null,
  2,
);

const QA_NOTE_MD = `# DN80 PN16 法兰自动化出图验收单

- **零件模型**：\`flange_dn80.SLDPRT\`（经 SolidWorks MCP 重建并导出 STL / 蓝图对比）
- **核验结论**：6 项几何与装配指标中 **5 项通过、1 项预警（颈部圆角 R2.8 mm 在公差带内）**，无超差与干涉项。
- **对比验证**：已在「对比」视图中核对 \`v1\` 孔径超差修复至 \`v2\` 标准均布 8 孔的过程。`;

export const DEMO_ARTIFACTS: ArtifactItem[] = [
  {
    id: "exports/flange_dn80.stl",
    path: "exports/flange_dn80.stl",
    name: "flange_dn80.stl",
    ext: ".stl",
    kind: "mesh3d",
    mime: "model/stl",
    previewable: true,
    source: "session",
    action: "create",
    task_id: "task-wave3-main",
    bytes: 48200,
    mtime: NOW - 180,
  },
  {
    id: "exports/tolerance_audit.json",
    path: "exports/tolerance_audit.json",
    name: "tolerance_audit.json",
    ext: ".json",
    kind: "spec_table",
    mime: "application/json",
    previewable: true,
    source: "session",
    action: "create",
    task_id: "task-wave3-main",
    bytes: 942,
    mtime: NOW - 210,
  },
  {
    id: "exports/flange_v2_after.svg",
    path: "exports/flange_v2_after.svg",
    name: "flange_v2_after.svg",
    ext: ".svg",
    kind: "image",
    mime: "image/svg+xml",
    previewable: true,
    source: "session",
    action: "create",
    task_id: "task-wave3-main",
    bytes: 1890,
    mtime: NOW - 240,
  },
  {
    id: "exports/flange_v1_before.svg",
    path: "exports/flange_v1_before.svg",
    name: "flange_v1_before.svg",
    ext: ".svg",
    kind: "image",
    mime: "image/svg+xml",
    previewable: true,
    source: "workspace",
    bytes: 1520,
    mtime: NOW - 900,
  },
  {
    id: "models/flange_dn80.SLDPRT",
    path: "models/flange_dn80.SLDPRT",
    name: "flange_dn80.SLDPRT",
    ext: ".sldprt",
    kind: "cad_binary",
    mime: "application/octet-stream",
    previewable: false,
    source: "workspace",
    bytes: 342_500,
    mtime: NOW - 300,
  },
  {
    id: "docs/qa_summary.md",
    path: "docs/qa_summary.md",
    name: "qa_summary.md",
    ext: ".md",
    kind: "document",
    mime: "text/markdown",
    previewable: true,
    source: "session",
    action: "create",
    task_id: "task-wave3-main",
    bytes: 368,
    mtime: NOW - 160,
  },
];

export const DEMO_ARTIFACT_CONTENT: Record<string, string> = {
  "exports/flange_v1_before.svg": `data:image/svg+xml;charset=utf-8,${encodeURIComponent(BEFORE_BLUEPRINT_SVG)}`,
  "exports/flange_v2_after.svg": `data:image/svg+xml;charset=utf-8,${encodeURIComponent(AFTER_BLUEPRINT_SVG)}`,
  "exports/tolerance_audit.json": TOLERANCE_SPEC_JSON,
  "docs/qa_summary.md": QA_NOTE_MD,
};
