import type {
  BranchNode,
  ChatMessage,
  HealthResponse,
  LlmSettings,
  McpStatus,
  Session,
  SkillItem,
  StatsResponse,
  TaskSnapshot,
} from "../types/protocol";

const NOW = Math.floor(Date.now() / 1000);

export const DEMO_SESSIONS: Session[] = [
  {
    session_id: "sess-harness-audit",
    title: "Wave 3 KV Cache 观测与子代理配额隔离",
    workspace: "D:\\Loom_agent\\loom",
    created_at: NOW - 1800,
    updated_at: NOW - 380,
  },
  {
    session_id: "sess-solidworks-cad",
    title: "SolidWorks DN80 法兰零件参数核验",
    workspace: "D:\\CAD_Workspaces\\flange_v2",
    created_at: NOW - 5400,
    updated_at: NOW - 3880,
  },
];

export const DEMO_TASKS: Record<string, TaskSnapshot[]> = {
  "sess-harness-audit": [
    {
      task_id: "task-wave3-main",
      session_id: "sess-harness-audit",
      goal: "收口 Wave 3 KV Cache 命中率观测与子代理隔离配额",
      status: "done",
      model: "deepseek-reasoner",
      workspace: "D:\\Loom_agent\\loom",
      created_at: NOW - 420,
      started_at: NOW - 420,
      ended_at: NOW - 380,
      turn: 3,
      events_available: true,
    },
    {
      task_id: "task-wave3-sub1",
      session_id: "sess-harness-audit",
      parent_task_id: "task-wave3-main",
      goal: "[Subagent · read-only] 检索 stats.py 历史迁移兼容性",
      status: "done",
      model: "deepseek-chat",
      workspace: "D:\\Loom_agent\\loom",
      created_at: NOW - 414,
      started_at: NOW - 414,
      ended_at: NOW - 409,
      turn: 2,
      events_available: true,
    },
  ],
  "sess-solidworks-cad": [
    {
      task_id: "task-cad-flange",
      session_id: "sess-solidworks-cad",
      goal: "核验 flange_dn80.SLDPRT 螺栓孔节圆与外径公差",
      status: "done",
      model: "deepseek-chat",
      workspace: "D:\\CAD_Workspaces\\flange_v2",
      created_at: NOW - 3900,
      started_at: NOW - 3900,
      ended_at: NOW - 3882,
      turn: 1,
      events_available: true,
    },
  ],
};

