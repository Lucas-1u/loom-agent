import type { ConnectionState, ViewMode } from "../types/chat";
import type { PermissionModeData, SessionMode } from "../types/events";
import type { TokenUsage } from "../features/session/store";
import type { LlmSettings } from "../services/api";
import { ViewSwitcher } from "./ViewSwitcher";

/** token 数的人类可读格式：≥1M 用 M，≥1000 用 k，否则原样 */
function fmtTokens(n: number): string {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M`;
  if (n >= 1000) return `${(n / 1000).toFixed(1)}k`;
  return String(n);
}

export function AppHeader({
  viewMode,
  onViewChange,
  model,
  llm,
  onOpenSettings,
  connection,
  demo,
  sessionMode,
  taskMode,
  usage,
}: {
  viewMode: ViewMode;
  onViewChange: (m: ViewMode) => void;
  /** 后端**当前**在用的模型（来自 /api/health，只读展示） */
  model: string;
  /** 运行时模型配置；null = 还没拉到 / 后端没启用 */
  llm: LlmSettings | null;
  /** 打开「模型配置」面板 */
  onOpenSettings: () => void;
  connection: ConnectionState;
  demo: boolean;
  sessionMode: SessionMode;
  /** 当前选中任务**实际**生效的模式（来自 permission.mode 事件）；null = 尚未收到 */
  taskMode: PermissionModeData | null;
  /** 当前任务的 token 累计（来自 llm.usage 事件）；null = 这个任务还没有用量数据 */
  usage: TokenUsage | null;
}) {
  // 真实模型可能为空（演示 / 未连接），此时不伪造一个模型名
  const active = (model || "").trim();
  const hasReal = active !== "" && active !== "—" && active !== "演示";
  return (
    <header className="flex h-14 shrink-0 items-center gap-4 border-b border-ink-700 bg-ink-900 px-4">
      {/* ---- 左：品牌 ---- */}
      <div className="flex shrink-0 items-center gap-2.5">
        <Logo />
        <div className="leading-tight">
          <div className="text-[15px] font-semibold tracking-wide text-slate-100">Loom</div>
          <div className="text-[10px] uppercase tracking-[0.14em] text-slate-500">
            Agent Runtime
          </div>
        </div>
      </div>

      {/* ---- 中：视图切换（居中）---- */}
      <div className="flex flex-1 justify-center">
        <ViewSwitcher mode={viewMode} onChange={onViewChange} />
      </div>

      {/* ---- 右：token / 权限模式 / 模型 / 状态 / 设置 ---- */}
      <div className="flex shrink-0 items-center gap-3">
        <UsageBadge usage={usage} />
        <PermissionBadge sessionMode={sessionMode} taskMode={taskMode} demo={demo} />
        <ModelBadge active={active} hasReal={hasReal} llm={llm} onOpen={onOpenSettings} />
        <StatusBadge demo={demo} connection={connection} />
        <button
          type="button"
          onClick={onOpenSettings}
          title="模型配置：供应商 / 地址 / API Key / 模型"
          aria-label="模型配置"
          className="rounded-md border border-ink-700 bg-ink-850 p-1.5 text-slate-400 transition-colors hover:border-ink-600 hover:text-slate-100"
        >
          <GearIcon />
        </button>
      </div>
    </header>
  );
}

/**
 * 模型徽标（右上角，2026-12-13 重做）
 *
 * ★ 上一版的教训（写在原注释里，这里保留结论）：
 *   原来是一个写死候选列表的 `<select>`，跟后端真正在跑的模型无关；
 *   `/api/health` 回 `spark-x2.6`，选项里却没有它 → 浏览器回落到第一项，
 *   界面永远显示"老模型"；而且 `onModelChange` 只改前端 state，后端
 *   scheduler 用的是启动时建好的 adapter —— **选了也不生效**。
 *
 * ★ 现在：它只**展示**（当前后端在用的模型），不假装能切。
 *   真正的切换在输入框右下角（`TaskComposer`）—— 那里选的是"下一个任务
 *   用哪个模型"，后端会真的按这个模型建 adapter。两处职责分开，就不会再
 *   出现"界面上切了、实际没变"的错觉。
 * ★ 没配 key 时给一个红点：这是"填了自己的 key 却没生效"最常见的现场。
 */
function ModelBadge({
  active,
  hasReal,
  llm,
  onOpen,
}: {
  active: string;
  hasReal: boolean;
  llm: LlmSettings | null;
  onOpen: () => void;
}) {
  const keyMissing = !!llm && !llm.api_key_set && !llm.presets.find((p) => p.id === llm.provider)?.key_optional;
  const label = hasReal ? active : active || "未连接";
  return (
    <button
      type="button"
      onClick={onOpen}
      title={
        llm
          ? `当前模型（后端配置）：${llm.provider} / ${llm.model}\n地址：${llm.base_url}\n点此修改供应商 / 地址 / API Key`
          : "点此配置供应商与 API Key"
      }
      className="flex max-w-[240px] items-center gap-1.5 rounded-md border border-ink-700 bg-ink-850 px-2 py-1 text-[12px] text-slate-200 transition-colors hover:border-ink-600"
    >
      <span className="hidden text-[11px] text-slate-500 xl:inline">模型</span>
      <span className="truncate font-mono">{label}</span>
      {keyMissing && (
        <span
          className="h-1.5 w-1.5 shrink-0 rounded-full bg-tone-red"
          title="还没有填写 API Key"
        />
      )}
    </button>
  );
}

function GearIcon() {
  return (
    <svg
      width="15"
      height="15"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <circle cx="12" cy="12" r="3" />
      <path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06A1.65 1.65 0 0 0 9 4.6a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z" />
    </svg>
  );
}

/**
 * 当前任务的 token 累计（对比表 #4）。
 *
 * ★ 只显示「入 / 出」两个数，详情放 title 里：
 *   顶部空间有限，而 reasoning、调用次数属于"想看才看"的信息。
 * ★ 拿不到数据时**不渲染**，绝不显示 0 ——
 *   端点不返回 usage 时，0 会被误读成"这个任务没花 token"，实际是"没有数据"。
 * ★ 窄屏（<sm）隐藏：小窗口顶部本来就挤，token 不是第一优先级。
 */
function UsageBadge({ usage }: { usage: TokenUsage | null }) {
  if (!usage) return null;

  const total = usage.prompt + usage.completion;
  const hitPct =
    usage.cached > 0 && usage.prompt > 0
      ? Math.min(100, Math.round((usage.cached / usage.prompt) * 100))
      : 0;
  const lines = [
    `模型调用 ${usage.calls} 次`,
    `输入 ${usage.prompt.toLocaleString()} tokens`,
    `输出 ${usage.completion.toLocaleString()} tokens`,
  ];
  if (usage.cached > 0) {
    lines.push(`KV 缓存命中 ${usage.cached.toLocaleString()} tokens（${hitPct}%）`);
  }
  if (usage.reasoning > 0) lines.push(`其中思考 ${usage.reasoning.toLocaleString()} tokens`);
  lines.push(`合计 ${total.toLocaleString()}`, "", "来自 provider 返回的 usage（精确值，不是字符估算）");

  return (
    <span
      title={lines.join("\n")}
      className="hidden items-center gap-1 rounded-md border border-ink-700 bg-ink-850 px-2 py-1 text-[11px] text-slate-500 sm:flex"
    >
      <span aria-hidden="true">∑</span>
      <span className="font-mono text-slate-200">{fmtTokens(usage.prompt)}</span>
      <span>入</span>
      <span className="text-slate-600">/</span>
      <span className="font-mono text-slate-200">{fmtTokens(usage.completion)}</span>
      <span>出</span>
      {usage.cached > 0 && (
        <span className="ml-1 rounded bg-tone-cyan/15 px-1 py-px font-mono text-[10px] text-tone-cyan">
          ⚡{hitPct}%
        </span>
      )}
    </span>
  );
}

/**
 * 权限模式徽章（步骤 7）
 *
 * ★ 为什么要同时显示"选择"和"实际"：
 *   选择是用户意图，实际是后端 `permission.mode` 事件报告的结果。
 *   两者不一致时（比如旧后端不认这个字段），必须让用户看得见 ——
 *   只显示选择值会造成"我以为在只读，其实能写"的错觉。
 *
 * ★ `enforced=false` 也要显式标出来：那是后端承认"模式已记录但没强制"。
 *   不显示就等于默许了这个缺口。
 */
const MODE_META: Record<SessionMode, { label: string; short: string; cls: string; tip: string }> = {
  "read-only": {
    label: "只读",
    short: "RO",
    cls: "border-tone-cyan/35 bg-tone-cyan/10 text-tone-cyan",
    tip: "只读：写/执行工具不会注册，模型只能看不能改",
  },
  "workspace-write": {
    label: "可写",
    short: "RW",
    cls: "border-tone-green/35 bg-tone-green/10 text-tone-green",
    tip: "工作区可写：可改工作区内文件并执行命令",
  },
  "full-access": {
    label: "完全访问",
    short: "FA",
    cls: "border-tone-red/35 bg-tone-red/10 text-tone-red",
    tip: "完全访问：不受沙箱写限制，可写宿主机任意位置",
  },
  desktop: {
    label: "桌面操控",
    short: "DT",
    cls: "border-tone-red/50 border-dashed bg-tone-red/15 text-tone-red",
    tip: "桌面操控：可截屏、移动鼠标、点击与输入，直接操作当前桌面",
  },
};

function PermissionBadge({
  sessionMode,
  taskMode,
  demo,
}: {
  sessionMode: SessionMode;
  taskMode: PermissionModeData | null;
  demo: boolean;
}) {
  if (demo) return null;                       // 演示模式没有真实权限语义
  const sel = MODE_META[sessionMode];
  const actual = taskMode?.mode ?? null;
  const mismatch = actual !== null && actual !== sessionMode;
  const notEnforced = taskMode !== null && taskMode.enforced === false;

  const tip = [
    `下一条任务：${sel.label}（${sessionMode}）`,
    actual ? `当前任务实际：${MODE_META[actual].label}（${actual}）` : "当前任务尚未报告模式",
    mismatch ? "⚠ 选择与实际不一致" : "",
    notEnforced ? "⚠ 后端报告该模式未强制生效" : "",
    sel.tip,
  ]
    .filter(Boolean)
    .join("\n");

  return (
    <span
      className={`flex items-center gap-1.5 rounded border px-1.5 py-0.5 text-[10px] font-semibold tracking-wider ${sel.cls}`}
      title={tip}
    >
      <span className="font-mono">{sel.short}</span>
      <span className="hidden lg:inline">{sel.label}</span>
      {(mismatch || notEnforced) && (
        <span className="text-tone-amber" aria-label="权限模式存在偏差">
          ⚠
        </span>
      )}
    </span>
  );
}

/**
 * 状态徽章
 *
 * ★ 两个状态不能混在一起显示：
 *     连接状态（有没有连上后端）
 *     任务状态（Agent 在不在跑）
 *   之前我把它们塞进同一个徽章，结果「任务在跑」时连接状态被盖掉，
 *   而演示模式下又永远显示"未连接"—— 看起来像出了故障。
 *
 * ★ 演示模式的语义不是"未连接"，而是"**不需要连接**"。
 *   所以这里显示「演示数据」而不是灰色的「未连接」。
 */
function StatusBadge({ demo, connection }: { demo: boolean; connection: ConnectionState }) {
  if (demo) {
    return (
      <span
        className="flex items-center gap-1.5 rounded border border-tone-amber/35 bg-tone-amber/10 px-1.5 py-0.5 text-[10px] font-semibold tracking-wider text-tone-amber"
        title="当前界面使用演示数据，没有连接后端。Phase 3 接入 HTTP + SSE 后这里会变成连接状态。"
      >
        <span className="h-1.5 w-1.5 rounded-full bg-tone-amber" />
        演示数据
      </span>
    );
  }

  const map: Record<ConnectionState, { label: string; dot: string; text: string; tip: string }> = {
    idle: {
      label: "未连接",
      dot: "bg-slate-600",
      text: "text-slate-500",
      tip: "还没有连接后端服务",
    },
    connecting: {
      label: "连接中",
      dot: "bg-tone-amber loom-blink",
      text: "text-tone-amber",
      tip: "正在连接后端",
    },
    connected: {
      label: "已连接",
      dot: "bg-tone-green",
      text: "text-tone-green",
      tip: "已连接后端，事件流正常",
    },
    error: {
      label: "连接失败",
      dot: "bg-tone-red",
      text: "text-tone-red",
      tip: "后端无响应，检查服务是否启动",
    },
  };
  const c = map[connection];

  return (
    <span className="flex items-center gap-1.5 text-[11px]" title={c.tip}>
      <span className={`h-1.5 w-1.5 rounded-full ${c.dot}`} />
      <span className={c.text}>{c.label}</span>
    </span>
  );
}

/** 织机意象：经纬交叉 */
function Logo() {
  return (
    <div className="flex h-8 w-8 items-center justify-center rounded-lg border border-ink-700 bg-gradient-to-br from-ink-800 to-ink-850">
      <svg width="18" height="18" viewBox="0 0 18 18" fill="none" aria-hidden="true">
        <path d="M3 6h12M3 12h12" stroke="#2dd4e8" strokeWidth="1.4" strokeLinecap="round" />
        <path d="M6 3v12M12 3v12" stroke="#5b9dff" strokeWidth="1.4" strokeLinecap="round" opacity="0.75" />
      </svg>
    </div>
  );
}
