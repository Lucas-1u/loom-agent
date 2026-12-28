import { Button, Modal, SegmentedControl, Spinner } from "glisse";
import { RefreshCw, ShieldCheck } from "lucide-react";
import type { CSSProperties } from "react";
import { useCallback, useEffect, useState } from "react";
import {
  buildDemoApprovalEnvelope,
  DEMO_GOVERNANCE,
  DEMO_VERIFY_RESULT,
} from "../data/demoGovernance";
import { api } from "../services/api";
import { useActiveSessionBundle, useAtelier } from "../store/useAtelierStore";
import type {
  CapabilityRuleItem,
  GovernanceResponse,
  VerifyRunResponse,
} from "../types/protocol";
import { CapabilitiesMatrixPane, VerifiersLoopPane } from "./AppleGovernancePanes";

interface AppleGovernanceModalProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}

const MODAL_TABS = [
  { value: "capabilities", label: "能力分级矩阵" },
  { value: "verifiers", label: "领域验证闭环" },
];

export function AppleGovernanceModal({ open, onOpenChange }: AppleGovernanceModalProps) {
  const { state, dispatch, notify } = useAtelier();
  const { session, latestTask } = useActiveSessionBundle();
  const [tab, setTab] = useState("capabilities");
  const [tierFilter, setTierFilter] = useState("all");
  const [governance, setGovernance] = useState<GovernanceResponse | null>(null);
  const [verifyResult, setVerifyResult] = useState<VerifyRunResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [runningVerify, setRunningVerify] = useState(false);

  const loadGovernance = useCallback(async () => {
    if (!session) {
      setGovernance(null);
      return;
    }
    if (state.demoMode) {
      setGovernance({ ...DEMO_GOVERNANCE, session_id: session.session_id, workspace: session.workspace });
      return;
    }
    setLoading(true);
    try {
      const res = await api.getGovernance(session.session_id);
      setGovernance(res);
    } catch {
      setGovernance(null);
    } finally {
      setLoading(false);
    }
  }, [session, state.demoMode]);

  useEffect(() => {
    if (open) {
      setVerifyResult(null);
      void loadGovernance();
    }
  }, [open, loadGovernance]);

  const handleRunVerifiers = async () => {
    if (!session || runningVerify) return;
    setRunningVerify(true);
    try {
      if (state.demoMode) {
        await new Promise((r) => setTimeout(r, 260));
        setVerifyResult({ ...DEMO_VERIFY_RESULT, session_id: session.session_id, workspace: session.workspace });
        notify(`演示领域验证器全部通过（${DEMO_VERIFY_RESULT.passed}/${DEMO_VERIFY_RESULT.total}）`, "success");
        return;
      }
      const res = await api.runSessionVerifiers(session.session_id);
      setVerifyResult(res);
      notify(
        res.ok ? `领域核验通过（${res.passed}/${res.total}）` : `领域核验发现 ${res.failed} 项缺陷`,
        res.ok ? "success" : "error",
      );
    } catch (err) {
      notify(err instanceof Error ? err.message : "运行领域验证器失败", "error");
    } finally {
      setRunningVerify(false);
    }
  };

  const handleSimulateApproval = (rule: CapabilityRuleItem) => {
    if (!session) return;
    const taskId = latestTask?.task_id ?? "task_demo_1";
    const envelope = buildDemoApprovalEnvelope(session.session_id, taskId, rule);
    dispatch({ type: "INGEST_ENVELOPE", envelope });
    onOpenChange(false);
    notify(`已触发「${rule.id}」审批挂起，请在主画布确认或拒绝`, "info");
  };

  const counts = governance?.capabilities.counts;

  return (
    <Modal
      open={open}
      onOpenChange={onOpenChange}
      size="md"
      style={{ "--lg-modal-width": "860px" } as CSSProperties}
    >
      <Modal.Header>
        <div className="flex items-center gap-2.5 min-w-0">
          <ShieldCheck size={17} style={{ color: "var(--accent)" }} />
          <Modal.Title>能力分级门禁与领域验证器</Modal.Title>
        </div>
        <div className="flex items-center gap-2">
          <Button
            size="sm"
            icon={<RefreshCw />}
            loading={loading}
            aria-label="刷新治理规则"
            onClick={() => void loadGovernance()}
          />
          <Modal.Close />
        </div>
      </Modal.Header>

      <Modal.Body>
        {loading && !governance ? (
          <div className="py-12 flex justify-center">
            <Spinner aria-label="加载治理策略" />
          </div>
        ) : !governance ? (
          <div className="py-10 text-center text-[13px]" style={{ color: "var(--ink-muted)" }}>
            请先选择或创建绑定工作区的会话
          </div>
        ) : (
          <div className="space-y-4">
            <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5">
              {[
                { label: "Verified · 自动放行", value: counts?.verified ?? 0, color: "var(--status-pass)" },
                { label: "Pilot · 人工确认", value: counts?.pilot ?? 0, color: "var(--accent)" },
                { label: "Reference · 强复核", value: counts?.reference_only ?? 0, color: "var(--amber)" },
                { label: "Blocked · 硬阻断", value: counts?.not_implemented ?? 0, color: "var(--coral)" },
              ].map((stat) => (
                <div key={stat.label} className="tahoe-card px-3 py-2.5">
                  <div className="text-[11px]" style={{ color: "var(--ink-muted)" }}>
                    {stat.label}
                  </div>
                  <div className="text-[20px] font-semibold font-mono-tabular leading-tight mt-0.5" style={{ color: stat.color }}>
                    {stat.value}
                  </div>
                </div>
              ))}
            </div>

            <div className="flex justify-start">
              <SegmentedControl
                aria-label="切换能力门禁或验证器视图"
                items={MODAL_TABS}
                value={tab}
                onValueChange={setTab}
              />
            </div>

            <div className="max-h-[54vh] overflow-y-auto pr-1">
              {tab === "capabilities" ? (
                <CapabilitiesMatrixPane
                  capabilities={governance.capabilities}
                  tierFilter={tierFilter}
                  onChangeFilter={setTierFilter}
                  sessionMode={state.mode}
                  demoMode={state.demoMode}
                  onSimulateApproval={handleSimulateApproval}
                />
              ) : (
                <VerifiersLoopPane
                  verifiers={governance.verifiers}
                  runResult={verifyResult}
                  running={runningVerify}
                  onRunAll={() => void handleRunVerifiers()}
                />
              )}
            </div>
          </div>
        )}
      </Modal.Body>

      <Modal.Footer>
        <div className="flex-1 text-[11.5px] font-mono-tabular truncate" style={{ color: "var(--ink-muted)" }}>
          {governance ? `工作区：${governance.workspace}` : ""}
        </div>
        <Modal.Close>关闭</Modal.Close>
      </Modal.Footer>
    </Modal>
  );
}
