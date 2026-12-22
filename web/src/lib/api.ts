import type {
  AblationResponse,
  ApiHealthResponse,
  BranchListResponseApi,
  ChaosReportResponse,
  ContractPageMetadataApi,
  ControlTowerSseEvent,
  CopilotAnswerResponse,
  CopilotAskRequestBody,
  HitlPayloadApiResponse,
  HitlResumeRequestBody,
  FeedFreshnessReportResponse,
  LakehouseDeltaDiffResponse,
  LakehouseHealthResponse,
  NetworkTelemetryResponse,
  NodeAuditResponse,
  MedallionFlowResponse,
  PostMortemDownloadReceipt,
  QuarantineRecordsResponse,
  RiskEnvelopeFrame,
  RiskScenarioFrame,
  ScenarioId,
  SimEventBatchSummary,
  SimEventsRequestBody,
  StochasticEvent,
  StructuredUnlockActionPayload,
  ThreadStateApiResponse,
  WatchdogDecisionResult,
  WatchdogRecommendationListResponse,
  WatchdogScanResult,
  WhatIfRequestBody,
  WhatIfResponse,
  WhyThisPlanReport,
} from "@/types/control-tower";
import { parseSseFrame, streamControlTowerEvents } from "@/lib/sse";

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

/* --- v2.0 API Clients: Watchdog (V20-03), Risk Envelope SSE (V20-02), What-If / Why / Post-mortem (V20-05) --- */

export function fetchWatchdogRecommendations(params?: {
  status?: "pending" | "approved" | "rejected";
  limit?: number;
  adminApiKey?: string;
  signal?: AbortSignal;
}): Promise<WatchdogRecommendationListResponse> {
  const query = new URLSearchParams();
  if (params?.status) {
    query.set("status", params.status);
  }
  if (params?.limit !== undefined) {
    query.set("limit", String(params.limit));
  }
  const suffix = query.toString();
  return fetchJson<WatchdogRecommendationListResponse>(
    `/watchdog/recommendations${suffix ? `?${suffix}` : ""}`,
    {
      adminApiKey: params?.adminApiKey,
      signal: params?.signal,
    },
  );
}

export function triggerWatchdogScan(params?: {
  adminApiKey?: string;
  signal?: AbortSignal;
}): Promise<WatchdogScanResult> {
  return fetchJson<WatchdogScanResult>("/watchdog/scan", {
    method: "POST",
    body: {},
    adminApiKey: params?.adminApiKey,
    signal: params?.signal,
  });
}

export function openWatchdogApproveStream(params: {
  recommendationId: string;
  actor: string;
  mode: "replay" | "live";
  adminApiKey?: string;
  signal?: AbortSignal;
  onOpen?: () => void;
  onEvent: (event: ControlTowerSseEvent) => void;
  onError?: (error: Error) => void;
  onComplete?: () => void;
}) {
  return streamControlTowerEvents({
    url: `${getApiBaseUrl()}/watchdog/recommendations/${encodeURIComponent(
      params.recommendationId,
    )}/approve`,
    method: "POST",
    body: { actor: params.actor },
    adminApiKey: params.mode === "live" ? params.adminApiKey : undefined,
    signal: params.signal,
    onOpen: params.onOpen,
    onEvent: params.onEvent,
    onError: params.onError,
    onComplete: params.onComplete,
  });
}

export function rejectWatchdogRecommendation(params: {
  recommendationId: string;
  actor: string;
  reason: string;
  adminApiKey?: string;
  signal?: AbortSignal;
}): Promise<WatchdogDecisionResult> {
  return fetchJson<WatchdogDecisionResult>(
    `/watchdog/recommendations/${encodeURIComponent(params.recommendationId)}/reject`,
    {
      method: "POST",
      body: {
        actor: params.actor,
        reason: params.reason,
      },
      adminApiKey: params.adminApiKey,
      signal: params.signal,
    },
  );
}

