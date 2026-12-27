import { Button, Glass, SegmentedControl, Select, Switch } from "glisse";
import { ArrowUp, CornerDownRight, Sparkles, Square } from "lucide-react";
import { useMemo, useRef, useState, type KeyboardEvent } from "react";
import { useActiveSessionBundle, useAtelier } from "../store/useAtelierStore";
import type { PermissionMode } from "../types/protocol";

interface AppleComposerProps {
  draft: string;
  setDraft: (v: string) => void;
}

const MODE_ITEMS = [
  { value: "read-only", label: "Read" },
  { value: "workspace-write", label: "Write" },
  { value: "full-access", label: "Full" },
  { value: "desktop", label: "Desktop" },
];

export function AppleComposer({ draft, setDraft }: AppleComposerProps) {
  const { state, sendGoal, sendSteer, cancelTask, setComposerPref } = useAtelier();
  const { activeRunningTask, webSearchAvailable } = useActiveSessionBundle();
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
    <div
      className="pointer-events-none absolute inset-x-0 bottom-0 px-5 sm:px-8 pb-4 pt-2"
      style={{ zIndex: 3 }}
    >
      <div className="pointer-events-auto relative mx-auto w-full max-w-[800px] space-y-2">
        {matchedSkills.length > 0 && (
          <Glass
            variant="regular"
            style={{
              position: "absolute",
              bottom: "100%",
              left: 0,
              right: 0,
              marginBottom: 8,
              borderRadius: 20,
              padding: 6,
            }}
          >
            <div className="px-3 py-1 text-[11px] font-semibold" style={{ color: "var(--ink-muted)" }}>
              工作区技能（Skills）
            </div>
            {matchedSkills.slice(0, 6).map((sk, idx) => (
              <button
                key={sk.name}
                type="button"
                onClick={() => applySkill(sk.name)}
                className="w-full flex items-center justify-between gap-3 rounded-[12px] px-3 py-2 text-left text-[13px] cursor-pointer"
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
          </Glass>
        )}

        {/* Tier 1: Liquid Glass Textarea Pill + Standalone Native Glisse Action Buttons (zero double-glass!) */}
        <div className="flex items-center gap-2.5">
          <Glass
            variant="regular"
            style={{
              flex: 1,
              borderRadius: 22,
              padding: isRunning ? "8px 16px 10px" : "10px 16px",
              outline: isRunning ? "2px solid var(--accent-focus)" : "none",
              outlineOffset: 1,
            }}
          >
            {isRunning && (
              <div className="flex items-center justify-between pb-1.5 mb-1 border-b text-[11.5px]" style={{ borderColor: "var(--border-hairline)" }}>
                <span className="inline-flex items-center gap-1.5 font-semibold" style={{ color: "var(--ink-primary)" }}>
                  <span className="h-2 w-2 rounded-full" style={{ background: "var(--accent)" }} />
                  {activeRunningTask?.status === "awaiting_approval"
                    ? "任务正等待上方审批决策 · 也可提前插话"
                    : "Mid-Run Steering 已就绪 · 直接输入实时纠偏"}
                </span>
                <span className="font-mono-tabular text-[10.5px] font-semibold" style={{ color: "var(--accent)" }}>
                  下一步注入
                </span>
              </div>
            )}
            <textarea
              ref={textareaRef}
              rows={2}
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              onKeyDown={onKeyDown}
              placeholder={
                isRunning
                  ? "输入运行中纠偏指令，例如：先别改配置，优先跑完单测…"
                  : "输入工程目标，或键入 / 唤起工作区技能…"
              }
              className="w-full resize-none bg-transparent text-[15px] font-normal leading-[1.45] outline-none placeholder:text-[var(--ink-muted)]"
              style={{ color: "var(--ink-primary)", maxHeight: 140 }}
            />
          </Glass>

          <div className="flex flex-col gap-1.5 shrink-0">
            {isRunning && activeRunningTask && (
              <Button
                destructive
                size="sm"
                icon={<Square />}
                onClick={() => void cancelTask(activeRunningTask.task_id)}
              >
                停止
              </Button>
            )}
            <Button
              variant="filled"
              size="lg"
              loading={sending}
              disabled={!draft.trim()}
              icon={isRunning ? <CornerDownRight /> : <ArrowUp />}
              onClick={() => void handleSubmit()}
            >
              {isRunning ? "插话" : "发送"}
            </Button>
          </div>
        </div>

        {/* Tier 2: Floating Native Glisse Control Row (SegmentedControl + Switch + Select directly on backdrop) */}
        <div className="flex flex-wrap items-center justify-between gap-2 px-1">
          <div className="flex flex-wrap items-center gap-2.5">
            <SegmentedControl
              aria-label="沙箱权限模式"
              size="sm"
              items={MODE_ITEMS}
              value={state.mode}
              onValueChange={(val) => setComposerPref({ mode: val as PermissionMode })}
            />

            <label
              className={`inline-flex items-center gap-2 text-[12px] font-semibold ${webSearchAvailable ? "cursor-pointer" : "opacity-55 cursor-not-allowed"}`}
              style={{ color: "var(--ink-secondary)" }}
              title={webSearchAvailable ? "为下一条任务启用联网检索" : "后端未配置搜索 API Key，联网检索暂不可用"}
            >
              <Switch
                aria-label="联网检索开关"
                checked={webSearchAvailable && state.webSearch}
                disabled={!webSearchAvailable}
                onCheckedChange={(checked) => setComposerPref({ webSearch: checked })}
              />
              <span>{webSearchAvailable ? "联网" : "联网（未配密钥）"}</span>
            </label>
          </div>

          {modelChoices.length > 0 && (
            <Select
              aria-label="选择推理模型"
              size="sm"
              items={modelChoices.map((m) => ({ value: m, label: m }))}
              value={state.selectedModel || modelChoices[0]}
              onValueChange={(m) => setComposerPref({ selectedModel: m })}
            />
          )}
        </div>
      </div>
    </div>
  );
}
