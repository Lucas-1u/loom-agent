import { Button, Progress, SegmentedControl } from "glisse";
import { CheckCircle2, Play, ShieldAlert, ShieldBan, ShieldCheck, ShieldQuestion, TriangleAlert } from "lucide-react";
import type { CSSProperties } from "react";
import type {
  CapabilityRuleItem,
  CapabilitySummary,
  CapabilityTier,
  VerifierOutcomeItem,
  VerifierSummary,
  VerifyRunResponse,
} from "../types/protocol";

const TIER_META: Record<
  CapabilityTier,
  { label: string; policy: string; color: string; bg: string }
> = {
  verified: { label: "Verified · 已验证", policy: "自动放行", color: "var(--status-pass)", bg: "var(--status-pass-soft)" },
  pilot: { label: "Pilot · 试点能力", policy: "挂起人工审批", color: "var(--accent)", bg: "var(--accent-soft)" },
  reference_only: { label: "Reference Only · 仅参考", policy: "强制人工复核", color: "var(--amber)", bg: "var(--amber-soft)" },
  not_implemented: { label: "Not Implemented · 禁用", policy: "执行前硬阻断", color: "var(--coral)", bg: "var(--coral-soft)" },
};

const TIER_FILTER_ITEMS = [
  { value: "all", label: "全部" },
  { value: "verified", label: "Verified" },
  { value: "pilot", label: "Pilot" },
  { value: "reference_only", label: "Reference" },
  { value: "not_implemented", label: "Blocked" },
];

const KIND_LABEL: Record<string, string> = {
  tolerance_spec: "公差规格表 JSON",
  stl_mesh_integrity: "STL 网格完整性",
  artifact_exists: "交付物完备性",
  cad_model_health: "CAD 语义模型体检",
  command: "外部验证命令",
};

const TRIGGER_LABEL: Record<string, string> = {
  post_tool: "工具后即时核验",
  stop: "收尾强闸门",
  both: "工具后 + 收尾闭环",
};

function TierIcon({ tier }: { tier: CapabilityTier }) {
  if (tier === "verified") return <ShieldCheck size={14} />;
  if (tier === "pilot") return <ShieldQuestion size={14} />;
  if (tier === "reference_only") return <ShieldAlert size={14} />;
  return <ShieldBan size={14} />;
}

interface CapabilitiesMatrixPaneProps {
  capabilities: CapabilitySummary;
  tierFilter: string;
  onChangeFilter: (v: string) => void;
  sessionMode: string;
  demoMode: boolean;
  onSimulateApproval?: (rule: CapabilityRuleItem) => void;
}

