import { Button, Checkbox, Input, Modal, SegmentedControl, Switch } from "glisse";
import { useEffect, useState } from "react";
import { useAtelier } from "../store/useAtelierStore";
import type { LlmPreset } from "../types/protocol";

interface AppleModelModalProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}

export function AppleModelModal({ open, onOpenChange }: AppleModelModalProps) {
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

  useEffect(() => {
    if (!open || !s) return;
    setProvider(s.provider);
    setBaseUrl(s.base_url);
    setModel(s.model);
    setMainVision(Boolean(s.main_vision));
    setContextWindow(String(s.context_window ?? 128000));
    setApiKey("");
    setClearKey(false);
  }, [open, s]);

  const presets: LlmPreset[] = s?.presets ?? [];

  const handlePresetChange = (id: string) => {
    setProvider(id);
    const hit = presets.find((p) => p.id === id);
    if (!hit) return;
    setBaseUrl(hit.base_url);
    setModel(hit.default_model);
    if (typeof hit.default_main_vision === "boolean") setMainVision(hit.default_main_vision);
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
      if (ok) onOpenChange(false);
    } finally {
      setBusy(false);
    }
  };

  const handleReset = async () => {
    setBusy(true);
    try {
      const ok = await resetLlmSettings();
      if (ok) onOpenChange(false);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal open={open} onOpenChange={onOpenChange} size="sm">
      <Modal.Header>
        <Modal.Title>运行时模型热配置</Modal.Title>
        <Modal.Close />
      </Modal.Header>
      <Modal.Body>
        <div className="space-y-4">
          {presets.length > 0 && (
            <div className="space-y-1.5">
              <div className="text-[12px] font-semibold" style={{ color: "var(--ink-secondary)" }}>
                供应商预设
              </div>
              <SegmentedControl
                aria-label="供应商预设"
                items={presets.map((p) => ({ value: p.id, label: p.label.split("/")[0].trim() }))}
                value={provider}
                onValueChange={handlePresetChange}
                style={{ width: "100%" }}
              />
            </div>
          )}

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div className="space-y-1">
              <label className="text-[12px] font-semibold block" style={{ color: "var(--ink-secondary)" }}>
                模型名称
              </label>
              <Input aria-label="模型名称" value={model} onValueChange={setModel} clearable style={{ width: "100%" }} />
            </div>
            <div className="space-y-1">
              <label className="text-[12px] font-semibold block" style={{ color: "var(--ink-secondary)" }}>
                上下文窗口（tokens）
              </label>
              <Input aria-label="上下文窗口" type="number" value={contextWindow} onValueChange={setContextWindow} style={{ width: "100%" }} />
            </div>
          </div>

          <div className="space-y-1">
            <label className="text-[12px] font-semibold block" style={{ color: "var(--ink-secondary)" }}>
              Base URL
            </label>
            <Input aria-label="Base URL" value={baseUrl} onValueChange={setBaseUrl} clearable style={{ width: "100%" }} />
          </div>

          <div className="space-y-1.5">
            <div className="flex items-center justify-between text-[12px]">
              <span className="font-semibold" style={{ color: "var(--ink-secondary)" }}>
                API Key {s?.api_key_set ? "（已设置，留空保持不变）" : "（未设置）"}
              </span>
              {s?.api_key_set && (
                <label className="inline-flex items-center gap-1.5 text-[11.5px] cursor-pointer" style={{ color: "var(--coral)" }}>
                  <Checkbox checked={clearKey} onCheckedChange={setClearKey} />
                  清空密钥
                </label>
              )}
            </div>
            <Input
              aria-label="API Key"
              type="password"
              value={apiKey}
              disabled={clearKey}
              onValueChange={setApiKey}
              placeholder={s?.api_key_set ? "••••••••••••••••" : "sk-..."}
              style={{ width: "100%" }}
            />
          </div>

          <div className="flex items-center justify-between pt-1">
            <div>
              <div className="text-[13px] font-semibold" style={{ color: "var(--ink-primary)" }}>
                原生视觉输入（main_vision）
              </div>
              <div className="text-[11.5px]" style={{ color: "var(--ink-muted)" }}>
                主模型直接接收截图与图像上下文
              </div>
            </div>
            <Switch aria-label="主模型原生视觉输入" checked={mainVision} onCheckedChange={setMainVision} />
          </div>
        </div>
      </Modal.Body>
      <Modal.Footer>
        <Button onClick={() => void handleReset()} loading={busy}>
          恢复默认
        </Button>
        <div className="flex-1" />
        <Modal.Close>取消</Modal.Close>
        <Button variant="filled" loading={busy} disabled={!model.trim()} onClick={() => void handleSave()}>
          保存并生效
        </Button>
      </Modal.Footer>
    </Modal>
  );
}
