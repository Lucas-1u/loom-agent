import { useEffect, useMemo, useRef, useState } from "react";
import {
  ApiError,
  getLlmSettings,
  resetLlmSettings,
  updateLlmSettings,
  type LlmFieldError,
  type LlmSettings,
} from "../services/api";

/**
 * 模型配置面板（右上角齿轮，2026-12-13）
 *
 * ★ 为什么需要它
 *   Loom 要发给别人用，别人不可能去改 `.env` 再重启后端。这里让使用者
 *   当场填「供应商 / 地址 / API Key / 模型」，保存即生效（下一次任务开始用）。
 *
 * ★ 三条设计约束（与后端 `llm_settings.py` 一一对应）
 *   ① **密钥不回显**：后端只给 `api_key_set: boolean`。所以密码框永远是空的，
 *      占位文字写「已设置（留空 = 不修改）」。想换就重填，想清空有单独按钮 ——
 *      不能用"填空 = 清空"这种语义，否则改个模型就会顺手把 key 抹掉。
 *   ② **密钥不落盘**：供应商/模型/密钥只在后端进程内存里，重启回到 `.env`；
 *      但非敏感的「上下文长度」会自动持久化到本机（`sandbox/llm_prefs.json`），
 *      重启后保持不变，「恢复默认」时会清除。
 *   ③ **只影响下一个任务**：正在跑的任务已经拿了自己的 adapter。保存后提示
 *      里明确写"对下一个任务生效"，避免"我改了怎么没反应"的困惑。
 */