export function CapabilitiesMatrixPane({
  capabilities,
  tierFilter,
  onChangeFilter,
  sessionMode,
  demoMode,
  onSimulateApproval,
}: CapabilitiesMatrixPaneProps) {
  const isFullMode = sessionMode === "full-access";
  const rules =
    tierFilter === "all"
      ? capabilities.rules
      : capabilities.rules.filter((r) => r.tier === tierFilter);

  return (
    <div className="space-y-3.5">
      {isFullMode && (
        <div
          className="rounded-[12px] border px-3.5 py-2.5 text-[12px] leading-relaxed"
          style={{
            background: "var(--accent-soft)",
            borderColor: "var(--accent)",
            color: "var(--ink-primary)",
          }}
        >
          当前为 <strong className="font-mono-tabular">Full</strong> 全权托管模式：
          <code>Pilot</code> 与 <code>Reference Only</code> 能力将<strong>免弹窗自动放行</strong>，仅对未实现的 <code>Not Implemented</code> 能力执行硬阻断。
        </div>
      )}

      <div className="flex flex-wrap items-center justify-between gap-2">
        <SegmentedControl
          aria-label="按能力分级筛选"
          size="sm"
          items={TIER_FILTER_ITEMS}
          value={tierFilter}
          onValueChange={onChangeFilter}
        />
        <span className="text-[11.5px] font-mono-tabular" style={{ color: "var(--ink-muted)" }}>
          默认兜底：{capabilities.default_tier}
          {capabilities.sources.length > 0 ? ` · ${capabilities.sources.join(", ")}` : ""}
        </span>
      </div>

      {rules.length === 0 ? (
        <div className="tahoe-card p-6 text-center space-y-2">
          <div className="text-[13px] font-semibold" style={{ color: "var(--ink-primary)" }}>
            {capabilities.rules.length === 0 ? "当前工作区尚未配置 capabilities.yaml" : "该分级下暂无规则"}
          </div>
          <p className="m-0 text-[12px]" style={{ color: "var(--ink-muted)" }}>
            在工作区根目录或 <code>.loom/capabilities.yaml</code> 中声明 <code>verified / pilot / reference_only / not_implemented</code> 规则，即可自动启用工具前置门禁与人工审批挂起。
          </p>
        </div>
      ) : (
        <div className="space-y-2.5">
          {rules.map((rule) => {
            const meta = TIER_META[rule.tier];
            return (
              <div key={rule.id} className="tahoe-card p-3.5 space-y-2">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2 min-w-0">
                    <span className="font-mono-tabular text-[13px] font-semibold" style={{ color: "var(--ink-primary)" }}>
                      {rule.id}
                    </span>
                    <span
                      className="inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 text-[11px] font-semibold"
                      style={{ background: meta.bg, color: meta.color }}
                    >
                      <TierIcon tier={rule.tier} />
                      {meta.label}
                    </span>
                    <span
                      className="rounded-full px-2 py-0.5 text-[11px] font-mono-tabular"
                      style={{ background: "var(--bg-subtle)", color: "var(--ink-secondary)" }}
                    >
                      {isFullMode && rule.action === "require_approval" ? "Full 免弹窗放行" : meta.policy}
                    </span>
                  </div>

                  {demoMode && !isFullMode && rule.action === "require_approval" && onSimulateApproval && (
                    <Button size="sm" onClick={() => onSimulateApproval(rule)}>
                      试触发审批门禁
                    </Button>
                  )}
                </div>

                {rule.description && (
                  <p className="m-0 text-[12.5px]" style={{ color: "var(--ink-secondary)" }}>
                    {rule.description}
                  </p>
                )}

                <div className="flex flex-wrap items-center gap-1.5">
                  {rule.matchers.map((m) => (
                    <code
                      key={m}
                      className="rounded px-1.5 py-0.5 text-[11px] font-mono-tabular"
                      style={{ background: "var(--bg-subtle)", color: "var(--ink-primary)" }}
                    >
                      {m}
                    </code>
                  ))}
                  {rule.path_glob && (
                    <code
                      className="rounded px-1.5 py-0.5 text-[11px] font-mono-tabular"
                      style={{ background: "var(--bg-subtle)", color: "var(--accent)" }}
                    >
                      path:{rule.path_glob}
                    </code>
                  )}
                </div>

                {(rule.reason || rule.fallback) && (
                  <div className="text-[11.5px] space-y-0.5 pt-0.5" style={{ color: "var(--ink-muted)" }}>
                    {rule.reason && <div>依据：{rule.reason}</div>}
                    {rule.fallback && <div>替代方案：{rule.fallback}</div>}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}

interface VerifiersLoopPaneProps {
  verifiers: VerifierSummary;
  runResult: VerifyRunResponse | null;
  running: boolean;
  onRunAll: () => void;
}

export function VerifiersLoopPane({ verifiers, runResult, running, onRunAll }: VerifiersLoopPaneProps) {
  const outcomeById = new Map<string, VerifierOutcomeItem>();
  for (const o of runResult?.outcomes ?? []) {
    outcomeById.set(o.verifier_id, o);
  }

  return (
    <div className="space-y-4">
      <div className="tahoe-card p-3.5 flex flex-wrap items-center justify-between gap-3">
        <div className="space-y-0.5 min-w-0">
          <div className="text-[13px] font-semibold" style={{ color: "var(--ink-primary)" }}>
            确定性领域验证闭环（已挂载 {verifiers.count} 项）
          </div>
          <div className="text-[11.5px]" style={{ color: "var(--ink-muted)" }}>
            Enforce 验证器未通过时将拦截过早 DONE，并把精确公差 / 网格报错回灌给 Agent 自动修复。
          </div>
        </div>
        <Button
          variant="filled"
          icon={<Play />}
          loading={running}
          disabled={verifiers.count === 0}
          onClick={onRunAll}
        >
          立即运行全部核验
        </Button>
      </div>

      {runResult && runResult.total > 0 && (
        <div className="tahoe-card p-3.5 space-y-2.5">
          <div className="flex items-center justify-between gap-2 text-[12px]">
            <span
              className="inline-flex items-center gap-1.5 font-semibold"
              style={{ color: runResult.ok ? "var(--status-pass)" : "var(--coral)" }}
            >
              {runResult.ok ? <CheckCircle2 size={14} /> : <TriangleAlert size={14} />}
              {runResult.ok ? "全部领域核验通过" : `检测到 ${runResult.failed} 项核验未通过`}
            </span>
            <span className="font-mono-tabular" style={{ color: "var(--ink-secondary)" }}>
              通过 {runResult.passed} / 总计 {runResult.total}
              {runResult.skipped > 0 ? ` · 跳过 ${runResult.skipped}` : ""}
            </span>
          </div>
          <Progress
            aria-label="领域验证通过进度"
            value={runResult.passed}
            max={Math.max(1, runResult.total)}
            style={{ width: "100%", maxWidth: "none", "--lg-fill": runResult.ok ? "var(--status-pass)" : "var(--coral)" } as CSSProperties}
          />
        </div>
      )}

      {verifiers.verifiers.length === 0 ? (
        <div className="tahoe-card p-6 text-center space-y-2">
          <div className="text-[13px] font-semibold" style={{ color: "var(--ink-primary)" }}>
            当前工作区未声明领域验证器
          </div>
          <p className="m-0 text-[12px]" style={{ color: "var(--ink-muted)" }}>
            可在 <code>.loom/verifiers.yaml</code> 或 <code>.loom/capabilities.yaml</code> 的 <code>verifiers:</code> 中声明 <code>tolerance_spec</code>、<code>stl_mesh_integrity</code>、<code>artifact_exists</code> 或 <code>command</code> 验证器。
          </p>
        </div>
      ) : (
        <div className="space-y-2.5">
          {verifiers.verifiers.map((spec) => {
            const out = outcomeById.get(spec.id);
            return (
              <div key={spec.id} className="tahoe-card p-3.5 space-y-2">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-mono-tabular text-[13px] font-semibold" style={{ color: "var(--ink-primary)" }}>
                      {spec.id}
                    </span>
                    <span
                      className="rounded-full px-2 py-0.5 text-[11px] font-semibold"
                      style={{ background: "var(--accent-soft)", color: "var(--accent)" }}
                    >
                      {KIND_LABEL[spec.kind] ?? spec.kind}
                    </span>
                    <span
                      className="rounded-full px-2 py-0.5 text-[11px] font-mono-tabular"
                      style={{
                        background: spec.mode === "enforce" ? "var(--coral-soft)" : "var(--bg-subtle)",
                        color: spec.mode === "enforce" ? "var(--coral)" : "var(--ink-secondary)",
                      }}
                    >
                      {spec.mode === "enforce" ? "enforce · 强拦截" : "advisory · 提示"}
                    </span>
                    <span className="text-[11px]" style={{ color: "var(--ink-muted)" }}>
                      {TRIGGER_LABEL[spec.trigger] ?? spec.trigger}
                    </span>
                  </div>

                  {out && (
                    <span
                      className="rounded-full px-2.5 py-0.5 text-[11px] font-mono-tabular font-semibold"
                      style={{
                        background: out.ok ? "var(--status-pass-soft)" : "var(--coral-soft)",
                        color: out.ok ? "var(--status-pass)" : "var(--coral)",
                      }}
                    >
                      {out.skipped ? "SKIPPED" : out.ok ? "PASS" : "FAIL"} · {out.duration_ms}ms
                    </span>
                  )}
                </div>

                {spec.description && (
                  <p className="m-0 text-[12px]" style={{ color: "var(--ink-secondary)" }}>
                    {spec.description}
                  </p>
                )}

                <div className="flex flex-wrap items-center gap-1.5 text-[11px] font-mono-tabular">
                  {spec.path_glob && (
                    <code className="rounded px-1.5 py-0.5" style={{ background: "var(--bg-subtle)", color: "var(--ink-primary)" }}>
                      glob:{spec.path_glob}
                    </code>
                  )}
                  {spec.paths.map((p) => (
                    <code key={p} className="rounded px-1.5 py-0.5" style={{ background: "var(--bg-subtle)", color: "var(--ink-primary)" }}>
                      {p}
                    </code>
                  ))}
                  {spec.command && (
                    <code className="rounded px-1.5 py-0.5" style={{ background: "var(--bg-subtle)", color: "var(--ink-primary)" }}>
                      $ {spec.command}
                    </code>
                  )}
                </div>

                {out && (
                  <div
                    className="rounded-[10px] border p-2.5 space-y-1 text-[11.5px] font-mono-tabular"
                    style={{ background: "var(--bg-subtle)", borderColor: "var(--border-hairline)" }}
                  >
                    <div className="font-semibold" style={{ color: out.ok ? "var(--status-pass)" : "var(--coral)" }}>
                      {out.summary}
                    </div>
                    {out.details.map((line, idx) => (
                      <div key={idx} style={{ color: "var(--ink-secondary)" }}>
                        {line}
                      </div>
                    ))}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
