import type {
  ControlTowerSseEvent,
  ControlTowerSseEventName,
} from "@/types/control-tower";

const KNOWN_EVENTS: ReadonlySet<ControlTowerSseEventName> = new Set([
  "run_started",
  "node_started",
  "node_completed",
  "contradiction_detected",
  "pareto_ready",
  "unlock_moves_ready",
  "interrupt_waiting",
  "fork_created",
  "erp_committed",
  "run_completed",
  "error",
]);

export interface SseStreamOptions {
  url: string;
  method?: "GET" | "POST";
  body?: unknown;
  headers?: Record<string, string>;
  adminApiKey?: string;
  signal?: AbortSignal;
  /** Reconnect automatically on transient drop for GET streams only. */
  maxRetries?: number;
  retryDelayMs?: number;
  onOpen?: () => void;
  onEvent: (event: ControlTowerSseEvent) => void;
  onError?: (error: Error) => void;
  onComplete?: () => void;
}

export interface ParsedSseFrame {
  eventName: string | null;
  id: string | null;
  retryMs: number | null;
  data: string;
}

/**
 * Pure incremental parser for Server-Sent Events frames separated by blank lines.
 * Supports LF and CRLF delimiters and multi-line `data:` payloads.
 */
export function parseSseFrame(rawBlock: string): ParsedSseFrame | null {
  const lines = rawBlock.split(/\r?\n/);
  let eventName: string | null = null;
  let id: string | null = null;
  let retryMs: number | null = null;
  const dataLines: string[] = [];

  for (const line of lines) {
    if (!line || line.startsWith(":")) {
      continue;
    }
    const colonIdx = line.indexOf(":");
    const field = colonIdx === -1 ? line : line.slice(0, colonIdx);
    const rawValue = colonIdx === -1 ? "" : line.slice(colonIdx + 1);
    const value = rawValue.startsWith(" ") ? rawValue.slice(1) : rawValue;

    switch (field) {
      case "event":
        eventName = value;
        break;
      case "data":
        dataLines.push(value);
        break;
      case "id":
        if (!value.includes("\0")) {
          id = value;
        }
        break;
      case "retry": {
        const parsed = Number.parseInt(value, 10);
        if (Number.isFinite(parsed) && parsed >= 0) {
          retryMs = parsed;
        }
        break;
      }
      default:
        break;
    }
  }

  if (dataLines.length === 0 && eventName === null) {
    return null;
  }

  return {
    eventName,
    id,
    retryMs,
    data: dataLines.join("\n"),
  };
}

/**
 * Narrow an incoming parsed SSE frame into a strongly-typed ControlTowerSseEvent.
 */
export function decodeControlTowerEvent(
  frame: ParsedSseFrame,
): ControlTowerSseEvent | null {
  if (!frame.data.trim()) {
    return null;
  }

  let parsed: unknown;
  try {
    parsed = JSON.parse(frame.data);
  } catch {
    return {
      event: "error",
      incident_id: "unknown",
      branch_id: "v1",
      timestamp_utc: new Date().toISOString(),
      code: "SSE_MALFORMED_JSON",
      message: "Received non-JSON SSE payload from backend stream.",
      recoverable: true,
    };
  }

  if (typeof parsed !== "object" || parsed === null) {
    return null;
  }

  const record = parsed as Record<string, unknown>;
  const candidateEvent =
    (typeof frame.eventName === "string" && frame.eventName) ||
    (typeof record.event === "string" && record.event) ||
    (typeof record.type === "string" && record.type) ||
    "";

  if (!KNOWN_EVENTS.has(candidateEvent as ControlTowerSseEventName)) {
    return null;
  }

  const timestamp =
    typeof record.timestamp_utc === "string"
      ? record.timestamp_utc
      : typeof record.timestamp === "string"
        ? record.timestamp
        : new Date().toISOString();
  let streamId =
    typeof record.stream_id === "string" && record.stream_id
      ? record.stream_id
      : undefined;
  let seq =
    typeof record.seq === "number"
      ? record.seq
      : typeof record.sequence === "number"
        ? record.sequence
        : undefined;

  if (frame.id && (!streamId || seq === undefined)) {
    const sep = frame.id.lastIndexOf(":");
    if (sep > 0) {
      const idStream = frame.id.slice(0, sep);
      const idSeq = Number.parseInt(frame.id.slice(sep + 1), 10);
      if (idStream && Number.isInteger(idSeq) && idSeq >= 1) {
        streamId = streamId ?? idStream;
        seq = seq ?? idSeq;
      }
    }
  }

  const normalized: Record<string, unknown> = {
    incident_id: typeof record.incident_id === "string" ? record.incident_id : "unknown",
    branch_id: typeof record.branch_id === "string" ? record.branch_id : "v1",
    timestamp_utc: timestamp,
    timestamp,
    ...record,
    ...(streamId ? { stream_id: streamId } : {}),
    ...(seq !== undefined ? { seq, sequence: seq } : {}),
    event: candidateEvent,
  };

  return normalized as unknown as ControlTowerSseEvent;
}

