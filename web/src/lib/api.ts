import type {
  ApiHealthResponse,
  ControlTowerSseEvent,
  HitlPayloadApiResponse,
  HitlResumeRequestBody,
  LakehouseHealthResponse,
  ScenarioId,
  ThreadStateApiResponse,
} from "@/types/control-tower";
import { streamControlTowerEvents } from "@/lib/sse";

const DEFAULT_API_BASE = "http://localhost:8000";

export function getApiBaseUrl(): string {
  const configured = process.env.NEXT_PUBLIC_API_URL?.trim();
  return (configured && configured.length > 0 ? configured : DEFAULT_API_BASE).replace(
    /\/+$/,
    "",
  );
}

export class ApiClientError extends Error {
  readonly status: number;
  readonly detail: string;

  constructor(status: number, detail: string) {
    super(`API HTTP ${status}: ${detail}`);
    this.name = "ApiClientError";
    this.status = status;
    this.detail = detail;
  }
}

async function fetchJson<T>(
  path: string,
  options?: {
    method?: "GET" | "POST";
    body?: unknown;
    adminApiKey?: string;
    signal?: AbortSignal;
  },
): Promise<T> {
  const headers: Record<string, string> = {
    Accept: "application/json",
  };
  if (options?.body !== undefined) {
    headers["Content-Type"] = "application/json";
  }
  if (options?.adminApiKey) {
    headers["X-Admin-Key"] = options.adminApiKey;
  }

  const response = await fetch(`${getApiBaseUrl()}${path}`, {
    method: options?.method ?? "GET",
    headers,
    body: options?.body !== undefined ? JSON.stringify(options.body) : undefined,
    signal: options?.signal,
    cache: "no-store",
  });

  if (!response.ok) {
    const detail = await response.text().catch(() => response.statusText);
    throw new ApiClientError(response.status, detail || response.statusText);
  }

  return (await response.json()) as T;
}

export function fetchApiHealth(signal?: AbortSignal): Promise<ApiHealthResponse> {
  return fetchJson<ApiHealthResponse>("/health", { signal });
}

export function fetchLakehouseHealth(
  signal?: AbortSignal,
): Promise<LakehouseHealthResponse> {
  return fetchJson<LakehouseHealthResponse>("/lakehouse/health", { signal });
}

export function getContractPageImageUrl(pdfId: string, pageNumber: number): string {
  const safePdf = encodeURIComponent(pdfId);
  return `${getApiBaseUrl()}/contracts/${safePdf}/page/${pageNumber}`;
}

export function fetchPendingHitl(params: {
  incidentId: string;
  threadId: string;
  branchId?: string | null;
  adminApiKey?: string;
  signal?: AbortSignal;
}): Promise<HitlPayloadApiResponse> {
  const query = params.branchId
    ? `?branch_id=${encodeURIComponent(params.branchId)}`
    : "";
  return fetchJson<HitlPayloadApiResponse>(
    `/incidents/${encodeURIComponent(params.incidentId)}/hitl/${encodeURIComponent(
      params.threadId,
    )}${query}`,
    {
      adminApiKey: params.adminApiKey,
      signal: params.signal,
    },
  );
}

export function fetchThreadState(params: {
  incidentId: string;
  threadId: string;
  branchId?: string | null;
  adminApiKey?: string;
  signal?: AbortSignal;
}): Promise<ThreadStateApiResponse> {
  const query = params.branchId
    ? `?branch_id=${encodeURIComponent(params.branchId)}`
    : "";
  return fetchJson<ThreadStateApiResponse>(
    `/incidents/${encodeURIComponent(params.incidentId)}/state/${encodeURIComponent(
      params.threadId,
    )}${query}`,
    {
      adminApiKey: params.adminApiKey,
      signal: params.signal,
    },
  );
}

export function openScenarioSseStream(params: {
  scenarioId?: ScenarioId;
  incidentId: string;
  threadId?: string;
  branchId?: string;
  mode: "replay" | "live";
  adminApiKey?: string;
  signal?: AbortSignal;
  onOpen?: () => void;
  onEvent: (event: ControlTowerSseEvent) => void;
  onError?: (error: Error) => void;
  onComplete?: () => void;
}) {
  const body: Record<string, string> = {
    branch_id: params.branchId ?? "v1",
  };
  if (params.threadId) {
    body.thread_id = params.threadId;
  }
  return streamControlTowerEvents({
    url: `${getApiBaseUrl()}/incidents/${encodeURIComponent(params.incidentId)}/run`,
    method: "POST",
    body,
    adminApiKey: params.mode === "live" ? params.adminApiKey : undefined,
    signal: params.signal,
    onOpen: params.onOpen,
    onEvent: params.onEvent,
    onError: params.onError,
    onComplete: params.onComplete,
  });
}

export function openTimeTravelForkStream(params: {
  incidentId: string;
  threadId: string;
  parentBranchId?: string;
  nlConstraint?: string;
  unlockWaiverId?: string;
  structuredUnlockAction?: {
    move_type: "APPLY_WAIVER" | "INVOKE_FORCE_MAJEURE" | "SPOT_CHARTER";
    unlock_id?: string;
    clause_id?: string;
  };
  mode: "replay" | "live";
  adminApiKey?: string;
  signal?: AbortSignal;
  onOpen?: () => void;
  onEvent: (event: ControlTowerSseEvent) => void;
  onError?: (error: Error) => void;
  onComplete?: () => void;
}) {
  const body: Record<string, unknown> = {
    thread_id: params.threadId,
    parent_branch_id: params.parentBranchId ?? "v1",
  };
  if (params.nlConstraint) {
    body.nl_command = params.nlConstraint;
  }
  if (params.structuredUnlockAction) {
    body.structured_unlock_action = params.structuredUnlockAction;
  }
  return streamControlTowerEvents({
    url: `${getApiBaseUrl()}/incidents/${encodeURIComponent(params.incidentId)}/time-travel`,
    method: "POST",
    body,
    adminApiKey: params.mode === "live" ? params.adminApiKey : undefined,
    signal: params.signal,
    onOpen: params.onOpen,
    onEvent: params.onEvent,
    onError: params.onError,
    onComplete: params.onComplete,
  });
}

export function openHitlResumeStream(params: {
  incidentId: string;
  threadId: string;
  request: HitlResumeRequestBody;
  mode: "replay" | "live";
  adminApiKey?: string;
  signal?: AbortSignal;
  onOpen?: () => void;
  onEvent: (event: ControlTowerSseEvent) => void;
  onError?: (error: Error) => void;
  onComplete?: () => void;
}) {
  return streamControlTowerEvents({
    url: `${getApiBaseUrl()}/incidents/${encodeURIComponent(
      params.incidentId,
    )}/hitl/${encodeURIComponent(params.threadId)}/resume`,
    method: "POST",
    body: params.request,
    adminApiKey: params.mode === "live" ? params.adminApiKey : undefined,
    signal: params.signal,
    onOpen: params.onOpen,
    onEvent: params.onEvent,
    onError: params.onError,
    onComplete: params.onComplete,
  });
}
