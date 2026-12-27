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

interface FloatingComposerProps {
  draft: string;
  setDraft: (v: string) => void;
}

const MODE_META: Array<{ id: PermissionMode; label: string; short: string; icon: typeof Shield }> = [
  { id: "read-only", label: "只读探索", short: "Read", icon: Shield },
  { id: "workspace-write", label: "工作区写入", short: "Write", icon: Wrench },
  { id: "full-access", label: "完全权限", short: "Full", icon: ShieldAlert },
  { id: "desktop", label: "桌面操控", short: "Desktop", icon: Monitor },
];

export function FloatingComposer({ draft, setDraft }: FloatingComposerProps) {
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
    <div className="pointer-events-none fixed sm:absolute inset-x-0 bottom-0 px-4 sm:px-8 pb-5 pt-8 bg-gradient-to-t from-[var(--bg-canvas)] via-[var(--bg-canvas)]/90 to-transparent">
      <div className="pointer-events-auto relative mx-auto w-full max-w-[820px]">
        {matchedSkills.length > 0 && (
          <div
            className="absolute bottom-full left-0 right-0 mb-2 overflow-hidden rounded-xl border p-1.5 animate-fade-up"
            style={{ background: "var(--bg-surface)", borderColor: "var(--border-strong)", boxShadow: "var(--shadow-modal)" }}
          >
            <div className="px-2.5 py-1 text-[10.5px] font-mono-tabular uppercase tracking-wider" style={{ color: "var(--ink-muted)" }}>
              Skills 技能指令
            </div>
            {matchedSkills.slice(0, 6).map((sk, idx) => (
              <button
                key={sk.name}
                type="button"
                onClick={() => applySkill(sk.name)}
                className="w-full flex items-center justify-between gap-3 rounded-lg px-2.5 py-2 text-left text-xs transition-colors cursor-pointer"
                style={{
                  background: idx === skillIdx % matchedSkills.length ? "var(--accent-soft)" : "transparent",
                }}
              >
                <div className="flex items-center gap-2 min-w-0">
                  <Sparkles size={12} style={{ color: "var(--accent)" }} />
                  <span className="font-mono-tabular font-medium" style={{ color: "var(--ink-primary)" }}>
                    /{sk.name}
                  </span>
                  <span className="truncate" style={{ color: "var(--ink-secondary)" }}>
                    {sk.description}
                  </span>
                </div>
                {sk.source && (
                  <span className="font-mono-tabular text-[10px] shrink-0" style={{ color: "var(--ink-muted)" }}>
                    {sk.source}
                  </span>
                )}
              </button>
            ))}
          </div>
        )}

        <div
          className="rounded-2xl transition-all duration-200 overflow-hidden"
          style={{
            background: "var(--bg-surface)",
            boxShadow: isRunning
              ? "0 18px 46px -12px rgba(229, 169, 94, 0.25), 0 0 0 1.5px var(--accent)"
              : "var(--shadow-composer)",
          }}
        >
          {isRunning && (
            <div
              className="flex items-center justify-between px-4 py-1.5 text-[11.5px] border-b"
              style={{ background: "var(--accent-soft)", borderColor: "var(--border-accent)", color: "var(--accent)" }}
            >
              <span className="inline-flex items-center gap-2 font-medium">
                <span className="h-2 w-2 rounded-full animate-loom-pulse" style={{ background: "var(--accent)" }} />
                Mid-Run Steering 已就绪 · 任务运行中直接输入可实时纠偏
              </span>
              <span className="font-mono-tabular text-[10.5px] opacity-85">下一步注入</span>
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
                  ? "输入运行中纠偏指令，例如：先别改配置，优先跑完单测…"
                  : "描述你的工程目标，或输入 / 唤起工作区技能…"
              }
              className="w-full resize-none bg-transparent text-[14px] leading-relaxed outline-none placeholder:text-[var(--ink-muted)]"
              style={{ color: "var(--ink-primary)", maxHeight: 168 }}
            />
          </div>

          <div className="flex flex-wrap items-center justify-between gap-2 px-3 pb-2.5 pt-1">
            <div className="flex flex-wrap items-center gap-1.5">
              <div
                className="inline-flex items-center rounded-lg p-0.5 border"
                style={{ background: "var(--bg-rail)", borderColor: "var(--border-hairline)" }}
              >
                {MODE_META.map((m) => {
                  const Icon = m.icon;
                  const active = state.mode === m.id;
                  return (
                    <button
                      key={m.id}
                      type="button"
                      title={m.label}
                      onClick={() => setComposerPref({ mode: m.id })}
                      className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-[11px] font-medium transition-colors cursor-pointer"
                      style={{
                        background: active ? (m.id === "desktop" ? "var(--coral-soft)" : "var(--bg-surface)") : "transparent",
                        color: active ? (m.id === "desktop" ? "var(--coral)" : "var(--ink-primary)") : "var(--ink-muted)",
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
                className="inline-flex items-center gap-1 rounded-lg border px-2.5 py-1 text-[11px] font-medium transition-colors cursor-pointer"
                style={{
                  background: state.webSearch ? "var(--teal-soft)" : "var(--bg-rail)",
                  borderColor: state.webSearch ? "var(--teal)" : "var(--border-hairline)",
                  color: state.webSearch ? "var(--teal)" : "var(--ink-muted)",
                }}
                title="联网检索开关"
              >
                <Globe size={11} />
                <span>联网</span>
              </button>

              {modelChoices.length > 0 && (
                <select
                  aria-label="选择模型"
                  value={state.selectedModel || modelChoices[0]}
                  onChange={(e) => setComposerPref({ selectedModel: e.target.value })}
                  className="rounded-lg border px-2 py-1 text-[11px] font-mono-tabular outline-none cursor-pointer"
                  style={{
                    background: "var(--bg-rail)",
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
                  className="inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1.5 text-xs font-medium transition-colors cursor-pointer"
                  style={{
                    background: "var(--coral-soft)",
                    borderColor: "var(--coral)",
                    color: "var(--coral)",
                  }}
                >
                  <Square size={11} fill="currentColor" />
                  停止
                </button>
              )}

              <button
                type="button"
                disabled={!draft.trim() || sending}
                onClick={() => void handleSubmit()}
                className="inline-flex items-center gap-1.5 rounded-xl px-3.5 py-1.5 text-xs font-medium transition-all cursor-pointer disabled:opacity-35 disabled:cursor-not-allowed"
                style={{
                  background: isRunning ? "var(--accent)" : "var(--ink-primary)",
                  color: "var(--ink-inverse)",
                }}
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
