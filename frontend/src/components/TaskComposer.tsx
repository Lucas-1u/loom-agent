import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { SessionMode } from "../types/events";
import type { LlmSettings, SkillItem } from "../services/api";
import {
  applySlashSkill,
  detectSlashQuery,
  extractSelectedSkills,
  filterSkills,
  removeSelectedSkill,
} from "../features/composer/slashSkills";

/**
 * 权限模式选项（步骤 7）
 *
 * ★ 文案必须如实：`full-access` 是真的可以写宿主机任意位置，
 *   不能写成"高级模式"这类模糊说法 —— 用户要能一眼看出风险。
 */
const MODE_OPTIONS: Array<{ value: SessionMode; label: string; tip: string }> = [
  {
    value: "read-only",
    label: "只读",
    tip: "只注册只读工具：模型看得到文件，但改不了、也执行不了命令",
  },
  {
    value: "workspace-write",
    label: "可写",
    tip: "可修改工作区内文件并执行命令（默认）",
  },
  {
    value: "full-access",
    label: "完全访问",
    tip: "不受工作区写限制，可写宿主机任意位置 —— 仅在明确需要时使用",
  },
  {
    value: "desktop",
    label: "桌面操控",
    // ★ 如实描述：这是唯一一种会**真的动鼠标键盘**的模式，风险与前三档不是量级差别
    tip: "完整权限 + 桌面工具：Agent 能截屏、移动鼠标、点击和输入，直接操作你当前的桌面",
  },
];

/**
 * 底部任务输入框（两种视图共用，位置固定）
 *
 * ★ 它不直接调后端 —— 只调 `onSubmit(goal)`。
 *   Phase 2 里父组件把它接到"往 store 里塞一条演示消息"，
 *   Phase 3 换成 `POST /api/tasks`，这里不用改。
 */
