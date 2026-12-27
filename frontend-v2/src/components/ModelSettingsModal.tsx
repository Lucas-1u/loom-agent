import { RotateCcw, Save, X } from "lucide-react";
import { useState } from "react";
import { useAtelier } from "../store/useAtelierStore";
import type { LlmPreset } from "../types/protocol";

export function ModelSettingsModal({ onClose }: { onClose: () => void }) {
  const { state, saveLlmSettings, resetLlmSettings } = useAtelier();
  const s = state.llmSettings;

  const [provider, setProvider] = useState(s?.provider ?? "deepseek");
  const [baseUrl, setBaseUrl] = useState(s?.base_url ?? "");
  const [model, setModel] = useState(s?.model ?? "");
  const [apiKey, setApiKey] = useState("");
  const [clearKey, setClearKey] = useState(false);
  const [mainVision, setMainVision] = useState(Boolean(s?.main_vision));
  const [contextWindow, setContextWindow] = useState(String(s?.context_window ?? 128000));
  const [busy, setBusy] = useState(false);

  const presets: LlmPreset[] = s?.presets ?? [];

  const applyPreset = (p: LlmPreset) => {
    setProvider(p.id);
    setBaseUrl(p.base_url);
    setModel(p.default_model);
    if (typeof p.default_main_vision === "boolean") setMainVision(p.default_main_vision);
  };

  const handleSave = async () => {
    setBusy(true);
    try {
      const ok = await saveLlmSettings({
        provider,
        base_url: baseUrl.trim(),
        model: model.trim(),
        api_key: apiKey.trim() || undefined,
        clear_api_key: clearKey || undefined,
        main_vision: mainVision,
        context_window: Number(contextWindow) || undefined,
      });
      if (ok) onClose();
    } finally {
      setBusy(false);
    }
  };

  const handleReset = async () => {
    setBusy(true);
    try {
      const ok = await resetLlmSettings();
      if (ok) onClose();
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 backdrop-blur-xs p-4">
      <div
        className="w-full max-w-lg rounded-2xl border p-5 space-y-4 animate-fade-up"
        style={{ background: "var(--bg-surface)", borderColor: "var(--border-strong)", boxShadow: "var(--shadow-modal)" }}
      >
        <div className="flex items-center justify-between">
          <div>
            <h3 className="text-[15px] font-semibold m-0" style={{ color: "var(--ink-primary)" }}>
              运行时模型热配置
            </h3>
            <p className="text-[11.5px] m-0 mt-0.5" style={{ color: "var(--ink-muted)" }}>
              立即生效于后续任务，无需重启后端服务
            </p>
          </div>
          <button type="button" onClick={onClose} className="p-1 cursor-pointer" style={{ color: "var(--ink-muted)" }}>
            <X size={16} />
          </button>
        </div>

        {presets.length > 0 && (
          <div className="flex flex-wrap gap-1.5">
            {presets.map((p) => (
              <button
                key={p.id}
                type="button"
                onClick={() => applyPreset(p)}
                className="rounded-lg border px-2.5 py-1 text-xs transition-colors cursor-pointer"
                style={{
                  background: provider === p.id ? "var(--accent-soft)" : "var(--bg-rail)",
                  borderColor: provider === p.id ? "var(--accent)" : "var(--border-hairline)",
                  color: provider === p.id ? "var(--accent)" : "var(--ink-secondary)",
                }}
              >
                {p.label}
              </button>
            ))}
          </div>
        )}

        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          <label className="block space-y-1">
            <span className="text-[11.5px]" style={{ color: "var(--ink-secondary)" }}>模型名称</span>
            <input
              type="text"
              value={model}
              onChange={(e) => setModel(e.target.value)}
              className="w-full rounded-xl border px-3 py-2 text-xs font-mono-tabular outline-none"
              style={{ background: "var(--bg-rail)", borderColor: "var(--border-hairline)", color: "var(--ink-primary)" }}
            />
          </label>
          <label className="block space-y-1">
            <span className="text-[11.5px]" style={{ color: "var(--ink-secondary)" }}>上下文窗口（tokens）</span>
            <input
              type="number"
              value={contextWindow}
              onChange={(e) => setContextWindow(e.target.value)}
              className="w-full rounded-xl border px-3 py-2 text-xs font-mono-tabular outline-none"
              style={{ background: "var(--bg-rail)", borderColor: "var(--border-hairline)", color: "var(--ink-primary)" }}
            />
          </label>
        </div>

        <label className="block space-y-1">
          <span className="text-[11.5px]" style={{ color: "var(--ink-secondary)" }}>Base URL</span>
          <input
            type="text"
            value={baseUrl}
            onChange={(e) => setBaseUrl(e.target.value)}
            className="w-full rounded-xl border px-3 py-2 text-xs font-mono-tabular outline-none"
            style={{ background: "var(--bg-rail)", borderColor: "var(--border-hairline)", color: "var(--ink-primary)" }}
          />
        </label>

        <div className="space-y-1.5">
          <div className="flex items-center justify-between text-[11.5px]">
            <span style={{ color: "var(--ink-secondary)" }}>
              API Key {s?.api_key_set ? "（已配置，留空保持不变）" : "（未设置）"}
            </span>
            {s?.api_key_set && (
              <label className="inline-flex items-center gap-1.5 text-[11px] cursor-pointer" style={{ color: "var(--coral)" }}>
                <input type="checkbox" checked={clearKey} onChange={(e) => setClearKey(e.target.checked)} />
                清空已保存密钥
              </label>
            )}
          </div>
          <input
            type="password"
            value={apiKey}
            disabled={clearKey}
            onChange={(e) => setApiKey(e.target.value)}
            placeholder={s?.api_key_set ? "••••••••••••••••" : "sk-..."}
            className="w-full rounded-xl border px-3 py-2 text-xs font-mono-tabular outline-none disabled:opacity-40"
            style={{ background: "var(--bg-rail)", borderColor: "var(--border-hairline)", color: "var(--ink-primary)" }}
          />
        </div>

        <label className="flex items-center justify-between rounded-xl border px-3.5 py-2.5 text-xs cursor-pointer" style={{ background: "var(--bg-rail)", borderColor: "var(--border-hairline)" }}>
          <span style={{ color: "var(--ink-primary)" }}>主模型原生支持视觉输入（main_vision）</span>
          <input type="checkbox" checked={mainVision} onChange={(e) => setMainVision(e.target.checked)} />
        </label>

        <div className="flex items-center justify-between pt-2">
          <button
            type="button"
            disabled={busy}
            onClick={() => void handleReset()}
            className="inline-flex items-center gap-1.5 rounded-lg border px-3 py-1.5 text-xs cursor-pointer hover:bg-[var(--bg-hover)]"
            style={{ borderColor: "var(--border-hairline)", color: "var(--ink-secondary)" }}
          >
            <RotateCcw size={12} />
            恢复默认
          </button>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={onClose}
              className="rounded-lg border px-3.5 py-1.5 text-xs cursor-pointer"
              style={{ borderColor: "var(--border-hairline)", color: "var(--ink-secondary)" }}
            >
              取消
            </button>
            <button
              type="button"
              disabled={busy || !model.trim()}
              onClick={() => void handleSave()}
              className="inline-flex items-center gap-1.5 rounded-lg px-4 py-1.5 text-xs font-medium cursor-pointer disabled:opacity-40"
              style={{ background: "var(--accent)", color: "var(--ink-inverse)" }}
            >
              <Save size={12} />
              保存并生效
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