/**
 * Fetch-based typed SSE stream runner supporting POST bodies and X-Admin-Key headers.
 * Returns a cancel handle so callers can cleanly abort streams on unmount or re-fork.
 */
export function streamControlTowerEvents(options: SseStreamOptions): {
  cancel: () => void;
  done: Promise<void>;
} {
  const internalController = new AbortController();
  const method = options.method ?? "GET";
  const maxRetries = method === "GET" ? (options.maxRetries ?? 2) : 0;
  let retryDelayMs = options.retryDelayMs ?? 1200;
  let lastEventId: string | null = null;

  const abortFromExternal = () => internalController.abort();
  if (options.signal) {
    if (options.signal.aborted) {
      internalController.abort();
    } else {
      options.signal.addEventListener("abort", abortFromExternal, { once: true });
    }
  }

  const run = async (): Promise<void> => {
    let attempt = 0;

    while (!internalController.signal.aborted) {
      try {
        const requestHeaders: Record<string, string> = {
          Accept: "text/event-stream",
          ...options.headers,
        };
        if (options.body !== undefined) {
          requestHeaders["Content-Type"] = "application/json";
        }
        if (options.adminApiKey) {
          requestHeaders["X-Admin-Key"] = options.adminApiKey;
        }
        if (lastEventId) {
          requestHeaders["Last-Event-ID"] = lastEventId;
        }

        const response = await fetch(options.url, {
          method,
          headers: requestHeaders,
          body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
          signal: internalController.signal,
          cache: "no-store",
        });

        if (!response.ok) {
          const errorText = await response.text().catch(() => "");
          throw new Error(
            `SSE endpoint returned HTTP ${response.status}${
              errorText ? `: ${errorText.slice(0, 160)}` : ""
            }`,
          );
        }

        if (!response.body) {
          throw new Error("SSE response body is unavailable in this runtime.");
        }

        options.onOpen?.();

        const reader = response.body.getReader();
        const decoder = new TextDecoder("utf-8");
        let buffer = "";

        while (true) {
          const { done, value } = await reader.read();
          if (done) {
            break;
          }
          buffer += decoder.decode(value, { stream: true });
          const frames = buffer.split(/\r?\n\r?\n/);
          buffer = frames.pop() ?? "";

          for (const rawBlock of frames) {
            const parsedFrame = parseSseFrame(rawBlock);
            if (!parsedFrame) {
              continue;
            }
            if (parsedFrame.id) {
              lastEventId = parsedFrame.id;
            }
            if (parsedFrame.retryMs !== null) {
              retryDelayMs = parsedFrame.retryMs;
            }
            const decoded = decodeControlTowerEvent(parsedFrame);
            if (decoded) {
              options.onEvent(decoded);
            }
          }
        }

        if (buffer.trim()) {
          const trailing = parseSseFrame(buffer);
          const decoded = trailing ? decodeControlTowerEvent(trailing) : null;
          if (decoded) {
            options.onEvent(decoded);
          }
        }

        options.onComplete?.();
        return;
      } catch (err) {
        if (internalController.signal.aborted) {
          return;
        }
        const error = err instanceof Error ? err : new Error(String(err));
        if (attempt < maxRetries) {
          attempt += 1;
          await new Promise<void>((resolve) => {
            const timer = setTimeout(resolve, retryDelayMs * attempt);
            internalController.signal.addEventListener(
              "abort",
              () => {
                clearTimeout(timer);
                resolve();
              },
              { once: true },
            );
          });
          continue;
        }
        options.onError?.(error);
        return;
      }
    }
  };

  const done = run().finally(() => {
    options.signal?.removeEventListener("abort", abortFromExternal);
  });

  return {
    cancel: () => internalController.abort(),
    done,
  };
}
