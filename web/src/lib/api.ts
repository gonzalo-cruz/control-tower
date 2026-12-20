import type {
  AblationResponse,
  ApiHealthResponse,
  BranchListResponseApi,
  ChaosReportResponse,
  ContractPageMetadataApi,
  ControlTowerSseEvent,
  HitlPayloadApiResponse,
  HitlResumeRequestBody,
  FeedFreshnessReportResponse,
  LakehouseDeltaDiffResponse,
  LakehouseHealthResponse,
  NetworkTelemetryResponse,
  MedallionFlowResponse,
  QuarantineRecordsResponse,
  ScenarioId,
  StructuredUnlockActionPayload,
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

export interface ApiRequestOptions {
  signal?: AbortSignal;
  adminApiKey?: string;
}

function normalizeRequestOptions(
  input?: AbortSignal | ApiRequestOptions,
): ApiRequestOptions {
  if (!input) {
    return {};
  }
  if (typeof AbortSignal !== "undefined" && input instanceof AbortSignal) {
    return { signal: input };
  }
  return input as ApiRequestOptions;
}

export function fetchApiHealth(signal?: AbortSignal): Promise<ApiHealthResponse> {
  return fetchJson<ApiHealthResponse>("/health", { signal });
}

export function fetchLakehouseHealth(
  options?: AbortSignal | ApiRequestOptions,
): Promise<LakehouseHealthResponse> {
  const { signal, adminApiKey } = normalizeRequestOptions(options);
  return fetchJson<LakehouseHealthResponse>("/lakehouse/health", {
    signal,
    adminApiKey,
  });
}

export function fetchNetworkTelemetry(
  options?: AbortSignal | ApiRequestOptions,
): Promise<NetworkTelemetryResponse> {
  const { signal, adminApiKey } = normalizeRequestOptions(options);
  return fetchJson<NetworkTelemetryResponse>("/network/telemetry", {
    signal,
    adminApiKey,
  });
}

export function fetchDeltaDiff(
  signal?: AbortSignal,
): Promise<LakehouseDeltaDiffResponse> {
  return fetchJson<LakehouseDeltaDiffResponse>("/lakehouse/delta-diff", { signal });
}

export function fetchMedallionFlow(
  signal?: AbortSignal,
): Promise<MedallionFlowResponse> {
  return fetchJson<MedallionFlowResponse>("/lakehouse/medallion", { signal });
}

export function fetchLakehouseFeeds(
  signal?: AbortSignal,
): Promise<FeedFreshnessReportResponse> {
  return fetchJson<FeedFreshnessReportResponse>("/lakehouse/feeds", { signal });
}

export function fetchQuarantineRecords(params?: {
  limit?: number;
  sourceTable?: string;
  rejectionRule?: string;
  signal?: AbortSignal;
}): Promise<QuarantineRecordsResponse> {
  const query = new URLSearchParams();
  if (params?.limit !== undefined) {
    query.set("limit", String(params.limit));
  }
  if (params?.sourceTable) {
    query.set("source_table", params.sourceTable);
  }
  if (params?.rejectionRule) {
    query.set("rejection_rule", params.rejectionRule);
  }
  const suffix = query.toString();
  return fetchJson<QuarantineRecordsResponse>(
    `/lakehouse/quarantine/records${suffix ? `?${suffix}` : ""}`,
    { signal: params?.signal },
  );
}

export function fetchAblation(
  split: "dev" | "golden" = "dev",
  signal?: AbortSignal,
): Promise<AblationResponse> {
  return fetchJson<AblationResponse>(`/ablation?split=${encodeURIComponent(split)}`, {
    signal,
  });
}

export function fetchChaosReport(
  signal?: AbortSignal,
): Promise<ChaosReportResponse> {
  return fetchJson<ChaosReportResponse>("/chaos", { signal });
}

export function getContractPageImageUrl(
  pdfId: string,
  pageNumber: number,
  dpi?: number,
): string {
  const safePdf = encodeURIComponent(pdfId);
  const query = dpi !== undefined ? `?dpi=${encodeURIComponent(String(dpi))}` : "";
  return `${getApiBaseUrl()}/contracts/${safePdf}/page/${pageNumber}${query}`;
}

export function fetchContractPageMetadata(
  pdfId: string,
  pageNumber: number,
  options?: {
    dpi?: number;
    adminApiKey?: string;
    signal?: AbortSignal;
  },
): Promise<ContractPageMetadataApi> {
  const safePdf = encodeURIComponent(pdfId);
  const query =
    options?.dpi !== undefined
      ? `?dpi=${encodeURIComponent(String(options.dpi))}`
      : "";
  return fetchJson<ContractPageMetadataApi>(
    `/contracts/${safePdf}/page/${pageNumber}/metadata${query}`,
    {
      adminApiKey: options?.adminApiKey,
      signal: options?.signal,
    },
  );
}

export async function fetchContractPageBlob(
  pdfId: string,
  pageNumber: number,
  options?: {
    dpi?: number;
    adminApiKey?: string;
    signal?: AbortSignal;
  },
): Promise<{ blob: Blob; pdfSha256: string | null }> {
  const headers: Record<string, string> = {
    Accept: "image/png",
  };
  if (options?.adminApiKey) {
    headers["X-Admin-Key"] = options.adminApiKey;
  }
  const response = await fetch(
    getContractPageImageUrl(pdfId, pageNumber, options?.dpi),
    {
      method: "GET",
      headers,
      signal: options?.signal,
      cache: "no-store",
    },
  );
  if (!response.ok) {
    const detail = await response.text().catch(() => response.statusText);
    throw new ApiClientError(response.status, detail || response.statusText);
  }
  return {
    blob: await response.blob(),
    pdfSha256: response.headers.get("X-PDF-SHA256"),
  };
}

export function fetchIncidentBranches(
  incidentId: string,
  threadId: string,
  adminApiKey?: string,
  signal?: AbortSignal,
): Promise<BranchListResponseApi> {
  return fetchJson<BranchListResponseApi>(
    `/incidents/${encodeURIComponent(incidentId)}/branches/${encodeURIComponent(threadId)}`,
    { adminApiKey, signal },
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
  const uniqueThreadId =
    params.threadId ??
    `thread-${params.incidentId}-${Date.now().toString(36)}-${Math.random()
      .toString(36)
      .slice(2, 6)}`;
  const body: Record<string, unknown> = {
    thread_id: uniqueThreadId,
    branch_id: params.branchId ?? "v1",
  };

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
  branchId?: string;
  nlConstraint?: string;
  pendingNlConstraints?: string[];
  structuredUnlockAction?: StructuredUnlockActionPayload;
  unlockWaiverId?: string;
  forkReason?: string;
  inheritNlConstraints?: boolean;
  unlockMoveType?: string;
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
  if (params.branchId) {
    body.branch_id = params.branchId;
  }
  if (params.nlConstraint) {
    body.nl_command = params.nlConstraint;
  }
  if (params.pendingNlConstraints && params.pendingNlConstraints.length > 0) {
    body.pending_nl_constraints = params.pendingNlConstraints;
  }
  if (params.structuredUnlockAction) {
    const action: Record<string, string> = {
      move_type: params.structuredUnlockAction.move_type,
    };
    if (params.structuredUnlockAction.unlock_id) {
      action.unlock_id = params.structuredUnlockAction.unlock_id;
    }
    if (params.structuredUnlockAction.clause_id) {
      action.clause_id = params.structuredUnlockAction.clause_id;
    }
    body.structured_unlock_action = action;
  } else if (params.unlockWaiverId) {
    body.structured_unlock_action = {
      move_type: params.unlockMoveType ?? "APPLY_WAIVER",
      unlock_id: params.unlockWaiverId,
    };
  }
  if (params.forkReason) {
    body.fork_reason = params.forkReason;
  }
  if (params.inheritNlConstraints) {
    body.inherit_nl_constraints = true;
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
