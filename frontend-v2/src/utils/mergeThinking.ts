import type { ApprovalRequestItem, EventEnvelope } from "../types/protocol";

export interface MergedThinkingData {
  text: string;
  phase: string;
  done: boolean;
  parts: number;
  seq_from: number;
  seq_to: number;
  ui_merged: true;
  [key: string]: unknown;
}

/**
 * View-layer aggregation that merges adjacent streaming `thinking` delta events
 * within the same turn & phase without mutating raw store history.
 */
export function mergeThinkingEnvelopes(envelopes: EventEnvelope[]): EventEnvelope[] {
  const out: EventEnvelope[] = [];
  let open: EventEnvelope | null = null;
  let openData: MergedThinkingData | null = null;

  const flush = () => {
    if (open && openData) {
      out.push({
        ...open,
        event: {
          ...open.event,
          seq: openData.seq_from,
          data: { ...openData },
        },
      });
    }
    open = null;
    openData = null;
  };

  for (const env of envelopes) {
    if (env.event.type !== "thinking") {
      flush();
      out.push(env);
      continue;
    }

    const d = env.event.data ?? {};
    if (d.ui_merged) {
      flush();
      out.push(env);
      continue;
    }

    const text = String(d.text ?? d.content ?? "");
    const phase = String(d.phase ?? "");
    const done = Boolean(d.done);

    if (!text) {
      if (done && open && openData) {
        openData.done = true;
        openData.seq_to = env.event.seq;
        flush();
      }
      continue;
    }

    if (open && openData && open.event.turn === env.event.turn && openData.phase === phase) {
      openData.text += text;
      openData.parts += 1;
      openData.seq_to = env.event.seq;
      if (done) openData.done = true;
    } else {
      flush();
      open = env;
      openData = {
        text,
        phase,
        done,
        parts: 1,
        seq_from: env.event.seq,
        seq_to: env.event.seq,
        ui_merged: true,
      };
    }

    if (done) flush();
  }

  flush();
  return out;
}

/** Extracts currently unresolved approval requests from a task's event stream. */
export function extractPendingApprovals(envelopes: EventEnvelope[]): ApprovalRequestItem[] {
  const pending = new Map<string, ApprovalRequestItem>();
  for (const env of envelopes) {
    const { type, data, ts } = env.event;
    if (type === "approval.request") {
      const id = String(data.approval_id ?? "");
      if (!id) continue;
      pending.set(id, {
        approval_id: id,
        task_id: env.task_id,
        tool: String(data.tool ?? "tool"),
        args: (data.args ?? {}) as Record<string, unknown>,
        risk: String(data.risk ?? "exec"),
        action: String(data.action ?? ""),
        target: String(data.target ?? ""),
        impact: String(data.impact ?? ""),
        preview: String(data.preview ?? ""),
        turn: Number(data.turn ?? env.event.turn ?? 0),
        created_at: Number(data.created_at ?? ts),
      });
    } else if (type === "approval.decision" || type === "approval.expired") {
      const id = String(data.approval_id ?? "");
      if (id) pending.delete(id);
    }
  }
  return [...pending.values()];
}
