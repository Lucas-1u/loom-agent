import {
  ArrowUp,
  CornerDownRight,
  Globe,
  Monitor,
  Shield,
  ShieldAlert,
  Sparkles,
  Square,
  Wrench,
} from "lucide-react";
import { useMemo, useRef, useState, type KeyboardEvent } from "react";
import { useActiveSessionBundle, useAtelier } from "../store/useAtelierStore";
import type { PermissionMode } from "../types/protocol";

interface AppleComposerProps {
  draft: string;
  setDraft: (v: string) => void;
}

const MODES: Array<{ id: PermissionMode; label: string; short: string; icon: typeof Shield }> = [
  { id: "read-only", label: "只读探索", short: "Read", icon: Shield },
  { id: "workspace-write", label: "工作区写入", short: "Write", icon: Wrench },
  { id: "full-access", label: "完全权限", short: "Full", icon: ShieldAlert },
  { id: "desktop", label: "桌面操控", short: "Desktop", icon: Monitor },
];

export function AppleComposer({ draft, setDraft }: AppleComposerProps) {
  const { state, sendGoal, sendSteer, cancelTask, setComposerPref } = useAtelier();
  const { activeRunningTask } = useActiveSessionBundle();
  const [sending, setSending] = useState(false);
  const [skillIdx, setSkillIdx] = useState(0);
  const textareaRef = useRef<HTMLTextAreaElement>(null);

  const isRunning = Boolean(activeRunningTask);

  const slashQuery = useMemo(() => {
    const m = /^\/([a-zA-Z0-9_-]*)$/.exec(draft.trimStart());
    return m ? m[1].toLowerCase() : null;
  }, [draft]);

  const matchedSkills = useMemo(() => {
    if (slashQuery === null) return [];
    return state.skills.filter(
      (s) => s.name.toLowerCase().includes(slashQuery) || s.description.toLowerCase().includes(slashQuery),
    );
  }, [slashQuery, state.skills]);

  const modelChoices = useMemo(() => {
    const set = new Set<string>();
    if (state.selectedModel) set.add(state.selectedModel);
    if (state.llmSettings?.model) set.add(state.llmSettings.model);
    for (const m of state.llmSettings?.preset_models ?? []) set.add(m);
    for (const p of state.llmSettings?.presets ?? []) {
      for (const m of p.models) set.add(m);
    }
    return [...set];
  }, [state.selectedModel, state.llmSettings]);

  const applySkill = (name: string) => {
    setDraft(`/${name} `);
    setSkillIdx(0);
    textareaRef.current?.focus();
  };

  const handleSubmit = async () => {
    const trimmed = draft.trim();
    if (!trimmed || sending) return;
    setSending(true);
    try {
      const ok = isRunning && activeRunningTask ? await sendSteer(activeRunningTask.task_id, trimmed) : await sendGoal(trimmed);
      if (ok) setDraft("");
    } finally {
      setSending(false);
    }
  };

  const onKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (matchedSkills.length > 0) {
      if (e.key === "ArrowDown") {
        e.preventDefault();
        setSkillIdx((i) => (i + 1) % matchedSkills.length);
        return;
      }
      if (e.key === "ArrowUp") {
        e.preventDefault();
        setSkillIdx((i) => (i - 1 + matchedSkills.length) % matchedSkills.length);
        return;
      }
      if (e.key === "Tab" || (e.key === "Enter" && !e.shiftKey && !e.ctrlKey && !e.metaKey)) {
        e.preventDefault();
        const chosen = matchedSkills[skillIdx % matchedSkills.length];
        if (chosen) applySkill(chosen.name);
        return;
      }
    }
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey || (!e.shiftKey && !e.nativeEvent.isComposing))) {
      e.preventDefault();
      void handleSubmit();
    }
  };

  return (
    <div className="pointer-events-none fixed sm:absolute inset-x-0 bottom-0 px-5 sm:px-8 pt-6">
      <div
        className="pointer-events-none absolute inset-x-0 bottom-0 h-5"
        style={{ background: "var(--bg-canvas)" }}
      />
      <div className="pointer-events-auto relative mx-auto w-full max-w-[800px] mb-5">
        {matchedSkills.length > 0 && (
          <div
            className="absolute bottom-full left-0 right-0 mb-2 overflow-hidden rounded-[18px] border p-1.5 apple-composer-glass"
            style={{ borderColor: "var(--border-strong)" }}
          >
            <div className="px-3 py-1 text-[11px] font-semibold" style={{ color: "var(--ink-muted)" }}>
              工作区技能（Skills）
            </div>
            {matchedSkills.slice(0, 6).map((sk, idx) => (
              <button
                key={sk.name}
                type="button"
                onClick={() => applySkill(sk.name)}
                className="w-full flex items-center justify-between gap-3 rounded-[11px] px-3 py-2 text-left text-[13px] cursor-pointer"
                style={{ background: idx === skillIdx % matchedSkills.length ? "var(--accent-soft)" : "transparent" }}
              >
                <div className="flex items-center gap-2 min-w-0">
                  <Sparkles size={12} style={{ color: "var(--accent)" }} />
                  <span className="font-mono-tabular font-semibold" style={{ color: "var(--ink-primary)" }}>
                    /{sk.name}
                  </span>
                  <span className="truncate" style={{ color: "var(--ink-secondary)" }}>
                    {sk.description}
                  </span>
                </div>
                {sk.source && (
                  <span className="font-mono-tabular text-[11px] shrink-0" style={{ color: "var(--ink-muted)" }}>
                    {sk.source}
                  </span>
                )}
              </button>
            ))}
          </div>
        )}

        <div
          className="rounded-[18px] overflow-hidden apple-composer-glass transition-colors"
          style={{
            border: isRunning ? "2px solid var(--accent-focus)" : "1px solid var(--border-strong)",
          }}
        >
          {isRunning && (
            <div
              className="flex items-center justify-between px-4 py-1.5 text-[12px] border-b"
              style={{ background: "var(--accent-soft)", borderColor: "var(--border-hairline)", color: "var(--accent)" }}
            >
              <span className="inline-flex items-center gap-2 font-semibold">
                <span className="h-2 w-2 rounded-full animate-apple-pulse" style={{ background: "var(--accent)" }} />
                Mid-Run Steering 已就绪 · 任务运行中可直接插话纠偏
              </span>
              <span className="font-mono-tabular text-[11px]">下一步注入</span>
            </div>
          )}

          <div className="px-4 pt-3 pb-2">
            <textarea
              ref={textareaRef}
              rows={2}
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              onKeyDown={onKeyDown}
              placeholder={
                isRunning
                  ? "输入运行中纠偏指令，例如：先别改配置，优先跑完回归单测…"
                  : "输入工程目标，或键入 / 唤起工作区技能…"
              }
              className="w-full resize-none bg-transparent text-[15px] font-normal leading-[1.48] outline-none placeholder:text-[var(--ink-muted)]"
              style={{ color: "var(--ink-primary)", maxHeight: 164 }}
            />
          </div>

          <div className="flex flex-wrap items-center justify-between gap-2 px-3 pb-2.5 pt-1">
            <div className="flex flex-wrap items-center gap-1.5">
              {/* macOS Segmented Mode Pill */}
              <div
                className="inline-flex items-center rounded-full p-0.5 border"
                style={{ background: "var(--bg-rail)", borderColor: "var(--border-hairline)" }}
              >
                {MODES.map((m) => {
                  const Icon = m.icon;
                  const active = state.mode === m.id;
                  return (
                    <button
                      key={m.id}
                      type="button"
                      title={m.label}
                      onClick={() => setComposerPref({ mode: m.id })}
                      className="inline-flex items-center gap-1 rounded-full px-2.5 py-1 text-[11.5px] cursor-pointer apple-press"
                      style={{
                        background: active ? "var(--bg-surface)" : "transparent",
                        color: active ? "var(--accent)" : "var(--ink-muted)",
                        fontWeight: active ? 600 : 400,
                      }}
                    >
                      <Icon size={11} />
                      <span className="hidden md:inline">{m.short}</span>
                    </button>
                  );
                })}
              </div>

              <button
                type="button"
                onClick={() => setComposerPref({ webSearch: !state.webSearch })}
                className="inline-flex items-center gap-1 rounded-full border px-2.5 py-1 text-[11.5px] cursor-pointer apple-press"
                style={{
                  background: state.webSearch ? "var(--accent-soft)" : "var(--bg-surface)",
                  borderColor: state.webSearch ? "var(--accent-focus)" : "var(--border-hairline)",
                  color: state.webSearch ? "var(--accent)" : "var(--ink-muted)",
                  fontWeight: state.webSearch ? 600 : 400,
                }}
              >
                <Globe size={11} />
                联网
              </button>

              {modelChoices.length > 0 && (
                <select
                  aria-label="选择模型"
                  value={state.selectedModel || modelChoices[0]}
                  onChange={(e) => setComposerPref({ selectedModel: e.target.value })}
                  className="rounded-full border px-2.5 py-1 text-[11.5px] font-mono-tabular outline-none cursor-pointer"
                  style={{
                    background: "var(--bg-surface)",
                    borderColor: "var(--border-hairline)",
                    color: "var(--ink-secondary)",
                  }}
                >
                  {modelChoices.map((m) => (
                    <option key={m} value={m} style={{ background: "var(--bg-surface)", color: "var(--ink-primary)" }}>
                      {m}
                    </option>
                  ))}
                </select>
              )}
            </div>

            <div className="flex items-center gap-2">
              {isRunning && activeRunningTask && (
                <button
                  type="button"
                  onClick={() => void cancelTask(activeRunningTask.task_id)}
                  className="inline-flex items-center gap-1.5 rounded-[8px] px-3 py-1.5 text-[12.5px] font-normal cursor-pointer apple-press"
                  style={{ background: "var(--ink-primary)", color: "var(--bg-canvas)" }}
                >
                  <Square size={10} fill="currentColor" />
                  停止
                </button>
              )}

              <button
                type="button"
                disabled={!draft.trim() || sending}
                onClick={() => void handleSubmit()}
                className="inline-flex items-center gap-1.5 rounded-full px-4 py-1.5 text-[13px] font-normal cursor-pointer apple-press disabled:opacity-35 disabled:cursor-not-allowed"
                style={{ background: "var(--accent)", color: "#ffffff" }}
              >
                {isRunning ? <CornerDownRight size={13} /> : <ArrowUp size={13} />}
                <span>{isRunning ? "插话" : "发送"}</span>
              </button>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
