import type {
  AblationResponse,
  ApiHealthResponse,
  ChaosReportResponse,
  ControlTowerSseEvent,
  FeedFreshnessReportResponse,
  LakehouseDeltaDiffResponse,
  LakehouseHealthResponse,
  MedallionFlowResponse,
  QuarantineRecordsResponse,
  ScenarioId,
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

export function getContractPageImageUrl(pdfId: string, pageNumber: number): string {
  const safePdf = encodeURIComponent(pdfId);
  return `${getApiBaseUrl()}/contracts/${safePdf}/page/${pageNumber}`;
}

export function openScenarioSseStream(params: {
  scenarioId: ScenarioId;
  incidentId: string;
  mode: "replay" | "live";
  adminApiKey?: string;
  signal?: AbortSignal;
  onOpen?: () => void;
  onEvent: (event: ControlTowerSseEvent) => void;
  onError?: (error: Error) => void;
  onComplete?: () => void;
}) {
  return streamControlTowerEvents({
    url: `${getApiBaseUrl()}/incidents/${encodeURIComponent(params.incidentId)}/stream`,
    method: "POST",
    body: {
      scenario_id: params.scenarioId,
      mode: params.mode,
    },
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
  nlConstraint?: string;
  unlockWaiverId?: string;
  mode: "replay" | "live";
  adminApiKey?: string;
  signal?: AbortSignal;
  onOpen?: () => void;
  onEvent: (event: ControlTowerSseEvent) => void;
  onError?: (error: Error) => void;
  onComplete?: () => void;
}) {
  return streamControlTowerEvents({
    url: `${getApiBaseUrl()}/incidents/${encodeURIComponent(params.incidentId)}/time-travel`,
    method: "POST",
    body: {
      thread_id: params.threadId,
      nl_constraint: params.nlConstraint ?? null,
      unlock_waiver_id: params.unlockWaiverId ?? null,
      mode: params.mode,
    },
    adminApiKey: params.mode === "live" ? params.adminApiKey : undefined,
    signal: params.signal,
    onOpen: params.onOpen,
    onEvent: params.onEvent,
    onError: params.onError,
    onComplete: params.onComplete,
  });
}