export function TaskComposer({
  onSubmit,
  onSteer,
  onStop,
  running,
  steering = false,
  disabled,
  hint,
  mode,
  onModeChange,
  webSearch,
  onWebSearchChange,
  webSearchReady = true,
  taskModel = "",
  onTaskModelChange,
  llm = null,
  onOpenSettings,
  skills = [],
}: {
  onSubmit: (goal: string) => void;
  /** Wave 2：任务运行中实时插话纠偏；返回 true 表示后端已接受并清空输入框 */
  onSteer?: (message: string) => Promise<boolean> | boolean;
  onStop: () => void;
  running: boolean;
  steering?: boolean;
  disabled?: boolean;
  hint?: string;
  mode: SessionMode;
  onModeChange: (m: SessionMode) => void;
  /** 对比表 #21：下一条任务是否允许联网搜索 */
  webSearch: boolean;
  onWebSearchChange: (enabled: boolean) => void;
  /** 后端是否具备搜索能力（false = 没配密钥，开关禁用） */
  webSearchReady?: boolean;
  /** 下一条任务用哪个模型；空串 = 用后端当前配置的默认模型 */
  taskModel?: string;
  onTaskModelChange?: (m: string) => void;
  /** 运行时模型配置（候选模型列表来自它）；null = 未启用/未拉到 */
  llm?: LlmSettings | null;
  /** 打开「模型配置」面板（还没填 key 时的快捷入口） */
  onOpenSettings?: () => void;
  /** 当前工作区可用技能列表（用于 `/` 斜杠菜单） */
  skills?: SkillItem[];
}) {
  const [text, setText] = useState("");
  const [cursorPos, setCursorPos] = useState(0);
  const [slashDismissed, setSlashDismissed] = useState(false);
  const [slashIndex, setSlashIndex] = useState(0);
  const ref = useRef<HTMLTextAreaElement>(null);

  // 自适应高度：3 行起步，最多 8 行
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    el.style.height = "auto";
    const line = 22;
    const max = line * 8;
    el.style.height = `${Math.min(el.scrollHeight, max)}px`;
  }, [text]);

  const isSteerMode = running && Boolean(onSteer);

  const slashMatch = useMemo(
    () => (disabled || isSteerMode ? null : detectSlashQuery(text, cursorPos)),
    [text, cursorPos, disabled, isSteerMode],
  );
  const slashCandidates = useMemo(
    () => (slashMatch ? filterSkills(skills, slashMatch.query) : []),
    [skills, slashMatch],
  );
  const slashOpen = Boolean(slashMatch && !slashDismissed && skills.length > 0);
  const selectedSkills = useMemo(() => extractSelectedSkills(text, skills), [text, skills]);

  useEffect(() => {
    setSlashIndex(0);
  }, [slashMatch?.start, slashMatch?.query]);

  const pickSlashSkill = useCallback(
    (skillName: string) => {
      if (!slashMatch) return;
      const { nextText, nextCursor } = applySlashSkill(
        text,
        slashMatch.start,
        slashMatch.end,
        skillName,
      );
      setText(nextText);
      setCursorPos(nextCursor);
      setSlashDismissed(false);
      requestAnimationFrame(() => {
        const el = ref.current;
        if (el) {
          el.focus();
          el.setSelectionRange(nextCursor, nextCursor);
        }
      });
    },
    [slashMatch, text],
  );

  const openSlashMenu = useCallback(() => {
    if (disabled) return;
    const el = ref.current;
    const pos = el?.selectionStart ?? text.length;
    const before = text.slice(0, pos);
    const after = text.slice(pos);
    const needLeadSpace = before.length > 0 && !/\s$/.test(before);
    const inserted = `${needLeadSpace ? " " : ""}/`;
    const nextText = before + inserted + after;
    const nextCursor = before.length + inserted.length;
    setText(nextText);
    setCursorPos(nextCursor);
    setSlashDismissed(false);
    requestAnimationFrame(() => {
      if (ref.current) {
        ref.current.focus();
        ref.current.setSelectionRange(nextCursor, nextCursor);
      }
    });
  }, [disabled, text]);

  const canSend =
    text.trim().length > 0 && !disabled && (isSteerMode ? !steering : !running);

  const submit = useCallback(async () => {
    const goal = text.trim();
    if (!goal || disabled) return;
    if (isSteerMode && onSteer) {
      if (steering) return;
      const accepted = await onSteer(goal);
      if (accepted) {
        setText("");
        setCursorPos(0);
        setSlashDismissed(false);
      }
      return;
    }
    if (running) return;
    onSubmit(goal);
    setText("");
    setCursorPos(0);
    setSlashDismissed(false);
  }, [text, running, disabled, isSteerMode, onSteer, steering, onSubmit]);

  function onKeyDown(e: React.KeyboardEvent<HTMLTextAreaElement>) {
    // Ctrl/Cmd + Enter 发送或运行中插话（即便菜单展开也优先发送）
    if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
      e.preventDefault();
      void submit();
      return;
    }

    if (slashOpen) {
      if (e.key === "Escape") {
        e.preventDefault();
        setSlashDismissed(true);
        return;
      }
      if (slashCandidates.length > 0) {
        if (e.key === "ArrowDown") {
          e.preventDefault();
          setSlashIndex((i) => (i + 1) % slashCandidates.length);
          return;
        }
        if (e.key === "ArrowUp") {
          e.preventDefault();
          setSlashIndex((i) => (i - 1 + slashCandidates.length) % slashCandidates.length);
          return;
        }
        if (e.key === "Enter" || e.key === "Tab") {
          e.preventDefault();
          const chosen = slashCandidates[Math.min(slashIndex, slashCandidates.length - 1)];
          if (chosen) pickSlashSkill(chosen.name);
          return;
        }
      }
    }
  }

  return (
    <div className="shrink-0 border-t border-ink-700 bg-ink-900 px-4 py-3">
      <div className="relative mx-auto max-w-[980px]">
        {slashOpen && (
          <div
            role="listbox"
            aria-label="选择技能"
            className="absolute bottom-full left-0 right-0 z-30 mb-1.5 overflow-hidden rounded-lg border border-ink-600 bg-ink-900 shadow-2xl"
          >
            <div className="flex items-center justify-between border-b border-ink-700/80 bg-ink-850 px-3 py-1.5 text-[10.5px] text-slate-400">
              <span>
                斜杠技能 · 选择后将作为首轮必用流程预载入
                {slashMatch?.query ? `（筛选：${slashMatch.query}）` : ""}
              </span>
              <span className="text-slate-500">↑↓ 选择 · Enter/Tab 插入 · Esc 关闭</span>
            </div>
            {slashCandidates.length === 0 ? (
              <div className="px-3 py-2.5 text-[12px] text-slate-500">
                没有匹配 “{slashMatch?.query}” 的技能
              </div>
            ) : (
              <div className="max-h-60 overflow-y-auto py-1">
                {slashCandidates.map((s, idx) => {
                  const active = idx === slashIndex;
                  return (
                    <button
                      key={s.name}
                      type="button"
                      role="option"
                      aria-selected={active}
                      onMouseDown={(ev) => {
                        ev.preventDefault();
                        pickSlashSkill(s.name);
                      }}
                      onMouseEnter={() => setSlashIndex(idx)}
                      className={[
                        "flex w-full items-start justify-between gap-3 px-3 py-2 text-left transition-colors",
                        active ? "bg-tone-cyan/15 text-slate-100" : "text-slate-300 hover:bg-ink-800",
                      ].join(" ")}
                    >
                      <div className="min-w-0 flex-1">
                        <div className="flex items-center gap-2">
                          <span className="font-mono text-[12px] font-semibold text-tone-cyan">
                            /{s.name}
                          </span>
                          {s.source && (
                            <span className="rounded border border-ink-600 bg-ink-800 px-1.5 py-0.5 text-[10px] text-slate-400">
                              {s.source}
                            </span>
                          )}
                        </div>
                        <p className="mt-0.5 line-clamp-1 text-[11px] text-slate-400">
                          {s.description}
                        </p>
                      </div>
                    </button>
                  );
                })}
              </div>
            )}
          </div>
        )}

        <div
          className={[
            "rounded-lg border bg-ink-850 transition-colors",
            running ? "border-tone-amber/30" : "border-ink-600 focus-within:border-tone-cyan/40",
          ].join(" ")}
        >
          {selectedSkills.length > 0 && (
            <div className="flex flex-wrap items-center gap-1.5 border-b border-ink-700/60 px-3 pt-2 pb-1.5">
              <span className="text-[10.5px] text-slate-500">已选技能</span>
              {selectedSkills.map((s) => (
                <span
                  key={s.name}
                  className="inline-flex items-center gap-1 rounded border border-tone-cyan/40 bg-tone-cyan/15 px-2 py-0.5 font-mono text-[11px] text-tone-cyan"
                  title={s.description}
                >
                  /{s.name}
                  <button
                    type="button"
                    aria-label={`移除技能 ${s.name}`}
                    onClick={() => {
                      const next = removeSelectedSkill(text, s.name);
                      setText(next);
                      setCursorPos(next.length);
                      requestAnimationFrame(() => ref.current?.focus());
                    }}
                    className="ml-0.5 text-tone-cyan/80 hover:text-slate-100"
                  >
                    ×
                  </button>
                </span>
              ))}
            </div>
          )}

          <textarea
            ref={ref}
            value={text}
            onChange={(e) => {
              setText(e.target.value);
              setCursorPos(e.target.selectionStart ?? e.target.value.length);
              setSlashDismissed(false);
            }}
            onClick={(e) => setCursorPos(e.currentTarget.selectionStart ?? 0)}
            onKeyUp={(e) => setCursorPos(e.currentTarget.selectionStart ?? 0)}
            onSelect={(e) => setCursorPos(e.currentTarget.selectionStart ?? 0)}
            onKeyDown={onKeyDown}
            disabled={disabled}
            rows={3}
            placeholder={
              isSteerMode
                ? "任务执行中 · 直接输入补充指令或纠偏（Ctrl+Enter 实时插话，无需停止任务）"
                : running
                  ? "任务执行中…… 可以先想好下一条要问什么"
                  : "输入任务，或输入 / 选择技能（如 /solidworks-automation）"
            }
            className="selectable block w-full resize-none bg-transparent px-3.5 py-2.5 text-[13px] leading-[1.6] text-slate-100 outline-none placeholder:text-slate-600 disabled:cursor-not-allowed"
            style={{ minHeight: "66px" }}
          />

          <div className="flex items-center justify-between gap-2 border-t border-ink-700/70 px-3 py-2">
            <div className="flex flex-wrap items-center gap-3 text-[10.5px] text-slate-600">
              {/* 步骤 7：权限模式切换入口（只影响下一条任务） */}
              <div className="flex items-center gap-1" role="group" aria-label="权限模式">
                {MODE_OPTIONS.map((opt) => {
                  const active = opt.value === mode;
                  const activeCls =
                    opt.value === "desktop"
                      ? // 最高风险档用红底 + 虚线边框，和 full-access 做视觉区分：
                        // 前者动的是"你的桌面"，不只是文件
                        "border-tone-red/60 border-dashed bg-tone-red/20 text-tone-red"
                      : opt.value === "full-access"
                        ? "border-tone-red/45 bg-tone-red/15 text-tone-red"
                        : opt.value === "read-only"
                          ? "border-tone-cyan/45 bg-tone-cyan/15 text-tone-cyan"
                          : "border-tone-green/45 bg-tone-green/15 text-tone-green";
                  return (
                    <button
                      key={opt.value}
                      type="button"
                      onClick={() => onModeChange(opt.value)}
                      disabled={disabled}
                      aria-pressed={active}
                      title={opt.tip}
                      className={[
                        "rounded border px-1.5 py-0.5 text-[10.5px] transition-colors",
                        active
                          ? activeCls
                          : "border-ink-600 bg-ink-800 text-slate-500 hover:border-ink-500 hover:text-slate-300",
                        disabled ? "cursor-not-allowed opacity-60" : "",
                      ].join(" ")}
                    >
                      {opt.label}
                    </button>
                  );
                })}
              </div>

              {/*
                对比表 #21：联网搜索开关。
                ★ 默认关闭；关闭时后端注册表里根本没有 web_search 工具 ——
                  模型看不到、也调不到，不存在"提示词劝它别搜"这种软约束。
              */}
              <button
                type="button"
                role="switch"
                aria-checked={webSearch && webSearchReady}
                aria-label="联网搜索"
                aria-disabled={!webSearchReady}
                onClick={() => onWebSearchChange(!webSearch)}
                disabled={disabled || !webSearchReady}
                title={
                  !webSearchReady
                    ? "后端未配置搜索密钥（DEEPSEEK_API_KEY）—— 本次部署无法联网，工具未注册"
                    : webSearch
                      ? "已开启：本任务可调用 web_search 联网查文档 / API / 报错（只读，不落盘）"
                      : "已关闭：模型看不到 web_search 工具，只能查本地资料与项目知识库"
                }
                className={[
                  "flex items-center gap-1.5 rounded border px-1.5 py-0.5 text-[10.5px] transition-colors",
                  !webSearchReady
                    ? "cursor-not-allowed border-ink-600 bg-ink-800 text-slate-600"
                    : webSearch
                      ? "border-tone-cyan/45 bg-tone-cyan/15 text-tone-cyan"
                      : "border-ink-600 bg-ink-800 text-slate-500 hover:border-ink-500 hover:text-slate-300",
                  disabled && webSearchReady ? "cursor-not-allowed opacity-60" : "",
                ].join(" ")}
              >
                <span
                  className={[
                    "h-1.5 w-1.5 rounded-full",
                    webSearch && webSearchReady ? "bg-tone-cyan" : "bg-slate-600",
                  ].join(" ")}
                />
                联网搜索
                {!webSearchReady && <span className="text-slate-600">（未配置）</span>}
              </button>

              {skills.length > 0 && (
                <button
                  type="button"
                  onClick={openSlashMenu}
                  disabled={disabled}
                  title={`点击或输入 / 选择技能（当前可用 ${skills.length} 个）`}
                  className={[
                    "rounded border border-ink-600 bg-ink-800 px-1.5 py-0.5 font-mono text-[10.5px] text-slate-400 transition-colors hover:border-tone-cyan/45 hover:text-tone-cyan",
                    disabled ? "cursor-not-allowed opacity-60" : "",
                  ].join(" ")}
                >
                  / 技能 ({skills.length})
                </button>
              )}

              <span>
                <kbd className="rounded border border-ink-600 bg-ink-800 px-1 py-0.5 font-mono text-[10px]">
                  Ctrl
                </kbd>
                {" + "}
                <kbd className="rounded border border-ink-600 bg-ink-800 px-1 py-0.5 font-mono text-[10px]">
                  Enter
                </kbd>{" "}
                {isSteerMode ? "插话" : "发送"}
              </span>
              {hint && <span className="text-slate-500">{hint}</span>}
            </div>

            <div className="flex items-center gap-2">
              {running && (
                <button
                  type="button"
                  onClick={onStop}
                  className="flex items-center gap-1.5 rounded-md border border-tone-red/35 bg-tone-red/10 px-2.5 py-1 text-[12px] text-tone-red transition-colors hover:bg-tone-red/20"
                >
                  <span className="h-2 w-2 rounded-[1px] bg-tone-red" />
                  停止
                </button>
              )}

              {/*
                模型选择（2026-12-13）：输入框右下角。
                ★ 语义与左侧的「权限模式 / 联网搜索」一致 —— 改的是**下一条**任务。
                  正在跑的任务不会换脑子（它启动时已经拿了自己的 adapter）。
                ★ 这里是唯一"能真的切模型"的地方：选中的值会随 createTask 发给后端，
                  后端按它建 adapter（scheduler._adapter_for）。
              */}
              <ModelPicker
                value={taskModel}
                llm={llm}
                disabled={disabled}
                onOpenSettings={onOpenSettings}
                onChange={onTaskModelChange}
              />

              <button
                type="button"
                onClick={() => void submit()}
                disabled={!canSend}
                title={
                  isSteerMode
                    ? "不停止当前任务，将这条补充指令注入下一步上下文（Ctrl+Enter）"
                    : "发送新任务（Ctrl+Enter）"
                }
                className={[
                  "rounded-md px-3.5 py-1 text-[12px] font-medium transition-colors",
                  !canSend
                    ? "cursor-not-allowed bg-ink-700 text-slate-500"
                    : isSteerMode
                      ? "bg-tone-amber/90 text-ink-950 hover:bg-tone-amber"
                      : "bg-tone-blue/85 text-ink-950 hover:bg-tone-blue",
                ].join(" ")}
              >
                {isSteerMode ? (steering ? "插话中…" : "↳ 插话") : "发送"}
              </button>
            </div>
          </div>
        </div>

        <p className="mt-1.5 text-center text-[10px] text-slate-600">
          审批已移除：模型会直接执行已注册的工具 · 边界由会话模式与沙箱决定，前端无法绕过
        </p>
      </div>
    </div>
  );
}