export function ModelSettingsPanel({
  onClose,
  onSaved,
}: {
  onClose: () => void;
  /** 保存/恢复默认成功 → 把最新配置交给上层（App 会 dispatch SET_LLM） */
  onSaved: (llm: LlmSettings) => void;
}) {
  const [data, setData] = useState<LlmSettings | null>(null);
  const [loadErr, setLoadErr] = useState("");
  const [saveErr, setSaveErr] = useState<LlmFieldError | { field: string; note: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");

  // 表单本地副本：保存成功之前不动 store，用户点「取消」就什么都没发生
  const [provider, setProvider] = useState("");
  const [baseUrl, setBaseUrl] = useState("");
  const [model, setModel] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [mainVision, setMainVision] = useState(false);
  const [contextWindow, setContextWindow] = useState("128000");
  const firstFieldRef = useRef<HTMLSelectElement | null>(null);

  const load = useMemo(
    () => async () => {
      setLoadErr("");
      try {
        const r = await getLlmSettings();
        setData(r);
        setProvider(r.provider);
        setBaseUrl(r.base_url);
        setModel(r.model);
        setApiKey("");
        setMainVision(Boolean(r.main_vision));
        setContextWindow(String(r.context_window ?? 128000));
      } catch (e) {
        setLoadErr(describeErr(e));
      }
    },
    [],
  );

  useEffect(() => {
    void load();
  }, [load]);

  // Esc 关闭：弹层没有关闭按钮以外的方式退出，键盘用户会卡住
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  useEffect(() => {
    firstFieldRef.current?.focus();
  }, [data]);

  const preset = data?.presets.find((p) => p.id === provider);

  function pickProvider(id: string) {
    setProvider(id);
    setSaveErr(null);
    setNotice("");
    // 换供应商时把地址和模型跟着预设带过去 —— 用户通常只改 key。
    // 但仍然可编辑（自定义代理要自己填）。
    const p = data?.presets.find((x) => x.id === id);
    if (p) {
      if (p.base_url) setBaseUrl(p.base_url);
      if (p.model) setModel(p.model);
      setMainVision(Boolean(p.main_vision));
    }
  }

  async function save() {
    if (busy) return;
    setBusy(true);
    setSaveErr(null);
    setNotice("");
    try {
      const parsedCw = Number.parseInt(contextWindow.trim(), 10);
      if (!Number.isFinite(parsedCw) || Number.isNaN(parsedCw) || parsedCw < 8000 || parsedCw > 2000000) {
        setSaveErr({
          field: "context_window",
          note: "上下文长度需为 8,000 到 2,000,000 之间的整数（单位：tokens）",
        });
        setBusy(false);
        return;
      }
      const r = await updateLlmSettings({
        provider,
        base_url: baseUrl,
        model,
        // ★ 空串 = "不修改"，后端就是这么理解的（见 update() 的注释）
        api_key: apiKey.trim() || undefined,
        main_vision: mainVision,
        context_window: parsedCw,
      });
      setData(r);
      setApiKey("");
      setMainVision(Boolean(r.main_vision));
      setContextWindow(String(r.context_window ?? parsedCw));
      setNotice("已保存，对下一个任务生效");
      onSaved(r);
    } catch (e) {
      setSaveErr(fieldErrorOf(e));
    } finally {
      setBusy(false);
    }
  }

  async function doReset() {
    if (busy) return;
    setBusy(true);
    setSaveErr(null);
    setNotice("");
    try {
      const r = await resetLlmSettings();
      setData(r);
      setProvider(r.provider);
      setBaseUrl(r.base_url);
      setModel(r.model);
      setApiKey("");
      setMainVision(Boolean(r.main_vision));
      setContextWindow(String(r.context_window ?? 128000));
      setNotice("已恢复为启动时的配置（.env）");
      onSaved(r);
    } catch (e) {
      setSaveErr(fieldErrorOf(e));
    } finally {
      setBusy(false);
    }
  }

  async function clearKey() {
    if (busy) return;
    setBusy(true);
    setSaveErr(null);
    try {
      const r = await updateLlmSettings({ clear_api_key: true });
      setData(r);
      setApiKey("");
      setMainVision(Boolean(r.main_vision));
      setContextWindow(String(r.context_window ?? 128000));
      setNotice("API Key 已清空");
      onSaved(r);
    } catch (e) {
      setSaveErr(fieldErrorOf(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div
      className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-black/60 p-4 pt-20"
      onClick={onClose}
      role="presentation"
    >
      <div
        className="w-full max-w-[560px] rounded-xl border border-ink-700 bg-ink-900 shadow-2xl"
        onClick={(e) => e.stopPropagation()}
        role="dialog"
        aria-modal="true"
        aria-label="模型配置"
      >
        <div className="flex items-start justify-between border-b border-ink-700 px-5 py-3">
          <div>
            <h2 className="text-[14px] font-medium text-slate-100">模型配置</h2>
            <p className="mt-1 text-[12px] text-slate-500">
              填写你自己的 API Key 与供应商地址；保存后**下一个任务**即用它。
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="关闭"
            className="rounded-md px-2 py-1 text-slate-500 transition-colors hover:bg-ink-800 hover:text-slate-200"
          >
            ✕
          </button>
        </div>

        <div className="space-y-4 px-5 py-4">
          {loadErr && (
            <p className="rounded-md border border-tone-red/35 bg-tone-red/10 px-3 py-2 text-[12px] text-tone-red">
              {loadErr}
            </p>
          )}

          {!data && !loadErr && <p className="text-[12px] text-slate-500">正在读取配置…</p>}

          {data && (
            <>
              {/* ---- 供应商 ---- */}
              <Field label="供应商" error={errFor(saveErr, "provider")}>
                <select
                  ref={firstFieldRef}
                  value={provider}
                  onChange={(e) => pickProvider(e.target.value)}
                  className="w-full cursor-pointer rounded-md border border-ink-700 bg-ink-850 px-2.5 py-1.5 text-[13px] text-slate-200 outline-none transition-colors hover:border-ink-600 focus:border-tone-cyan/50"
                >
                  {data.presets.map((p) => (
                    <option key={p.id} value={p.id}>
                      {p.label}
                      {p.local ? "（本地）" : ""}
                    </option>
                  ))}
                </select>
              </Field>
              {preset?.tip && (
                <p className="-mt-2 text-[11px] leading-relaxed text-slate-500">{preset.tip}</p>
              )}

              {/* ---- 供应商地址 ---- */}
              <Field
                label="供应商地址（OpenAI 兼容 Base URL）"
                error={errFor(saveErr, "base_url")}
              >
                <input
                  value={baseUrl}
                  onChange={(e) => setBaseUrl(e.target.value)}
                  spellCheck={false}
                  placeholder="https://api.example.com/v1"
                  className="w-full rounded-md border border-ink-700 bg-ink-850 px-2.5 py-1.5 font-mono text-[12px] text-slate-200 outline-none transition-colors hover:border-ink-600 focus:border-tone-cyan/50"
                />
              </Field>

              {/* ---- API Key ---- */}
              <Field
                label="API Key"
                error={errFor(saveErr, "api_key")}
                hint={
                  preset?.key_optional
                    ? "本地网关，可以留空"
                    : data.api_key_set
                      ? "已设置（留空 = 不修改）"
                      : "尚未设置"
                }
              >
                <div className="flex gap-2">
                  <input
                    type="password"
                    value={apiKey}
                    onChange={(e) => setApiKey(e.target.value)}
                    spellCheck={false}
                    autoComplete="off"
                    placeholder={data.api_key_set ? "••••••••（已设置）" : "粘贴你的 API Key"}
                    className="w-full rounded-md border border-ink-700 bg-ink-850 px-2.5 py-1.5 font-mono text-[12px] text-slate-200 outline-none transition-colors hover:border-ink-600 focus:border-tone-cyan/50"
                  />
                  {data.api_key_set && (
                    <button
                      type="button"
                      onClick={clearKey}
                      disabled={busy}
                      className="shrink-0 rounded-md border border-ink-700 px-2 py-1 text-[11px] text-slate-400 transition-colors hover:border-tone-red/40 hover:text-tone-red disabled:opacity-50"
                    >
                      清空
                    </button>
                  )}
                </div>
              </Field>

              {/* ---- 模型 ---- */}
              <Field label="模型" error={errFor(saveErr, "model")}>
                <input
                  value={model}
                  onChange={(e) => setModel(e.target.value)}
                  spellCheck={false}
                  list="llm-model-options"
                  placeholder="auto/deepseek-v4.1-flash"
                  className="w-full rounded-md border border-ink-700 bg-ink-850 px-2.5 py-1.5 font-mono text-[12px] text-slate-200 outline-none transition-colors hover:border-ink-600 focus:border-tone-cyan/50"
                />
                {(() => {
                  const opts =
                    provider === data.provider
                      ? (data.preset_models ?? preset?.models ?? [])
                      : (preset?.models ?? []);
                  return (
                    <>
                      <datalist id="llm-model-options">
                        {opts.map((m) => (
                          <option key={m} value={m} />
                        ))}
                      </datalist>
                      {opts.length > 0 && (
                        <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
                          {opts.map((m) => {
                            const active = model.trim() === m;
                            return (
                              <button
                                key={m}
                                type="button"
                                onClick={() => {
                                  setModel(m);
                                  setSaveErr(null);
                                }}
                                className={
                                  active
                                    ? "rounded border border-tone-cyan/50 bg-tone-cyan/15 px-2 py-0.5 font-mono text-[11px] text-tone-cyan"
                                    : "rounded border border-ink-700 bg-ink-850 px-2 py-0.5 font-mono text-[11px] text-slate-400 transition-colors hover:border-ink-600 hover:text-slate-200"
                                }
                              >
                                {m}
                              </button>
                            );
                          })}
                        </div>
                      )}
                    </>
                  );
                })()}
              </Field>

              {/* ---- 上下文长度（用户自定，tokens） ---- */}
              <Field
                label="上下文长度（tokens）"
                error={errFor(saveErr, "context_window")}
                hint={contextWindowHint(contextWindow)}
              >
                <input
                  type="number"
                  min={8000}
                  max={2000000}
                  step={1000}
                  value={contextWindow}
                  onChange={(e) => setContextWindow(e.target.value)}
                  placeholder="128000"
                  className="w-full rounded-md border border-ink-700 bg-ink-850 px-2.5 py-1.5 font-mono text-[12px] text-slate-200 outline-none transition-colors hover:border-ink-600 focus:border-tone-cyan/50"
                />
                <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
                  {CONTEXT_WINDOW_SHORTCUTS.map((opt) => {
                    const active = Number.parseInt(contextWindow.trim(), 10) === opt.value;
                    return (
                      <button
                        key={opt.value}
                        type="button"
                        onClick={() => {
                          setContextWindow(String(opt.value));
                          setSaveErr(null);
                        }}
                        className={
                          active
                            ? "rounded border border-tone-cyan/50 bg-tone-cyan/15 px-2 py-0.5 font-mono text-[11px] text-tone-cyan"
                            : "rounded border border-ink-700 bg-ink-850 px-2 py-0.5 font-mono text-[11px] text-slate-400 transition-colors hover:border-ink-600 hover:text-slate-200"
                        }
                      >
                        {opt.label}
                      </button>
                    );
                  })}
                </div>
                <p className="mt-1 text-[11px] leading-relaxed text-slate-500">
                  按你当前模型的真实上下文窗口自行填写；当 API 返回的真实{" "}
                  <span className="font-mono">prompt_tokens</span> 达到约 80% 时自动触发压缩。
                </p>
              </Field>

              {/* ---- 视觉能力（思考 + 多模态统一） ---- */}
              <label className="flex cursor-pointer items-start gap-2.5 rounded-lg border border-ink-700 bg-ink-850/50 px-3 py-2.5 transition-colors hover:border-ink-600">
                <input
                  type="checkbox"
                  checked={mainVision}
                  onChange={(e) => setMainVision(e.target.checked)}
                  className="mt-0.5 h-4 w-4 shrink-0 cursor-pointer accent-cyan-400"
                />
                <div className="min-w-0">
                  <div className="text-[12px] font-medium text-slate-200">
                    主模型支持视觉输入（思考 + 多模态统一）
                  </div>
                  <p className="mt-0.5 text-[11px] leading-relaxed text-slate-500">
                    开启后，截屏（<span className="font-mono">capture_screen</span>）与读图（
                    <span className="font-mono">view_image</span>）结果直接送入主模型，
                    <span className="font-mono">desktop_locate</span>{" "}
                    也会复用当前主模型；若切到纯文本模型（如{" "}
                    <span className="font-mono">spark-x2.6</span> /{" "}
                    <span className="font-mono">deepseek-reasoner</span>），请关闭此开关。
                  </p>
                </div>
              </label>

              {/* ---- 状态说明 ---- */}
              <div className="rounded-lg border border-ink-700 bg-ink-850/60 px-3 py-2 text-[11px] leading-relaxed text-slate-500">
                <div>
                  当前生效：
                  <span className="ml-1 font-mono text-slate-300">{data.provider}</span>
                  <span className="mx-1 text-slate-600">/</span>
                  <span className="font-mono text-slate-300">{data.model}</span>
                  {data.main_vision ? (
                    <span className="ml-2 rounded bg-tone-cyan/15 px-1.5 py-0.5 text-tone-cyan">
                      视觉已开
                    </span>
                  ) : (
                    <span className="ml-2 rounded bg-ink-800 px-1.5 py-0.5 text-slate-400">
                      纯文本
                    </span>
                  )}
                  <span className="ml-2 rounded bg-ink-800 px-1.5 py-0.5 font-mono text-slate-300">
                    上下文 {formatContextWindow(data.context_window)}
                  </span>
                  {data.overridden && (
                    <span className="ml-2 rounded bg-tone-amber/15 px-1.5 py-0.5 text-tone-amber">
                      已改动
                    </span>
                  )}
                </div>
                <div className="mt-1">
                  默认值来自{" "}
                  <span className="font-mono text-slate-400">.env</span>：
                  <span className="ml-1 font-mono text-slate-400">
                    {data.default.provider} / {data.default.model} ·{" "}
                    {formatContextWindow(data.default.context_window)}
                  </span>
                </div>
                <div className="mt-1">
                  ⚠ 供应商 / 模型 / 密钥只保存在后端内存里，
                  <b className="text-slate-400">重启后回到 .env</b>
                  （密钥不会回显或写入磁盘）；
                  <b className="text-slate-400">上下文长度</b>
                  会自动保存到本机，重启后保持不变。
                </div>
              </div>

              {saveErr && !saveErr.field && (
                <p className="rounded-md border border-tone-red/35 bg-tone-red/10 px-3 py-2 text-[12px] text-tone-red">
                  {saveErr.note}
                </p>
              )}
              {notice && (
                <p className="rounded-md border border-tone-green/35 bg-tone-green/10 px-3 py-2 text-[12px] text-tone-green">
                  {notice}
                </p>
              )}
            </>
          )}
        </div>

        <div className="flex items-center justify-between gap-2 border-t border-ink-700 px-5 py-3">
          <button
            type="button"
            onClick={doReset}
            disabled={busy || !data}
            className="rounded-md border border-ink-700 px-3 py-1.5 text-[12px] text-slate-400 transition-colors hover:border-ink-600 hover:text-slate-200 disabled:opacity-50"
          >
            恢复默认
          </button>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={onClose}
              className="rounded-md border border-ink-700 px-3 py-1.5 text-[12px] text-slate-400 transition-colors hover:border-ink-600 hover:text-slate-200"
            >
              关闭
            </button>
            <button
              type="button"
              onClick={save}
              disabled={busy || !data}
              className="rounded-md border border-tone-cyan/40 bg-tone-cyan/15 px-3 py-1.5 text-[12px] font-medium text-tone-cyan transition-colors hover:bg-tone-cyan/25 disabled:opacity-50"
            >
              {busy ? "保存中…" : "保存"}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}

// --------------------------------------------------------------------------- //
// 小工具
// --------------------------------------------------------------------------- //

const CONTEXT_WINDOW_SHORTCUTS: { label: string; value: number }[] = [
  { label: "32K", value: 32000 },
  { label: "64K", value: 64000 },
  { label: "128K", value: 128000 },
  { label: "200K", value: 200000 },
  { label: "512K", value: 512000 },
  { label: "1M", value: 1000000 },
];

function formatContextWindow(tokens?: number): string {
  if (!tokens || tokens <= 0) return "128K";
  if (tokens >= 1000000 && tokens % 1000000 === 0) return `${tokens / 1000000}M`;
  if (tokens >= 1000 && tokens % 1000 === 0) return `${tokens / 1000}K`;
  return `${tokens.toLocaleString()} tok`;
}

function contextWindowHint(raw: string): string {
  const n = Number.parseInt(raw.trim(), 10);
  if (!Number.isFinite(n) || Number.isNaN(n) || n < 8000 || n > 2000000) {
    return "范围 8,000 ~ 2,000,000";
  }
  return `80% 压缩线 ≈ ${Math.floor(n * 0.8).toLocaleString()} tokens`;
}

function Field({
  label,
  hint,
  error,
  children,
}: {
  label: string;
  hint?: string;
  error?: string;
  children: React.ReactNode;
}) {
  return (
    <label className="block">
      <div className="mb-1 flex items-baseline justify-between gap-2">
        <span className="text-[12px] text-slate-400">{label}</span>
        {hint && <span className="text-[11px] text-slate-600">{hint}</span>}
      </div>
      {children}
      {error && <p className="mt-1 text-[11px] text-tone-red">{error}</p>}
    </label>
  );
}

function errFor(
  err: { field: string; note: string } | null,
  field: string,
): string | undefined {
  return err && err.field === field ? err.note : undefined;
}

/**
 * 把后端的 400 拆成「哪个字段 + 为什么」。
 *
 * 后端约定：`detail = { field, note }`。拿不到就退回整句提示，
 * 至少不会出现"保存失败"这种什么都没说的提示。
 */
function fieldErrorOf(e: unknown): { field: string; note: string } {
  if (e instanceof ApiError) {
    const d = e.detail as unknown;
    if (d && typeof d === "object" && "field" in d && "note" in d) {
      const f = d as { field: unknown; note: unknown };
      return { field: String(f.field), note: String(f.note) };
    }
    return { field: "", note: e.note || `保存失败（HTTP ${e.status}）` };
  }
  return { field: "", note: describeErr(e) };
}

function describeErr(e: unknown): string {
  if (e instanceof ApiError) {
    if (e.kind === "network") return "连不上后端，请确认服务已启动。";
    if (e.kind === "timeout") return "后端响应超时。";
    return e.note || `请求失败（HTTP ${e.status}）`;
  }
  return String((e as Error)?.message || e);
}