const ARCH_SVG_PREVIEW = `<svg viewBox="0 0 640 220" xmlns="http://www.w3.org/2000/svg" style="width:100%;height:100%;background:#111114;font-family:Inter,system-ui,sans-serif">
  <defs>
    <linearGradient id="g1" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#E5A95E" stop-opacity="0.28"/>
      <stop offset="100%" stop-color="#5AC48B" stop-opacity="0.12"/>
    </linearGradient>
  </defs>
  <rect x="16" y="24" width="166" height="172" rx="12" fill="#18181D" stroke="#E5A95E" stroke-opacity="0.5"/>
  <text x="32" y="54" fill="#E5A95E" font-size="11" font-weight="600" letter-spacing="1.2">THIN KERNEL</text>
  <text x="32" y="80" fill="#F2EFE9" font-size="15" font-weight="600">Loop &amp; Steering</text>
  <text x="32" y="106" fill="#9A958B" font-size="11">• Mid-Run Steer Queue</text>
  <text x="32" y="128" fill="#9A958B" font-size="11">• Declarative Hooks</text>
  <text x="32" y="150" fill="#9A958B" font-size="11">• Layered LOOM.md</text>
  <text x="32" y="172" fill="#5AC48B" font-size="11">✓ 84.6% KV Cache Hit</text>

  <path d="M182 110 C216 110, 216 74, 248 74" stroke="#E5A95E" stroke-width="1.6" fill="none"/>
  <path d="M182 110 C216 110, 216 152, 248 152" stroke="#58B8CC" stroke-width="1.6" fill="none"/>

  <rect x="248" y="34" width="164" height="78" rx="10" fill="url(#g1)" stroke="#5AC48B" stroke-opacity="0.45"/>
  <text x="264" y="60" fill="#5AC48B" font-size="11" font-weight="600">PARALLEL READS</text>
  <text x="264" y="84" fill="#F2EFE9" font-size="13">read_file × 3 (14ms)</text>
  <text x="264" y="100" fill="#ABA59B" font-size="10">Atomic Multi-Hunk Edit</text>

  <rect x="248" y="122" width="164" height="74" rx="10" fill="#18181D" stroke="#58B8CC" stroke-opacity="0.45"/>
  <text x="264" y="148" fill="#58B8CC" font-size="11" font-weight="600">SUBAGENT SANDBOX</text>
  <text x="264" y="170" fill="#F2EFE9" font-size="13">Read-Only Whitelist</text>
  <text x="264" y="186" fill="#ABA59B" font-size="10">12 turns · 60k token cap</text>

  <path d="M412 74 C446 74, 446 110, 476 110" stroke="#5AC48B" stroke-width="1.5" fill="none"/>
  <path d="M412 156 C446 156, 446 110, 476 110" stroke="#58B8CC" stroke-width="1.5" fill="none"/>

  <rect x="476" y="58" width="148" height="104" rx="12" fill="#18181D" stroke="#F2EFE9" stroke-opacity="0.18"/>
  <text x="492" y="86" fill="#ABA59B" font-size="11" font-weight="600">TELEMETRY</text>
  <text x="492" y="114" fill="#F2EFE9" font-size="22" font-weight="600">1,022 / 1,022</text>
  <text x="492" y="138" fill="#5AC48B" font-size="11">Selfcheck Verified</text>
</svg>`;

export const DEMO_MESSAGES: Record<string, ChatMessage[]> = {
  "sess-harness-audit": [
    {
      message_id: 1,
      session_id: "sess-harness-audit",
      task_id: "task-wave3-main",
      role: "user",
      content: "收口 Wave 3 KV Cache 命中率观测与子代理隔离配额，并跑完回归测试。",
      created_at: NOW - 420,
    },
    {
      message_id: 2,
      session_id: "sess-harness-audit",
      task_id: "task-wave3-main",
      role: "user",
      kind: "steer",
      content: "顺便把子代理的配额上限做成显式常量，并附一张可视化的 Loom Harness 架构预览图。",
      created_at: NOW - 404,
    },
    {
      message_id: 3,
      session_id: "sess-harness-audit",
      task_id: "task-wave3-main",
      role: "assistant",
      content: `已完成 **Wave 3 收口升级**，KV Cache 观测与子代理隔离配额均已通过全量自检：

### 1. KV Cache 命中观测打通
- \`llm.usage\` 事件统一提取 \`cached_tokens\`、\`reasoning_tokens\` 与 \`first_token_ms\`，本任务 3 轮调用累计前缀缓存命中率达 **84.6%**（\`39.9k / 47.1k\` prompt tokens）。
- \`GET /api/stats\` 新增聚合字段 \`cached_tokens\` 与 \`cache_hit_rate\`，已在右侧 **计量 / 统计** 面板实时可视化。

### 2. 子代理只读隔离与显式硬配额
- 在 \`backend/agent/subtask.py\` 固化显式上限常量：\`SUBTASK_MAX_TURNS = 12\`、\`SUBTASK_MAX_TOKENS = 60_000\`。
- 只读模式下严格过滤写工具与 shell 执行权限，防止探索子代理越权改盘。

### 3. Loom Harness 架构即时预览（可切换代码 / 预览）
\`\`\`svg
${ARCH_SVG_PREVIEW}
\`\`\`

> 全量回归结果：\`selfcheck_subtask\` **45/45**、\`selfcheck_agent\` **977/977** 全部通过。`,
      created_at: NOW - 380,
    },
  ],
  "sess-solidworks-cad": [
    {
      message_id: 10,
      session_id: "sess-solidworks-cad",
      task_id: "task-cad-flange",
      role: "user",
      content: "通过 SolidWorks MCP 核验 `flange_dn80.SLDPRT` 的外径与螺栓孔节圆是否符合 HG/T 20592 PN16 标准。",
      created_at: NOW - 3900,
    },
    {
      message_id: 11,
      session_id: "sess-solidworks-cad",
      task_id: "task-cad-flange",
      role: "assistant",
      content: `已通过 \`mcp__solidworks__inspect_part\` 完成几何特征核验，关键参数全部满足 **HG/T 20592 DN80 PN16**：

| 特征项 | 实测值 | 标准要求 | 判定 |
| --- | --- | --- | --- |
| 法兰外径 D | \`200.0 mm\` | \`200 mm\` | 通过 |
| 螺栓孔中心圆 K | \`160.0 mm\` | \`160 mm\` | 通过 |
| 螺栓孔规格 | \`8 × Ø18 mm\` | \`8 × Ø18 mm\` | 通过 |`,
      created_at: NOW - 3882,
    },
  ],
};

