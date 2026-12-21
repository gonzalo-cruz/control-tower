import type {
  BindingBottleneckSummary,
  ContradictionRecord,
  ControlTowerSseEvent,
  ControlTowerSseEventName,
  IisConflictSummary,
  InventoryTrajectoryPoint,
  ParetoAnchor,
  ParetoPointSummary,
  PdfBboxCitation,
  SensitivityReportSummary,
  SolverFlowRecord,
  SolverStatus,
  TransportMode,
  UnlockMoveSummary,
  UnlockMoveType,
} from "@/types/control-tower";

const KNOWN_EVENTS: ReadonlySet<ControlTowerSseEventName> = new Set([
  "run_started",
  "run_completed",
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

const NODE_ID_ALIASES: Record<string, string> = {
  intake: "intake_node",
  optimizer: "optimizer_node",
  waiver_arbitrage: "waiver_arbitrage_node",
};

function normalizeNodeId(raw: unknown): string {
  const id = typeof raw === "string" ? raw : "unknown";
  return NODE_ID_ALIASES[id] ?? id;
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return typeof value === "object" && value !== null
    ? (value as Record<string, unknown>)
    : null;
}

function asNumber(value: unknown, fallback = 0): number {
  return typeof value === "number" && Number.isFinite(value) ? value : fallback;
}

function asStringArray(value: unknown): string[] {
  if (!Array.isArray(value)) {
    return [];
  }
  return value.filter((item): item is string => typeof item === "string" && item.length > 0);
}

function asOptionalNumber(value: unknown): number | undefined {
  return typeof value === "number" && Number.isFinite(value) ? value : undefined;
}

function asNumberRecord(value: unknown): Record<string, number> {
  const record = asRecord(value);
  if (!record) {
    return {};
  }
  const out: Record<string, number> = {};
  for (const [key, raw] of Object.entries(record)) {
    if (typeof raw === "number" && Number.isFinite(raw)) {
      out[key] = raw;
    }
  }
  return out;
}

function asStringRecord(value: unknown): Record<string, string> {
  const record = asRecord(value);
  if (!record) {
    return {};
  }
  const out: Record<string, string> = {};
  for (const [key, raw] of Object.entries(record)) {
    if (typeof raw === "string") {
      out[key] = raw;
    }
  }
  return out;
}

function normalizeSensitivityReport(raw: unknown): SensitivityReportSummary | null {
  const report = asRecord(raw);
  if (!report) {
    return null;
  }

  const rawBottlenecks = Array.isArray(report.binding_bottlenecks)
    ? report.binding_bottlenecks
    : [];
  const binding_bottlenecks: BindingBottleneckSummary[] = [];
  for (const entry of rawBottlenecks) {
    const item = asRecord(entry);
    if (!item || typeof item.constraint_id !== "string") {
      continue;
    }
    binding_bottlenecks.push({
      constraint_id: item.constraint_id,
      category: typeof item.category === "string" ? item.category : "constraint",
      shadow_price_eur_per_unit: asNumber(item.shadow_price_eur_per_unit),
      unit: typeof item.unit === "string" ? item.unit : "tonne",
      node_id: typeof item.node_id === "string" ? item.node_id : null,
      edge_id: typeof item.edge_id === "string" ? item.edge_id : null,
      sku_id: typeof item.sku_id === "string" ? item.sku_id : null,
      mode:
        item.mode === "TRUCK" || item.mode === "RAIL" || item.mode === "SEA"
          ? (item.mode as TransportMode)
          : null,
      bucket_label: typeof item.bucket_label === "string" ? item.bucket_label : null,
      description: typeof item.description === "string" ? item.description : "",
    });
  }

  const rawIis = asRecord(report.iis);
  const iis: IisConflictSummary | null = rawIis
    ? {
        constraint_ids: asStringArray(rawIis.constraint_ids),
        constraint_kinds: asStringRecord(rawIis.constraint_kinds),
        total_shortfall_tonnes: asNumber(rawIis.total_shortfall_tonnes),
        shortfall_by_sku_t: asNumberRecord(rawIis.shortfall_by_sku_t),
        relaxation_candidates: asStringArray(rawIis.relaxation_candidates),
        explanation: typeof rawIis.explanation === "string" ? rawIis.explanation : "",
      }
    : null;

  const statusRaw = report.status;
  const status: SensitivityReportSummary["status"] =
    statusRaw === "INFEASIBLE" || statusRaw === "ERROR" ? statusRaw : "FEASIBLE";

  return {
    status,
    analysis_time_ms:
      typeof report.analysis_time_ms === "number" &&
      Number.isFinite(report.analysis_time_ms)
        ? report.analysis_time_ms
        : null,
    binding_bottlenecks,
    iis,
  };
}

function normalizeParetoPoints(record: Record<string, unknown>): {
  status: SolverStatus;
  points: ParetoPointSummary[];
  recommendedPlanId: string | null;
  exposureEur: number | null;
  sensitivity: SensitivityReportSummary | null;
  appliedConstraintIds: string[];
  appliedWaiverIds: string[];
  infeasibleReason: string | null;
} {
  const sensitivity = normalizeSensitivityReport(
    record.sensitivity_report ?? record.sensitivity,
  );

  if (Array.isArray(record.points)) {
    const normalizedPoints = record.points
      .map((raw): ParetoPointSummary | null => {
        const pt = asRecord(raw);
        if (!pt) {
          return null;
        }
        return {
          ...(pt as unknown as ParetoPointSummary),
          vip_cliffs_triggered: asStringArray(pt.vip_cliffs_triggered),
        };
      })
      .filter((pt): pt is ParetoPointSummary => pt !== null);

    return {
      status: (typeof record.status === "string"
        ? record.status
        : "OPTIMAL") as SolverStatus,
      points: normalizedPoints,
      recommendedPlanId:
        typeof record.recommended_plan_id === "string"
          ? record.recommended_plan_id
          : null,
      exposureEur:
        typeof record.exposure_at_risk_eur === "number"
          ? record.exposure_at_risk_eur
          : null,
      sensitivity,
      appliedConstraintIds: asStringArray(record.applied_constraint_ids),
      appliedWaiverIds: asStringArray(record.applied_waiver_ids),
      infeasibleReason:
        typeof record.infeasible_reason === "string"
          ? record.infeasible_reason
          : null,
    };
  }

  const frontier = asRecord(record.pareto_frontier);
  const rawPlans = Array.isArray(frontier?.plans) ? frontier.plans : [];
  const points: ParetoPointSummary[] = [];

  for (const rawPlan of rawPlans) {
    const plan = asRecord(rawPlan);
    if (!plan) {
      continue;
    }
    const metrics = asRecord(plan.metrics);
    const rawFlows = Array.isArray(plan.flows)
      ? (plan.flows as SolverFlowRecord[])
      : undefined;
    const rawInv = Array.isArray(plan.inventory_trajectory)
      ? (plan.inventory_trajectory as InventoryTrajectoryPoint[])
      : undefined;

    points.push({
      plan_id: typeof plan.plan_id === "string" ? plan.plan_id : `plan-${points.length}`,
      anchor: (typeof plan.anchor === "string"
        ? plan.anchor
        : "BALANCED") as ParetoAnchor,
      total_cost_eur: asNumber(metrics?.total_cost_eur ?? plan.total_cost_eur),
      total_delay_hours: asNumber(
        metrics?.total_delay_hours ?? plan.total_delay_hours,
      ),
      weighted_transit_hours: asOptionalNumber(
        metrics?.weighted_transit_hours ?? plan.weighted_transit_hours,
      ),
      total_scope3_tco2e: asNumber(
        metrics?.scope3_tco2e ?? plan.total_scope3_tco2e,
      ),
      vip_cliffs_triggered: asStringArray(
        metrics?.vip_cliffs_triggered ?? plan.vip_cliffs_triggered,
      ),
      transport_cost_eur: asOptionalNumber(
        metrics?.transport_cost_eur ?? plan.transport_cost_eur,
      ),
      cliff_penalty_eur: asNumber(metrics?.cliff_penalty_eur),
      sla_penalty_eur: asNumber(metrics?.sla_penalty_eur),
      waiver_fee_eur: asOptionalNumber(
        metrics?.waiver_fee_eur ?? plan.waiver_fee_eur,
      ),
      truck_share_pct: asOptionalNumber(
        metrics?.truck_share_pct ?? plan.truck_share_pct,
      ),
      rail_share_pct: asOptionalNumber(
        metrics?.rail_share_pct ?? plan.rail_share_pct,
      ),
      sea_share_pct: asOptionalNumber(
        metrics?.sea_share_pct ?? plan.sea_share_pct,
      ),
      total_delivered_tonnes: asOptionalNumber(
        metrics?.total_delivered_tonnes ?? plan.total_delivered_tonnes,
      ),
      unmet_final_tonnes: asOptionalNumber(
        metrics?.unmet_final_tonnes ?? plan.unmet_final_tonnes,
      ),
      vip_late_hours: asOptionalNumber(
        metrics?.vip_late_hours ?? plan.vip_late_hours,
      ),
      status: (typeof plan.status === "string"
        ? plan.status
        : "OPTIMAL") as SolverStatus,
      flows: rawFlows,
      inventory_trajectory: rawInv,
    });
  }

  const selectedPlanId =
    typeof record.selected_plan_id === "string"
      ? record.selected_plan_id
      : points[0]?.plan_id ?? null;

  const selected =
    points.find((pt) => pt.plan_id === selectedPlanId) ?? points[0] ?? null;
  const maxCost =
    points.length > 0
      ? Math.max(...points.map((pt) => pt.total_cost_eur))
      : null;

  return {
    status: (typeof frontier?.status === "string"
      ? frontier.status
      : typeof record.plan_status === "string"
        ? record.plan_status
        : "OPTIMAL") as SolverStatus,
    points,
    recommendedPlanId: selectedPlanId,
    exposureEur: selected ? selected.total_cost_eur : maxCost,
    sensitivity,
    appliedConstraintIds: asStringArray(frontier?.applied_constraint_ids),
    appliedWaiverIds: asStringArray(frontier?.applied_waiver_ids),
    infeasibleReason:
      typeof frontier?.infeasible_reason === "string"
        ? frontier.infeasible_reason
        : null,
  };
}

function normalizeContradiction(raw: unknown): ContradictionRecord | null {
  const item = asRecord(raw);
  if (!item) {
    return null;
  }
  const nestedCitation = asRecord(item.citation);
  const rawBbox =
    (Array.isArray(nestedCitation?.bbox) ? nestedCitation.bbox : null) ??
    (Array.isArray(item.bbox_json) ? item.bbox_json : null) ??
    (Array.isArray(item.bbox) ? item.bbox : null) ?? [0, 0, 0, 0];
  const bbox: [number, number, number, number] = [
    asNumber(rawBbox[0]),
    asNumber(rawBbox[1]),
    asNumber(rawBbox[2]),
    asNumber(rawBbox[3]),
  ];

  return {
    contradiction_id:
      typeof item.contradiction_id === "string"
        ? item.contradiction_id
        : "CONTRA-UNKNOWN",
    severity: (typeof item.severity === "string"
      ? item.severity
      : "CONTRADICTION_CRITICAL") as ContradictionRecord["severity"],
    trap_class:
      typeof item.trap_class === "string"
        ? item.trap_class
        : typeof item.category === "string"
          ? item.category
          : "CONTRACT_CONFLICT",
    erp_table: typeof item.erp_table === "string" ? item.erp_table : "erp.orders",
    erp_row_pk:
      typeof item.erp_row_pk === "string"
        ? item.erp_row_pk
        : typeof item.entity_id === "string"
          ? item.entity_id
          : "—",
    erp_value:
      typeof item.erp_value === "string"
        ? item.erp_value
        : String(item.erp_value ?? "—"),
    contract_value:
      typeof item.contract_value === "string"
        ? item.contract_value
        : String(item.contract_value ?? "—"),
    financial_delta_eur:
      typeof item.financial_delta_eur === "number"
        ? item.financial_delta_eur
        : null,
    citation: {
      pdf_id:
        typeof nestedCitation?.pdf_id === "string"
          ? nestedCitation.pdf_id
          : typeof item.pdf_id === "string"
            ? item.pdf_id
            : "CONTRACT",
      page_number: asNumber(nestedCitation?.page_number ?? item.page_number, 1),
      clause_id:
        typeof nestedCitation?.clause_id === "string"
          ? nestedCitation.clause_id
          : typeof item.clause_id === "string"
            ? item.clause_id
            : "—",
      bbox,
      verbatim_quote:
        typeof nestedCitation?.verbatim_quote === "string"
          ? nestedCitation.verbatim_quote
          : typeof item.verbatim_quote === "string"
            ? item.verbatim_quote
            : "",
    },
  };
}

function normalizeUnlockMoveType(raw: unknown): UnlockMoveType {
  if (typeof raw !== "string") {
    return "APPLY_WAIVER";
  }
  const upper = raw.trim().toUpperCase();
  if (upper === "INVOKE_FORCE_MAJEURE" || upper === "FORCE_MAJEURE") {
    return "INVOKE_FORCE_MAJEURE";
  }
  if (upper === "SPOT_CHARTER") {
    return "SPOT_CHARTER";
  }
  return "APPLY_WAIVER";
}

function formatEntityLabel(entityId: string | null): string {
  if (!entityId) {
    return "";
  }
  return entityId
    .replace(/^(CUST|HUB|TERM|CARR)-/i, "")
    .split("-")
    .map((part) =>
      part.length > 0 ? part[0]!.toUpperCase() + part.slice(1).toLowerCase() : "",
    )
    .join(" ");
}

function synthesizeUnlockTitle(
  moveType: UnlockMoveType,
  clauseId: string,
  entityId: string | null,
): string {
  const entityLabel = formatEntityLabel(entityId);
  const base =
    moveType === "INVOKE_FORCE_MAJEURE"
      ? "Force Majeure Relief"
      : moveType === "SPOT_CHARTER"
        ? "Emergency Spot Charter"
        : "Contractual Rail Waiver";
  const clauseSuffix = clauseId && clauseId !== "—" ? ` · Cl. ${clauseId}` : "";
  const entitySuffix = entityLabel ? ` (${entityLabel})` : "";
  return `${base}${clauseSuffix}${entitySuffix}`;
}

function normalizeUnlockMoves(rawList: unknown): UnlockMoveSummary[] {
  if (!Array.isArray(rawList)) {
    return [];
  }
  const normalized: UnlockMoveSummary[] = [];
  for (const raw of rawList) {
    const item = asRecord(raw);
    if (!item) {
      continue;
    }
    const moveType = normalizeUnlockMoveType(item.move_type ?? item.mechanism);
    const clauseId = typeof item.clause_id === "string" ? item.clause_id : "—";
    const entityId = typeof item.entity_id === "string" ? item.entity_id : null;
    const rawCitation = asRecord(item.citation);
    const rawBbox =
      (Array.isArray(rawCitation?.bbox) ? rawCitation.bbox : null) ??
      (Array.isArray(item.bbox_json) ? item.bbox_json : null) ??
      (Array.isArray(item.bbox) ? item.bbox : null);
    const pdfId =
      typeof rawCitation?.pdf_id === "string"
        ? rawCitation.pdf_id
        : typeof item.pdf_id === "string"
          ? item.pdf_id
          : null;
    const citation: PdfBboxCitation | undefined =
      pdfId !== null
        ? {
            pdf_id: pdfId,
            page_number: asNumber(rawCitation?.page_number ?? item.page_number, 1),
            clause_id:
              typeof rawCitation?.clause_id === "string"
                ? rawCitation.clause_id
                : clauseId,
            bbox: rawBbox
              ? [
                  asNumber(rawBbox[0]),
                  asNumber(rawBbox[1]),
                  asNumber(rawBbox[2]),
                  asNumber(rawBbox[3]),
                ]
              : [0, 0, 0, 0],
            verbatim_quote:
              typeof rawCitation?.verbatim_quote === "string"
                ? rawCitation.verbatim_quote
                : typeof item.verbatim_quote === "string"
                  ? item.verbatim_quote
                  : "",
            doc_type:
              typeof rawCitation?.doc_type === "string"
                ? rawCitation.doc_type
                : typeof item.doc_type === "string"
                  ? item.doc_type
                  : undefined,
          }
        : undefined;

    const roiVal =
      typeof item.roi_multiple === "number" && Number.isFinite(item.roi_multiple)
        ? item.roi_multiple
        : typeof item.roi_ratio === "number" && Number.isFinite(item.roi_ratio)
          ? item.roi_ratio
          : null;

    normalized.push({
      waiver_id:
        typeof item.waiver_id === "string"
          ? item.waiver_id
          : typeof item.unlock_id === "string"
            ? item.unlock_id
            : `unlock-${normalized.length}`,
      move_type: moveType,
      title:
        typeof item.title === "string" && item.title.trim().length > 0
          ? item.title
          : typeof item.description === "string" && item.description.trim().length > 0
            ? item.description
            : synthesizeUnlockTitle(moveType, clauseId, entityId),
      mechanism:
        typeof item.mechanism === "string"
          ? item.mechanism
          : moveType === "INVOKE_FORCE_MAJEURE"
            ? "FORCE_MAJEURE"
            : moveType === "SPOT_CHARTER"
              ? "SPOT_CHARTER"
              : "RAIL_WAIVER",
      clause_id: clauseId,
      entity_id: entityId,
      fee_eur: asNumber(item.fee_eur),
      gross_savings_eur: asNumber(item.gross_savings_eur),
      net_roi_eur: asNumber(item.net_roi_eur),
      roi_multiple: roiVal,
      baseline_cost_eur: asOptionalNumber(item.baseline_cost_eur) ?? null,
      counterfactual_cost_eur: asOptionalNumber(item.counterfactual_cost_eur) ?? null,
      counterfactual_status:
        typeof item.counterfactual_status === "string"
          ? (item.counterfactual_status as SolverStatus)
          : null,
      rescues_infeasible: Boolean(item.rescues_infeasible),
      unmet_avoided_tonnes: asOptionalNumber(item.unmet_avoided_tonnes),
      roi_verified:
        typeof item.roi_verified === "boolean" ? item.roi_verified : undefined,
      verified: typeof item.verified === "boolean" ? item.verified : undefined,
      solve_time_ms: asOptionalNumber(item.solve_time_ms) ?? null,
      source_bottleneck_ids: asStringArray(item.source_bottleneck_ids),
      telemetry_sha256:
        typeof item.telemetry_sha256 === "string"
          ? item.telemetry_sha256
          : null,
      notice_deadline_hours:
        typeof item.notice_deadline_hours === "number"
          ? item.notice_deadline_hours
          : null,
      citation,
    });
  }
  return normalized;
}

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

  const base: Record<string, unknown> = {
    incident_id:
      typeof record.incident_id === "string" ? record.incident_id : "unknown",
    thread_id:
      typeof record.thread_id === "string" ? record.thread_id : undefined,
    branch_id:
      typeof record.branch_id === "string" ? record.branch_id : "v1",
    timestamp_utc: timestamp,
    timestamp,
    ...(streamId ? { stream_id: streamId } : {}),
    ...(seq !== undefined ? { seq, sequence: seq } : {}),
    event: candidateEvent,
  };

  if (candidateEvent === "node_started" || candidateEvent === "node_completed") {
    return {
      ...record,
      ...base,
      node: normalizeNodeId(record.node),
      cached:
        Boolean(record.cached) ||
        record.status === "skipped",
    } as unknown as ControlTowerSseEvent;
  }

  if (candidateEvent === "pareto_ready") {
    const normalizedPareto = normalizeParetoPoints(record);
    return {
      ...record,
      ...base,
      status: normalizedPareto.status,
      points: normalizedPareto.points,
      recommended_plan_id: normalizedPareto.recommendedPlanId,
      exposure_at_risk_eur: normalizedPareto.exposureEur,
      sensitivity: normalizedPareto.sensitivity,
      applied_constraint_ids: normalizedPareto.appliedConstraintIds,
      applied_waiver_ids: normalizedPareto.appliedWaiverIds,
      infeasible_reason: normalizedPareto.infeasibleReason,
    } as unknown as ControlTowerSseEvent;
  }

  if (candidateEvent === "fork_created") {
    const zeroRecompute =
      typeof record.zero_recompute === "boolean"
        ? record.zero_recompute
        : record.recomputed_evidence_calls === 0;
    return {
      ...record,
      ...base,
      parent_branch_id:
        typeof record.parent_branch_id === "string"
          ? record.parent_branch_id
          : "v1",
      branch_kind:
        record.branch_kind === "unlock_move" ? "unlock_move" : "nl_constraint",
      fork_reason:
        typeof record.fork_reason === "string" ? record.fork_reason : "time_travel",
      zero_recompute: zeroRecompute,
      recomputed_evidence_calls:
        typeof record.recomputed_evidence_calls === "number"
          ? record.recomputed_evidence_calls
          : zeroRecompute
            ? 0
            : 1,
      sql_executions: asOptionalNumber(record.sql_executions),
      rag_executions: asOptionalNumber(record.rag_executions),
    } as unknown as ControlTowerSseEvent;
  }

  if (candidateEvent === "contradiction_detected") {
    const contradiction = normalizeContradiction(record.contradiction);
    if (!contradiction) {
      return null;
    }
    return {
      ...record,
      ...base,
      contradiction,
    } as unknown as ControlTowerSseEvent;
  }

  if (candidateEvent === "unlock_moves_ready") {
    return {
      ...record,
      ...base,
      unlock_moves: normalizeUnlockMoves(record.unlock_moves),
    } as unknown as ControlTowerSseEvent;
  }

  if (candidateEvent === "interrupt_waiting") {
    const payload = asRecord(record.payload);
    const dryRun =
      asRecord(payload?.dry_run_artifact) ?? asRecord(payload?.dry_run_diff);
    return {
      ...record,
      ...base,
      checkpoint_id:
        typeof record.checkpoint_id === "string"
          ? record.checkpoint_id
          : typeof payload?.checkpoint_id === "string"
            ? payload.checkpoint_id
            : "hitl",
      idempotency_key:
        typeof record.idempotency_key === "string"
          ? record.idempotency_key
          : typeof dryRun?.idempotency_key === "string"
            ? dryRun.idempotency_key
            : typeof payload?.idempotency_key === "string"
              ? payload.idempotency_key
              : `${base.incident_id}:${base.branch_id}`,
      diff_sha256:
        typeof record.diff_sha256 === "string"
          ? record.diff_sha256
          : typeof dryRun?.diff_sha256 === "string"
            ? dryRun.diff_sha256
            : null,
      legal_notice_sha256:
        typeof record.legal_notice_sha256 === "string"
          ? record.legal_notice_sha256
          : typeof dryRun?.legal_notice_sha256 === "string"
            ? dryRun.legal_notice_sha256
            : null,
    } as unknown as ControlTowerSseEvent;
  }

  if (candidateEvent === "erp_committed") {
    const receipt = asRecord(record.receipt);
    return {
      ...record,
      ...base,
      idempotency_key:
        typeof record.idempotency_key === "string"
          ? record.idempotency_key
          : typeof receipt?.idempotency_key === "string"
            ? receipt.idempotency_key
            : "committed",
      diff_sha256:
        typeof record.diff_sha256 === "string"
          ? record.diff_sha256
          : typeof receipt?.diff_sha256 === "string"
            ? receipt.diff_sha256
            : "",
      legal_notice_sha256:
        typeof record.legal_notice_sha256 === "string"
          ? record.legal_notice_sha256
          : typeof receipt?.legal_notice_sha256 === "string"
            ? receipt.legal_notice_sha256
            : null,
      rows_affected: asNumber(record.rows_affected ?? receipt?.rows_affected),
    } as unknown as ControlTowerSseEvent;
  }

  return {
    ...record,
    ...base,
  } as unknown as ControlTowerSseEvent;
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