export function openRiskEnvelopeStream(params: {
  incidentId: string;
  seed?: number;
  scenario?: string;
  eventRate?: number;
  nScenarios?: number;
  threadId?: string | null;
  branchId?: string | null;
  adminApiKey?: string;
  signal?: AbortSignal;
  onScenario: (frame: RiskScenarioFrame) => void;
  onCompleted: (frame: RiskEnvelopeFrame) => void;
  onError?: (error: Error) => void;
}): { cancel: () => void; done: Promise<void> } {
  const controller = new AbortController();
  const abortFromExternal = () => controller.abort();
  if (params.signal) {
    if (params.signal.aborted) {
      controller.abort();
    } else {
      params.signal.addEventListener("abort", abortFromExternal, { once: true });
    }
  }

  const body: Record<string, unknown> = {
    incident_id: params.incidentId,
    seed: params.seed ?? 202701,
    scenario: params.scenario ?? "iberian_baseline",
    event_rate: params.eventRate ?? 1.0,
    n_scenarios: params.nScenarios ?? 24,
  };
  if (params.threadId) {
    body.thread_id = params.threadId;
  }
  if (params.branchId) {
    body.branch_id = params.branchId;
  }

  const run = async (): Promise<void> => {
    try {
      const headers: Record<string, string> = {
        Accept: "text/event-stream",
        "Content-Type": "application/json",
      };
      if (params.adminApiKey) {
        headers["X-Admin-Key"] = params.adminApiKey;
      }
      const response = await fetch(`${getApiBaseUrl()}/risk/envelope`, {
        method: "POST",
        headers,
        body: JSON.stringify(body),
        signal: controller.signal,
        cache: "no-store",
      });
      if (!response.ok) {
        const detail = await response.text().catch(() => response.statusText);
        throw new ApiClientError(response.status, detail || response.statusText);
      }
      if (!response.body) {
        throw new Error("Risk envelope SSE stream body unavailable.");
      }

      const reader = response.body.getReader();
      const decoder = new TextDecoder("utf-8");
      let buffer = "";

      const dispatchFrame = (rawBlock: string) => {
        const frame = parseSseFrame(rawBlock);
        if (!frame || !frame.data.trim()) {
          return;
        }
        const parsed = JSON.parse(frame.data) as unknown;
        if (frame.eventName === "risk_scenario") {
          params.onScenario(parsed as RiskScenarioFrame);
        } else if (frame.eventName === "risk_completed") {
          params.onCompleted(parsed as RiskEnvelopeFrame);
        }
      };

      while (true) {
        const { done, value } = await reader.read();
        if (done) {
          break;
        }
        buffer += decoder.decode(value, { stream: true });
        const blocks = buffer.split(/\r?\n\r?\n/);
        buffer = blocks.pop() ?? "";
        for (const block of blocks) {
          dispatchFrame(block);
        }
      }
      if (buffer.trim()) {
        dispatchFrame(buffer);
      }
    } catch (err) {
      if (controller.signal.aborted) {
        return;
      }
      params.onError?.(err instanceof Error ? err : new Error(String(err)));
    }
  };

  const done = run().finally(() => {
    params.signal?.removeEventListener("abort", abortFromExternal);
  });

  return {
    cancel: () => controller.abort(),
    done,
  };
}

export function postIncidentWhatIf(params: {
  incidentId: string;
  body: WhatIfRequestBody;
  adminApiKey?: string;
  signal?: AbortSignal;
}): Promise<WhatIfResponse> {
  return fetchJson<WhatIfResponse>(
    `/incidents/${encodeURIComponent(params.incidentId)}/what-if`,
    {
      method: "POST",
      body: params.body,
      adminApiKey: params.adminApiKey,
      signal: params.signal,
    },
  );
}

export function fetchWhyThisPlan(params: {
  incidentId: string;
  threadId?: string | null;
  branchId?: string | null;
  adminApiKey?: string;
  signal?: AbortSignal;
}): Promise<WhyThisPlanReport> {
  const query = new URLSearchParams();
  if (params.threadId) {
    query.set("thread_id", params.threadId);
  }
  if (params.branchId) {
    query.set("branch_id", params.branchId);
  }
  const suffix = query.toString();
  return fetchJson<WhyThisPlanReport>(
    `/incidents/${encodeURIComponent(params.incidentId)}/why-this-plan${
      suffix ? `?${suffix}` : ""
    }`,
    {
      adminApiKey: params.adminApiKey,
      signal: params.signal,
    },
  );
}

export async function downloadPostMortemPdf(params: {
  incidentId: string;
  threadId: string;
  branchId?: string | null;
  adminApiKey?: string;
  signal?: AbortSignal;
}): Promise<{ blob: Blob; receipt: PostMortemDownloadReceipt }> {
  const query = params.branchId
    ? `?branch_id=${encodeURIComponent(params.branchId)}`
    : "";
  const headers: Record<string, string> = {
    Accept: "application/pdf",
  };
  if (params.adminApiKey) {
    headers["X-Admin-Key"] = params.adminApiKey;
  }
  const response = await fetch(
    `${getApiBaseUrl()}/incidents/${encodeURIComponent(
      params.incidentId,
    )}/post-mortem/${encodeURIComponent(params.threadId)}${query}`,
    {
      method: "GET",
      headers,
      signal: params.signal,
      cache: "no-store",
    },
  );
  if (!response.ok) {
    const detail = await response.text().catch(() => response.statusText);
    throw new ApiClientError(response.status, detail || response.statusText);
  }
  const blob = await response.blob();
  const disposition = response.headers.get("Content-Disposition") ?? "";
  const match = /filename="([^"]+)"/.exec(disposition);
  const filename =
    match?.[1] ?? `post-mortem-${params.incidentId}-${params.threadId}.pdf`;
  return {
    blob,
    receipt: {
      filename,
      pdfSha256: response.headers.get("X-Postmortem-SHA256"),
      signature: response.headers.get("X-Postmortem-Signature"),
      contentSha256: response.headers.get("X-Postmortem-Content-SHA256"),
      ledgerSignature: response.headers.get("X-Postmortem-Ledger-Signature"),
      costEur: response.headers.get("X-Postmortem-Cost-EUR") ?? "0.00",
      sizeBytes: blob.size,
    },
  };
}