/**
 * 模型选择器（输入框右下角，2026-12-13）
 *
 * ★ 只列**后端当前供应商**的候选模型 —— 不做跨供应商切换。
 *   理由：跨供应商意味着同时换 base_url 和 key，那属于"配置"，不该藏在
 *   一个下拉里顺手点掉（右上角齿轮才是干这个的地方）。这里只解决
 *   "同一个网关下有 magpie 的 8 个模型，我想换一个跑"这种高频需求。
 *
 * ★ 空值 = 「默认（跟随配置）」：用户没选过时，模型由后端 .env / 面板决定。
 *   不预填具体模型名，否则改了面板配置后这里会显示一个过期的名字。
 */
function ModelPicker({
  value,
  llm,
  disabled,
  onChange,
  onOpenSettings,
}: {
  value: string;
  llm: LlmSettings | null;
  disabled?: boolean;
  onChange?: (m: string) => void;
  onOpenSettings?: () => void;
}) {
  if (!llm || !onChange) {
    // 后端没启用运行时配置（501）或还没拉到：不显示一个假的开关
    return null;
  }

  const options = Array.from(new Set([llm.model, ...(llm.preset_models ?? [])])).filter(Boolean);
  // 用户选的模型可能因为改了配置而失效 —— 这时显示"默认"，别显示幽灵值
  const current = value && options.includes(value) ? value : "";

  return (
    <div className="flex items-center gap-1">
      <select
        value={current}
        onChange={(e) => onChange(e.target.value)}
        disabled={disabled}
        title={
          current
            ? `下一个任务使用 ${current}\n（正在跑的任务不受影响）`
            : `下一个任务使用配置里的默认模型：${llm.model}`
        }
        className="max-w-[220px] cursor-pointer truncate rounded-md border border-ink-700 bg-ink-800 px-1.5 py-1 text-[11px] text-slate-300 outline-none transition-colors hover:border-ink-600 focus:border-tone-cyan/50 disabled:cursor-not-allowed disabled:opacity-60"
      >
        <option value="">默认（{llm.model}）</option>
        {options.map((m) => (
          <option key={m} value={m}>
            {m}
          </option>
        ))}
      </select>
      {!llm.api_key_set &&
        !llm.presets.find((p) => p.id === llm.provider)?.key_optional && (
          <button
            type="button"
            onClick={onOpenSettings}
            title="还没有填写 API Key，点此配置"
            className="rounded border border-tone-amber/40 bg-tone-amber/10 px-1.5 py-1 text-[10px] text-tone-amber transition-colors hover:bg-tone-amber/20"
          >
            填 Key
          </button>
        )}
    </div>
  );
}
