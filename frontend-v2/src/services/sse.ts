import type { EventEnvelope } from "../types/protocol";
import { API_BASE, getAuthHeaders } from "./api";

export interface SseFrame {
  id?: string;
  event: string;
  data: string;
}

/** Zero-whitelist SSE frame parser so future backend events never drop silently. */
export function parseSseBlock(block: string): SseFrame | null {
  let id: string | undefined;
  let event = "message";
  const dataLines: string[] = [];

  for (const rawLine of block.split(/\r?\n/)) {
    if (!rawLine || rawLine.startsWith(":")) continue;
    const idx = rawLine.indexOf(":");
    const field = idx >= 0 ? rawLine.slice(0, idx).trim() : rawLine.trim();
    const val = idx >= 0 ? rawLine.slice(idx + 1).replace(/^ /, "") : "";
    if (field === "id") id = val;
    else if (field === "event") event = val;
    else if (field === "data") dataLines.push(val);
  }

  if (dataLines.length === 0) return null;
  return { id, event, data: dataLines.join("\n") };
}

export interface StreamHandlers {
  onEnvelope: (env: EventEnvelope) => void;
  onGap?: (info: Record<string, unknown>) => void;
  onStateChange?: (state: "connecting" | "live" | "reconnecting" | "offline") => void;
}

export function subscribeGlobalStream(handlers: StreamHandlers, initialSince = 0): () => void {
  let closed = false;
  let lastId = initialSince;
  let controller: AbortController | null = null;
  let retryMs = 1000;

  async function connect() {
    while (!closed) {
      handlers.onStateChange?.(lastId > 0 ? "reconnecting" : "connecting");
      controller = new AbortController();
      try {
        const res = await fetch(`${API_BASE}/api/stream?since=${lastId}`, {
          headers: {
            Accept: "text/event-stream",
            ...(lastId > 0 ? { "Last-Event-ID": String(lastId) } : {}),
            ...getAuthHeaders(),
          },
          signal: controller.signal,
        });
        if (!res.ok || !res.body) {
          throw new Error(`SSE HTTP ${res.status}`);
        }
        retryMs = 1000;
        handlers.onStateChange?.("live");

        const reader = res.body.getReader();
        const decoder = new TextDecoder();
        let buffer = "";

        while (!closed) {
          const { done, value } = await reader.read();
          if (done) break;
          buffer += decoder.decode(value, { stream: true });
          const parts = buffer.split(/\r?\n\r?\n/);
          buffer = parts.pop() ?? "";
          for (const part of parts) {
            const frame = parseSseBlock(part);
            if (!frame) continue;
            if (frame.id) {
              const num = Number(frame.id);
              if (Number.isFinite(num) && num > lastId) lastId = num;
            }
            let parsed: Record<string, unknown>;
            try {
              parsed = JSON.parse(frame.data) as Record<string, unknown>;
            } catch {
              continue;
            }
            if (frame.event === "stream.gap") {
              handlers.onGap?.(parsed);
              continue;
            }
            if (parsed.event && typeof parsed.task_id === "string") {
              const env = parsed as unknown as EventEnvelope;
              if (env.id > lastId) lastId = env.id;
              handlers.onEnvelope(env);
            }
          }
        }
      } catch {
        if (closed) break;
        handlers.onStateChange?.("offline");
        await new Promise((r) => setTimeout(r, retryMs));
        retryMs = Math.min(retryMs * 1.8, 12000);
      }
    }
  }

  void connect();

  return () => {
    closed = true;
    controller?.abort();
  };
}