export const DEMO_BRANCHES: Record<string, BranchNode[]> = {
  "sess-harness-audit": [
    {
      node_id: "br-root",
      session_id: "sess-harness-audit",
      task_id: "task-wave3-root",
      parent_node_id: null,
      parent_task_id: null,
      from_seq: null,
      label: "初始审计基线",
      summary: null,
      created_at: NOW - 1600,
    },
    {
      node_id: "br-exp-a",
      session_id: "sess-harness-audit",
      task_id: "task-wave3-alt",
      parent_node_id: "br-root",
      parent_task_id: "task-wave3-root",
      from_seq: 6,
      label: "方案 A：内存字典缓存",
      summary: "已放弃：进程重启后统计丢失，且无法按 workspace 维度聚合 30 天趋势，改为直接复用 SQLite stats 投影表。",
      created_at: NOW - 980,
    },
    {
      node_id: "br-main",
      session_id: "sess-harness-audit",
      task_id: "task-wave3-main",
      parent_node_id: "br-root",
      parent_task_id: "task-wave3-root",
      from_seq: 6,
      label: "方案 B：SQLite 投影 + 硬配额",
      summary: null,
      created_at: NOW - 420,
    },
  ],
};

export const DEMO_MCP: McpStatus = {
  enabled: true,
  servers: [
    { id: "solidworks", state: "connected", tools: ["inspect_part", "export_drawing", "rebuild_model"] },
    { id: "filesystem-docs", state: "connected", tools: ["search_specs", "read_datasheet"] },
  ],
  tools: [
    "mcp__solidworks__inspect_part",
    "mcp__solidworks__export_drawing",
    "mcp__solidworks__rebuild_model",
    "mcp__filesystem-docs__search_specs",
    "mcp__filesystem-docs__read_datasheet",
  ],
};

export const DEMO_HEALTH: HealthResponse = {
  ok: true,
  version: "2.4.0-wave3",
  phase: "atelier-showcase",
  provider: "deepseek",
  model: "deepseek-reasoner",
  main_vision: true,
  scheduler: { max_global: 4, running: 0, queued: 0, known_runtimes: 2 },
  mcp: DEMO_MCP,
  web_search: { enabled: true, available: true },
  skills: { enabled: true },
};

export const DEMO_LLM_SETTINGS: LlmSettings = {
  provider: "deepseek",
  base_url: "https://api.deepseek.com/v1",
  api_key_set: true,
  model: "deepseek-reasoner",
  preset_models: ["deepseek-reasoner", "deepseek-chat"],
  main_vision: true,
  context_window: 128000,
  is_default: false,
  presets: [
    {
      id: "deepseek",
      label: "DeepSeek",
      base_url: "https://api.deepseek.com/v1",
      default_model: "deepseek-reasoner",
      models: ["deepseek-reasoner", "deepseek-chat"],
      default_main_vision: false,
    },
    {
      id: "openai",
      label: "OpenAI",
      base_url: "https://api.openai.com/v1",
      default_model: "gpt-4.1",
      models: ["gpt-4.1", "o3-mini", "gpt-4o"],
      default_main_vision: true,
    },
    {
      id: "anthropic-compat",
      label: "OpenRouter / Gateway",
      base_url: "https://openrouter.ai/api/v1",
      default_model: "anthropic/claude-sonnet-4",
      models: ["anthropic/claude-sonnet-4", "google/gemini-2.5-pro"],
      default_main_vision: true,
    },
  ],
};