/* --- v2.1 API Clients: POST /sim/events SSE, Ops Copilot read-only & Node Audit Replay --- */

export function openSimEventsStream(params: {
  request?: SimEventsRequestBody;
  adminApiKey?: string;
  signal?: AbortSignal;
  onEvent: (event: StochasticEvent) => void;
  onCompleted: (summary: SimEventBatchSummary) => void;
  onError?: (error: Error) => void;
}): { cancel: () => void; done: Promise<void> } {
  const controller = new AbortController();
  const abortFromExternal = () => controller.abort();
  if (params.signal) {
    if (params.signal.aborted) {
      controller.abort();
    } else {
      params.signal.addEventListener("abort", abortFromExternal, { once: true });
    }
  }

  const body: SimEventsRequestBody = {
    seed: params.request?.seed ?? 202701,
    scenario: params.request?.scenario ?? "iberia-baseline",
    event_rate: params.request?.event_rate ?? 1.0,
    horizon_hours: Math.min(72, Math.max(1, params.request?.horizon_hours ?? 72)),
    persist: params.request?.persist ?? false,
  };

  const run = async (): Promise<void> => {
    try {
      const headers: Record<string, string> = {
        Accept: "text/event-stream",
        "Content-Type": "application/json",
      };
      if (params.adminApiKey) {
        headers["X-Admin-Key"] = params.adminApiKey;
      }
      const response = await fetch(`${getApiBaseUrl()}/sim/events`, {
        method: "POST",
        headers,
        body: JSON.stringify(body),
        signal: controller.signal,
        cache: "no-store",
      });
      if (!response.ok) {
        const detail = await response.text().catch(() => response.statusText);
        throw new ApiClientError(response.status, detail || response.statusText);
      }
      if (!response.body) {
        throw new Error("Simulation events SSE stream body unavailable.");
      }

      const reader = response.body.getReader();
      const decoder = new TextDecoder("utf-8");
      let buffer = "";

      const dispatchFrame = (rawBlock: string) => {
        const frame = parseSseFrame(rawBlock);
        if (!frame || !frame.data.trim()) {
          return;
        }
        const parsed = JSON.parse(frame.data) as unknown;
        if (frame.eventName === "sim_event") {
          params.onEvent(parsed as StochasticEvent);
        } else if (frame.eventName === "sim_completed") {
          params.onCompleted(parsed as SimEventBatchSummary);
        }
      };

      while (true) {
        const { done, value } = await reader.read();
        if (done) {
          break;
        }
        buffer += decoder.decode(value, { stream: true });
        const blocks = buffer.split(/\r?\n\r?\n/);
        buffer = blocks.pop() ?? "";
        for (const block of blocks) {
          dispatchFrame(block);
        }
      }
      if (buffer.trim()) {
        dispatchFrame(buffer);
      }
    } catch (err) {
      if (controller.signal.aborted) {
        return;
      }
      params.onError?.(err instanceof Error ? err : new Error(String(err)));
    }
  };

  const done = run().finally(() => {
    params.signal?.removeEventListener("abort", abortFromExternal);
  });

  return {
    cancel: () => controller.abort(),
    done,
  };
}

export function postCopilotAsk(params: {
  body: CopilotAskRequestBody;
  adminApiKey?: string;
  signal?: AbortSignal;
}): Promise<CopilotAnswerResponse> {
  return fetchJson<CopilotAnswerResponse>("/copilot/ask", {
    method: "POST",
    body: params.body,
    adminApiKey: params.adminApiKey,
    signal: params.signal,
  });
}

export function fetchIncidentNodeAudit(params: {
  incidentId: string;
  threadId: string;
  branchId?: string | null;
  node?: string | null;
  limit?: number;
  adminApiKey?: string;
  signal?: AbortSignal;
}): Promise<NodeAuditResponse> {
  const query = new URLSearchParams();
  if (params.branchId) {
    query.set("branch_id", params.branchId);
  }
  if (params.node) {
    query.set("node", params.node);
  }
  if (params.limit !== undefined) {
    query.set("limit", String(params.limit));
  }
  const suffix = query.toString();
  return fetchJson<NodeAuditResponse>(
    `/incidents/${encodeURIComponent(params.incidentId)}/audit/${encodeURIComponent(
      params.threadId,
    )}${suffix ? `?${suffix}` : ""}`,
    {
      adminApiKey: params.adminApiKey,
      signal: params.signal,
    },
  );
}