export const DEMO_SKILLS: SkillItem[] = [
  { name: "harness-audit", description: "按大厂 Coding Agent 标准审计当前仓库的循环、记忆与工具契约", source: "workspace" },
  { name: "solidworks-automation", description: "调用已验证的 SolidWorks 零件、孔槽、装配与出图复核流程", source: "global" },
  { name: "kv-cache-profile", description: "分析最近任务前缀缓存命中率与系统提示词稳定性", source: "workspace" },
  { name: "release-report", description: "按项目文档规范沉淀阶段性验收报告至 docs/ 目录", source: "workspace" },
];

export const DEMO_STATS: StatsResponse = {
  ok: true,
  range: { days: 14, since: NOW - 14 * 86400 },
  totals: {
    tasks: 64,
    done: 59,
    failed: 3,
    aborted: 2,
    success_rate: 59 / 64,
    prompt_tokens: 1_482_000,
    completion_tokens: 194_500,
    reasoning_tokens: 112_300,
    cached_tokens: 1_218_400,
    cache_hit_rate: 1_218_400 / 1_482_000,
    llm_calls: 248,
    tool_calls: 412,
    events: 2890,
    avg_turns: 3.9,
    avg_duration_s: 28.4,
    llm_ms: 912_000,
    tool_ms: 486_000,
    busy_ms: 1_398_000,
    wall_ms: 1_817_600,
    avg_llm_ms: 3677,
    avg_tool_ms: 1179,
    avg_first_token_ms: 312,
    llm_ratio: 0.65,
    tool_ratio: 0.35,
  },
  by_day: [
    { date: "12-13", tasks: 3, done: 3, failed: 0, aborted: 0, prompt_tokens: 68000, completion_tokens: 9200 },
    { date: "12-14", tasks: 5, done: 4, failed: 1, aborted: 0, prompt_tokens: 114000, completion_tokens: 14800 },
    { date: "12-15", tasks: 4, done: 4, failed: 0, aborted: 0, prompt_tokens: 89000, completion_tokens: 12100 },
    { date: "12-16", tasks: 6, done: 6, failed: 0, aborted: 0, prompt_tokens: 142000, completion_tokens: 18400 },
    { date: "12-17", tasks: 2, done: 2, failed: 0, aborted: 0, prompt_tokens: 41000, completion_tokens: 6300 },
    { date: "12-18", tasks: 7, done: 6, failed: 0, aborted: 1, prompt_tokens: 168000, completion_tokens: 21500 },
    { date: "12-19", tasks: 5, done: 5, failed: 0, aborted: 0, prompt_tokens: 122000, completion_tokens: 16200 },
    { date: "12-20", tasks: 4, done: 3, failed: 1, aborted: 0, prompt_tokens: 95000, completion_tokens: 11800 },
    { date: "12-21", tasks: 6, done: 6, failed: 0, aborted: 0, prompt_tokens: 138000, completion_tokens: 17900 },
    { date: "12-22", tasks: 5, done: 5, failed: 0, aborted: 0, prompt_tokens: 116000, completion_tokens: 15100 },
    { date: "12-23", tasks: 4, done: 3, failed: 0, aborted: 1, prompt_tokens: 88000, completion_tokens: 10900 },
    { date: "12-24", tasks: 5, done: 5, failed: 0, aborted: 0, prompt_tokens: 119000, completion_tokens: 16400 },
    { date: "12-25", tasks: 4, done: 3, failed: 1, aborted: 0, prompt_tokens: 94000, completion_tokens: 12000 },
    { date: "12-26", tasks: 4, done: 4, failed: 0, aborted: 0, prompt_tokens: 88000, completion_tokens: 11900 },
  ],
};
