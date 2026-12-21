import {
  GRAPH_PIPELINE_NODES,
  type BranchKind,
  type BranchRecordApi,
  type ContradictionRecord,
  type ControlTowerSseEvent,
  type GraphNodeId,
  type NodeRunStatus,
  type ParetoAnchor,
  type HitlInterruptPayload,
  type ParetoPointSummary,
  type SolverStatus,
  type UnlockMoveInput,
  type UnlockMoveSummary,
} from "@/types/control-tower";

export const FROZEN_CHECKPOINT_NODES: readonly GraphNodeId[] = [
  "intake",
  "impact_sql_agent",
  "contracts_rag_agent",
  "evidence_join",
] as const;

export const CACHED_BADGE_TARGET_NODES: ReadonlySet<GraphNodeId> = new Set([
  "impact_sql_agent",
  "contracts_rag_agent",
]);

export const DOWNSTREAM_EXECUTION_NODES: readonly GraphNodeId[] = [
  "constraint_parser",
  "optimizer",
  "waiver_arbitrage",
  "verifier_guardrail",
  "dry_run_diff",
  "hitl_approval",
  "erp_executor",
] as const;

export const DEFAULT_BRANCH_ID = "v1";
export const CACHED_CHECKPOINT_LABEL = "0 ms · CACHED CHECKPOINT";

const NODE_ID_ALIASES: Readonly<Record<string, GraphNodeId>> = {
  intake: "intake",
  intake_node: "intake",
  impact_sql_agent: "impact_sql_agent",
  contracts_rag_agent: "contracts_rag_agent",
  evidence_join: "evidence_join",
  constraint_parser: "constraint_parser",
  optimizer: "optimizer",
  optimizer_node: "optimizer",
  waiver_arbitrage: "waiver_arbitrage",
  waiver_arbitrage_node: "waiver_arbitrage",
  verifier_guardrail: "verifier_guardrail",
  dry_run_diff: "dry_run_diff",
  hitl_approval: "hitl_approval",
  erp_executor: "erp_executor",
};

const VALID_NODE_IDS: ReadonlySet<string> = new Set(
  GRAPH_PIPELINE_NODES.map((node) => node.id),
);

const MAX_SEEN_EVENT_KEYS = 2000;

export function normalizeNodeId(rawNode: string): GraphNodeId | null {
  const mapped = NODE_ID_ALIASES[rawNode];
  if (mapped) {
    return mapped;
  }
  return VALID_NODE_IDS.has(rawNode) ? (rawNode as GraphNodeId) : null;
}

export interface NodeTokenMetrics {
  promptTokens: number | null;
  completionTokens: number | null;
  totalTokens: number | null;
}

export interface BranchNodeExecution {
  nodeId: GraphNodeId;
  status: NodeRunStatus;
  durationMs: number | null;
  originalDurationMs: number | null;
  cached: boolean;
  cachedLabel: string | null;
  promptTokens: number | null;
  completionTokens: number | null;
  totalTokens: number | null;
  outputKeys: string[];
  summary: string | null;
  startedAt: string | null;
  completedAt: string | null;
}

export interface BranchHitlReceipt {
  idempotencyKey: string;
  diffSha256: string | null;
  legalNoticeSha256: string | null;
  committed: boolean;
  rowsAffected: number | null;
  duplicatePrevented: boolean;
}

export interface BranchGraphState {
  branchId: string;
  parentBranchId: string | null;
  branchKind: BranchKind;
  forkReason: string | null;
  sourceCheckpointId: string | null;
  forkCheckpointId: string | null;
  zeroRecompute: boolean;
  sqlExecutions: number;
  ragExecutions: number;
  createdAt: string | null;
  status: "idle" | "running" | "interrupted" | "completed" | "failed";
  planStatus: SolverStatus | string | null;
  selectedPlanId: string | null;
  exposureEur: number | null;
  totalCostEur: number | null;
  totalDelayHours: number | null;
  totalCo2T: number | null;
  nodes: Record<GraphNodeId, BranchNodeExecution>;
  contradictions: ContradictionRecord[];
  paretoPoints: ParetoPointSummary[];
  unlockMoves: UnlockMoveSummary[];
  hitlReceipt: BranchHitlReceipt | null;
  eventCount: number;
  errorMessage: string | null;
}

export interface GraphStoreState {
  incidentId: string | null;
  threadId: string | null;
  activeBranchId: string;
  branchOrder: string[];
  branches: Record<string, BranchGraphState>;
  seenEventKeys: string[];
  totalEventCount: number;
}

function createEmptyNodeExecution(nodeId: GraphNodeId): BranchNodeExecution {
  return {
    nodeId,
    status: "pending",
    durationMs: null,
    originalDurationMs: null,
    cached: false,
    cachedLabel: null,
    promptTokens: null,
    completionTokens: null,
    totalTokens: null,
    outputKeys: [],
    summary: null,
    startedAt: null,
    completedAt: null,
  };
}

export function createEmptyNodeMap(): Record<GraphNodeId, BranchNodeExecution> {
  const map = {} as Record<GraphNodeId, BranchNodeExecution>;
  for (const node of GRAPH_PIPELINE_NODES) {
    map[node.id] = createEmptyNodeExecution(node.id);
  }
  return map;
}

export function createBranchState(
  branchId: string,
  overrides?: Partial<BranchGraphState>,
): BranchGraphState {
  return {
    branchId,
    parentBranchId: null,
    branchKind: branchId === DEFAULT_BRANCH_ID ? "baseline" : "nl_constraint",
    forkReason: null,
    sourceCheckpointId: null,
    forkCheckpointId: null,
    zeroRecompute: branchId !== DEFAULT_BRANCH_ID,
    sqlExecutions: 0,
    ragExecutions: 0,
    createdAt: null,
    status: "idle",
    planStatus: null,
    selectedPlanId: null,
    exposureEur: null,
    totalCostEur: null,
    totalDelayHours: null,
    totalCo2T: null,
    nodes: createEmptyNodeMap(),
    contradictions: [],
    paretoPoints: [],
    unlockMoves: [],
    hitlReceipt: null,
    eventCount: 0,
    errorMessage: null,
    ...overrides,
  };
}

export function createInitialGraphStore(
  incidentId: string | null = null,
): GraphStoreState {
  return {
    incidentId,
    threadId: null,
    activeBranchId: DEFAULT_BRANCH_ID,
    branchOrder: [DEFAULT_BRANCH_ID],
    branches: {
      [DEFAULT_BRANCH_ID]: createBranchState(DEFAULT_BRANCH_ID),
    },
    seenEventKeys: [],
    totalEventCount: 0,
  };
}

function finiteNumber(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

export function extractTokenMetrics(event: {
  tokens?: number | null;
  prompt_tokens?: number | null;
  completion_tokens?: number | null;
  total_tokens?: number | null;
  payload?: Record<string, unknown>;
}): NodeTokenMetrics {
  const payload = event.payload;
  const usage =
    payload && typeof payload.usage === "object" && payload.usage !== null
      ? (payload.usage as Record<string, unknown>)
      : null;

  const promptTokens =
    finiteNumber(event.prompt_tokens) ??
    finiteNumber(usage?.prompt_tokens) ??
    finiteNumber(payload?.prompt_tokens);
  const completionTokens =
    finiteNumber(event.completion_tokens) ??
    finiteNumber(usage?.completion_tokens) ??
    finiteNumber(payload?.completion_tokens);
  const explicitTotal =
    finiteNumber(event.total_tokens) ??
    finiteNumber(event.tokens) ??
    finiteNumber(usage?.total_tokens) ??
    finiteNumber(payload?.total_tokens) ??
    finiteNumber(payload?.tokens);

  const totalTokens =
    explicitTotal !== null
      ? explicitTotal
      : promptTokens !== null || completionTokens !== null
        ? (promptTokens ?? 0) + (completionTokens ?? 0)
        : null;

  return { promptTokens, completionTokens, totalTokens };
}

function normalizeBbox(raw: unknown): [number, number, number, number] {
  if (Array.isArray(raw) && raw.length === 4) {
    return [
      Number(raw[0]) || 0,
      Number(raw[1]) || 0,
      Number(raw[2]) || 0,
      Number(raw[3]) || 0,
    ];
  }
  return [0, 0, 0, 0];
}

function normalizeContradiction(raw: unknown): ContradictionRecord | null {
  if (typeof raw !== "object" || raw === null) {
    return null;
  }
  const obj = raw as Record<string, unknown>;
  if (obj.citation && typeof obj.citation === "object") {
    const cit = obj.citation as Record<string, unknown>;
    return {
      contradiction_id: String(obj.contradiction_id ?? obj.id ?? "ctr-unknown"),
      severity:
        obj.severity === "CONTRADICTION_MODERATE" || obj.severity === "INFO"
          ? obj.severity
          : "CONTRADICTION_CRITICAL",
      trap_class: String(obj.trap_class ?? "UNKNOWN"),
      erp_table: String(obj.erp_table ?? "erp.unknown"),
      erp_row_pk: String(obj.erp_row_pk ?? ""),
      erp_value: String(obj.erp_value ?? ""),
      contract_value: String(obj.contract_value ?? ""),
      financial_delta_eur: finiteNumber(obj.financial_delta_eur),
      citation: {
        pdf_id: String(cit.pdf_id ?? "unknown"),
        page_number: Number(cit.page_number) || 1,
        clause_id: String(cit.clause_id ?? ""),
        bbox: normalizeBbox(cit.bbox ?? cit.bbox_json),
        verbatim_quote: String(cit.verbatim_quote ?? ""),
        doc_type: typeof cit.doc_type === "string" ? cit.doc_type : undefined,
      },
    };
  }

  /* Backend ContractContradiction format */
  return {
    contradiction_id: String(obj.contradiction_id ?? obj.clause_id ?? "ctr-unknown"),
    severity:
      obj.severity === "CONTRADICTION_MODERATE" || obj.severity === "INFO"
        ? obj.severity
        : "CONTRADICTION_CRITICAL",
    trap_class: String(obj.trap_class ?? obj.contradiction_type ?? "CONTRACT_TRAP"),
    erp_table: String(obj.erp_table ?? "erp.contracts"),
    erp_row_pk: String(obj.erp_row_pk ?? obj.entity_id ?? ""),
    erp_value: String(obj.erp_value ?? ""),
    contract_value: String(obj.contract_value ?? obj.verbatim_quote ?? ""),
    financial_delta_eur: finiteNumber(obj.financial_delta_eur),
    citation: {
      pdf_id: String(obj.pdf_id ?? "unknown"),
      page_number: Number(obj.page_number) || 1,
      clause_id: String(obj.clause_id ?? ""),
      bbox: normalizeBbox(obj.bbox_json ?? obj.bbox),
      verbatim_quote: String(obj.verbatim_quote ?? ""),
      doc_type: typeof obj.doc_type === "string" ? obj.doc_type : undefined,
    },
  };
}

function normalizeParetoPoints(
  event: Extract<ControlTowerSseEvent, { event: "pareto_ready" }>,
): {
  points: ParetoPointSummary[];
  status: SolverStatus | string | null;
  selectedPlanId: string | null;
} {
  if (Array.isArray(event.points)) {
    return {
      points: event.points,
      status: event.status ?? event.plan_status ?? null,
      selectedPlanId: event.recommended_plan_id ?? event.selected_plan_id ?? null,
    };
  }

  const frontier = event.pareto_frontier;
  const plans = Array.isArray(frontier?.plans) ? frontier.plans : [];
  const points: ParetoPointSummary[] = plans.map((plan) => {
    const metrics = plan.metrics ?? {};
    const status = (plan.status ?? frontier?.status ?? "FEASIBLE") as SolverStatus;
    return {
      plan_id: String(plan.plan_id),
      anchor: (plan.anchor ?? "BALANCED") as ParetoAnchor,
      total_cost_eur: finiteNumber(metrics.total_cost_eur) ?? 0,
      total_delay_hours: finiteNumber(metrics.total_delay_hours) ?? 0,
      total_scope3_tco2e:
        finiteNumber(metrics.total_scope3_tco2e) ??
        finiteNumber(metrics.total_co2_t) ??
        0,
      vip_cliffs_triggered: Array.isArray(metrics.vip_cliffs_triggered)
        ? metrics.vip_cliffs_triggered.map(String)
        : [],
      status,
    };
  });

  return {
    points,
    status: event.plan_status ?? frontier?.status ?? event.status ?? null,
    selectedPlanId: event.selected_plan_id ?? event.recommended_plan_id ?? null,
  };
}

function normalizeUnlockMoves(
  rawMoves: readonly UnlockMoveInput[],
): UnlockMoveSummary[] {
  return rawMoves.map((raw, idx) => {
    const obj = raw as unknown as Record<string, unknown>;
    const clauseId = String(obj.clause_id ?? "");
    const waiverId = String(obj.waiver_id ?? obj.unlock_id ?? `unlock-${idx + 1}`);
    const mechanism = String(obj.mechanism ?? obj.move_type ?? "RAIL_WAIVER");
    const fee = finiteNumber(obj.fee_eur) ?? 0;
    const gross = finiteNumber(obj.gross_savings_eur) ?? 0;
    const net = finiteNumber(obj.net_roi_eur) ?? gross - fee;
    return {
      waiver_id: waiverId,
      move_type: mechanism as UnlockMoveSummary["move_type"],
      title: String(obj.title ?? obj.label ?? `${mechanism} (${clauseId || waiverId})`),
      mechanism,
      clause_id: clauseId,
      entity_id: typeof obj.entity_id === "string" ? obj.entity_id : null,
      fee_eur: fee,
      gross_savings_eur: gross,
      net_roi_eur: net,
      roi_multiple: finiteNumber(obj.roi_multiple),
      baseline_cost_eur: finiteNumber(obj.baseline_cost_eur),
      counterfactual_cost_eur: finiteNumber(obj.counterfactual_cost_eur),
      counterfactual_status:
        typeof obj.counterfactual_status === "string"
          ? (obj.counterfactual_status as UnlockMoveSummary["counterfactual_status"])
          : null,
      rescues_infeasible:
        typeof obj.rescues_infeasible === "boolean"
          ? obj.rescues_infeasible
          : undefined,
      unmet_avoided_tonnes: finiteNumber(obj.unmet_avoided_tonnes) ?? undefined,
      roi_verified:
        typeof obj.roi_verified === "boolean" ? obj.roi_verified : undefined,
      verified: typeof obj.verified === "boolean" ? obj.verified : undefined,
      solve_time_ms: finiteNumber(obj.solve_time_ms),
      source_bottleneck_ids: Array.isArray(obj.source_bottleneck_ids)
        ? obj.source_bottleneck_ids.map(String)
        : undefined,
      telemetry_sha256:
        typeof obj.telemetry_sha256 === "string" ? obj.telemetry_sha256 : null,
      notice_deadline_hours: finiteNumber(obj.notice_deadline_hours),
      citation:
        obj.citation && typeof obj.citation === "object"
          ? {
              pdf_id: String(
                (obj.citation as Record<string, unknown>).pdf_id ?? "",
              ),
              page_number:
                Number((obj.citation as Record<string, unknown>).page_number) || 1,
              clause_id: String(
                (obj.citation as Record<string, unknown>).clause_id ?? clauseId,
              ),
              bbox: normalizeBbox(
                (obj.citation as Record<string, unknown>).bbox ??
                  (obj.citation as Record<string, unknown>).bbox_json,
              ),
              verbatim_quote: String(
                (obj.citation as Record<string, unknown>).verbatim_quote ?? "",
              ),
              doc_type:
                typeof (obj.citation as Record<string, unknown>).doc_type === "string"
                  ? String((obj.citation as Record<string, unknown>).doc_type)
                  : undefined,
            }
          : obj.pdf_id
            ? {
                pdf_id: String(obj.pdf_id),
                page_number: Number(obj.page_number) || 1,
                clause_id: clauseId,
                bbox: normalizeBbox(obj.bbox_json ?? obj.bbox),
                verbatim_quote: String(obj.verbatim_quote ?? ""),
                doc_type:
                  typeof obj.doc_type === "string" ? obj.doc_type : undefined,
              }
            : undefined,
    };
  });
}

function cloneFrozenPrefixFromParent(
  parent: BranchGraphState | undefined,
): Record<GraphNodeId, BranchNodeExecution> {
  const nodes = createEmptyNodeMap();
  for (const nodeId of FROZEN_CHECKPOINT_NODES) {
    const prev = parent?.nodes[nodeId];
    nodes[nodeId] = {
      nodeId,
      status: "cached",
      durationMs: 0,
      originalDurationMs:
        prev?.originalDurationMs ?? (prev?.cached ? null : (prev?.durationMs ?? null)),
      cached: true,
      cachedLabel: CACHED_CHECKPOINT_LABEL,
      promptTokens: 0,
      completionTokens: 0,
      totalTokens: 0,
      outputKeys: prev ? [...prev.outputKeys] : [],
      summary:
        prev?.summary ??
        "Reused directly from evidence_join checkpoint (0 re-executions).",
      startedAt: prev?.startedAt ?? null,
      completedAt: prev?.completedAt ?? null,
    };
  }
  return nodes;
}

function ensureBranch(
  store: GraphStoreState,
  branchId: string,
  overrides?: Partial<BranchGraphState>,
): {
  branches: Record<string, BranchGraphState>;
  branchOrder: string[];
  branch: BranchGraphState;
} {
  const existing = store.branches[branchId];
  if (existing) {
    return {
      branches: store.branches,
      branchOrder: store.branchOrder,
      branch: existing,
    };
  }
  const branch = createBranchState(branchId, overrides);
  return {
    branches: { ...store.branches, [branchId]: branch },
    branchOrder: [...store.branchOrder, branchId],
    branch,
  };
}

function dedupKeyForEvent(event: ControlTowerSseEvent): string | null {
  const seq = event.seq ?? event.sequence;
  if (event.stream_id && typeof seq === "number") {
    return `${event.stream_id}:${seq}`;
  }
  return null;
}

/**
 * Pure reducer applying a single normalized backend/frontend SSE event
 * into the immutable multi-branch GraphStoreState.
 *
 * Guarantees:
 * - Events carrying both `stream_id` and numeric `seq` (guaranteed by backend `SSEBase`)
 *   are deduplicated via `stream_id:seq`; events missing either are applied unconditionally
 *   because they carry no stable identity.
 * - `fork_created` freezes parent SQL/RAG/evidence_join nodes at `0 ms · CACHED CHECKPOINT`
 *   without mutating the parent branch.
 * - Downstream events update only their own `branch_id` lane.
 */
export function applySseEventToGraphStore(
  store: GraphStoreState,
  event: ControlTowerSseEvent,
): GraphStoreState {
  const dedupKey = dedupKeyForEvent(event);
  if (dedupKey && store.seenEventKeys.includes(dedupKey)) {
    return store;
  }

  const nextSeen = dedupKey
    ? [...store.seenEventKeys.slice(-(MAX_SEEN_EVENT_KEYS - 1)), dedupKey]
    : store.seenEventKeys;

  const branchId = event.branch_id || store.activeBranchId || DEFAULT_BRANCH_ID;
  const incidentId =
    event.incident_id && event.incident_id !== "unknown"
      ? event.incident_id
      : store.incidentId;
  const threadId = event.thread_id || store.threadId;
  const timestamp = event.timestamp_utc || event.timestamp || new Date().toISOString();

  const ensured = ensureBranch(store, branchId, {
    createdAt: timestamp,
  });
  let branch: BranchGraphState = {
    ...ensured.branch,
    eventCount: ensured.branch.eventCount + 1,
    nodes: { ...ensured.branch.nodes },
  };
  let activeBranchId = store.activeBranchId;

  switch (event.event) {
    case "run_started": {
      activeBranchId = branchId;
      branch = {
        ...branch,
        parentBranchId: event.parent_branch_id ?? branch.parentBranchId,
        branchKind: event.branch_kind ?? branch.branchKind,
        status: "running",
        createdAt: branch.createdAt ?? timestamp,
        errorMessage: null,
      };
      break;
    }
    case "fork_created": {
      const parentId = event.parent_branch_id || DEFAULT_BRANCH_ID;
      const parent = ensured.branches[parentId];
      activeBranchId = branchId;
      const zeroRecompute =
        event.zero_recompute ?? (event.recomputed_evidence_calls ?? 0) === 0;
      const frozenNodes = zeroRecompute
        ? cloneFrozenPrefixFromParent(parent)
        : { ...branch.nodes };
      for (const nodeId of DOWNSTREAM_EXECUTION_NODES) {
        frozenNodes[nodeId] = createEmptyNodeExecution(nodeId);
      }
      branch = {
        ...branch,
        parentBranchId: parentId,
        branchKind: event.branch_kind,
        forkReason: event.fork_reason ?? event.branch_kind,
        sourceCheckpointId: event.source_checkpoint_id ?? branch.sourceCheckpointId,
        forkCheckpointId: event.fork_checkpoint_id ?? branch.forkCheckpointId,
        zeroRecompute,
        sqlExecutions: event.sql_executions ?? parent?.sqlExecutions ?? 0,
        ragExecutions: event.rag_executions ?? parent?.ragExecutions ?? 0,
        createdAt: timestamp,
        status: "running",
        errorMessage: null,
        nodes: frozenNodes,
        contradictions: parent ? [...parent.contradictions] : [],
        exposureEur: parent?.exposureEur ?? null,
        paretoPoints: [],
        unlockMoves: [],
        hitlReceipt: null,
        totalCostEur: null,
        totalDelayHours: null,
        totalCo2T: null,
        planStatus: null,
        selectedPlanId: null,
      };
      break;
    }
    case "node_started": {
      const nodeId = normalizeNodeId(event.node);
      if (nodeId) {
        const prev = branch.nodes[nodeId];
        const isCached = Boolean(event.cached);
        branch.nodes[nodeId] = {
          ...prev,
          status: isCached ? "cached" : "running",
          cached: isCached || prev.cached,
          cachedLabel: isCached ? CACHED_CHECKPOINT_LABEL : prev.cachedLabel,
          durationMs: isCached ? 0 : prev.durationMs,
          startedAt: timestamp,
        };
      }
      if (branch.status === "idle") {
        branch.status = "running";
      }
      break;
    }
    case "node_completed": {
      const nodeId = normalizeNodeId(event.node);
      if (nodeId) {
        const prev = branch.nodes[nodeId];
        const isCached = Boolean(event.cached);
        const tokens = extractTokenMetrics(event);
        const nextStatus: NodeRunStatus = isCached
          ? "cached"
          : event.status === "interrupted"
            ? "interrupted"
            : event.status === "failed"
              ? "failed"
              : event.status === "skipped"
                ? "skipped"
                : "completed";
        branch.nodes[nodeId] = {
          ...prev,
          status: nextStatus,
          durationMs: isCached ? 0 : finiteNumber(event.duration_ms) ?? prev.durationMs,
          originalDurationMs: isCached
            ? prev.originalDurationMs ?? prev.durationMs
            : prev.originalDurationMs,
          cached: isCached,
          cachedLabel: isCached ? CACHED_CHECKPOINT_LABEL : null,
          promptTokens: isCached ? 0 : tokens.promptTokens ?? prev.promptTokens,
          completionTokens: isCached
            ? 0
            : tokens.completionTokens ?? prev.completionTokens,
          totalTokens: isCached ? 0 : tokens.totalTokens ?? prev.totalTokens,
          outputKeys: Array.isArray(event.output_keys)
            ? [...event.output_keys]
            : prev.outputKeys,
          summary: event.summary ?? prev.summary,
          completedAt: timestamp,
        };
      }
      break;
    }
    case "contradiction_detected": {
      const normalized = normalizeContradiction(event.contradiction);
      if (normalized) {
        const exists = branch.contradictions.some(
          (item) =>
            item.contradiction_id === normalized.contradiction_id &&
            item.citation.clause_id === normalized.citation.clause_id,
        );
        if (!exists) {
          branch = {
            ...branch,
            contradictions: [...branch.contradictions, normalized],
          };
        }
      }
      break;
    }
    case "pareto_ready": {
      const normalized = normalizeParetoPoints(event);
      const selectedPlan =
        normalized.points.find((p) => p.plan_id === normalized.selectedPlanId) ??
        normalized.points[0] ??
        null;
      branch = {
        ...branch,
        paretoPoints: normalized.points,
        planStatus: normalized.status,
        selectedPlanId: normalized.selectedPlanId ?? selectedPlan?.plan_id ?? null,
        exposureEur:
          typeof event.exposure_at_risk_eur === "number"
            ? event.exposure_at_risk_eur
            : branch.exposureEur,
        totalCostEur: selectedPlan?.total_cost_eur ?? branch.totalCostEur,
        totalDelayHours: selectedPlan?.total_delay_hours ?? branch.totalDelayHours,
        totalCo2T: selectedPlan?.total_scope3_tco2e ?? branch.totalCo2T,
      };
      break;
    }
    case "unlock_moves_ready": {
      branch = {
        ...branch,
        unlockMoves: normalizeUnlockMoves(event.unlock_moves),
      };
      break;
    }
    case "interrupt_waiting": {
      const payload: Partial<HitlInterruptPayload> & {
        diff_sha256?: string | null;
        legal_notice_sha256?: string | null;
        idempotency_key?: string;
      } = event.payload ?? {};
      const idempotencyKey =
        event.idempotency_key ??
        (typeof payload.idempotency_key === "string"
          ? payload.idempotency_key
          : "pending");
      const diffSha256 =
        event.diff_sha256 ??
        (typeof payload.diff_sha256 === "string" ? payload.diff_sha256 : null);
      const legalNoticeSha256 =
        event.legal_notice_sha256 ??
        (typeof payload.legal_notice_sha256 === "string"
          ? payload.legal_notice_sha256
          : null);
      branch.nodes.hitl_approval = {
        ...branch.nodes.hitl_approval,
        status: "interrupted",
        completedAt: timestamp,
      };
      branch = {
        ...branch,
        status: "interrupted",
        hitlReceipt: {
          idempotencyKey,
          diffSha256,
          legalNoticeSha256,
          committed: false,
          rowsAffected: null,
          duplicatePrevented: false,
        },
      };
      break;
    }
    case "erp_committed": {
      const receipt = event.receipt ?? {};
      branch.nodes.erp_executor = {
        ...branch.nodes.erp_executor,
        status: "completed",
        completedAt: timestamp,
      };
      branch = {
        ...branch,
        status: "completed",
        hitlReceipt: {
          idempotencyKey:
            event.idempotency_key ??
            String(receipt.idempotency_key ?? branch.hitlReceipt?.idempotencyKey ?? ""),
          diffSha256:
            event.diff_sha256 ??
            (typeof receipt.diff_sha256 === "string"
              ? receipt.diff_sha256
              : branch.hitlReceipt?.diffSha256 ?? null),
          legalNoticeSha256:
            event.legal_notice_sha256 ??
            (typeof receipt.legal_notice_sha256 === "string"
              ? receipt.legal_notice_sha256
              : branch.hitlReceipt?.legalNoticeSha256 ?? null),
          committed: true,
          rowsAffected:
            finiteNumber(event.rows_affected) ?? finiteNumber(receipt.rows_affected),
          duplicatePrevented: Boolean(
            receipt.already_executed ?? event.already_executed,
          ),
        },
      };
      break;
    }
    case "run_completed": {
      branch = {
        ...branch,
        status:
          event.outcome === "error"
            ? "failed"
            : event.interrupt || event.outcome === "interrupted"
              ? "interrupted"
              : "completed",
        planStatus: event.plan_status ?? branch.planStatus,
        selectedPlanId: event.selected_plan_id ?? branch.selectedPlanId,
        forkCheckpointId: event.checkpoint_id ?? branch.forkCheckpointId,
      };
      break;
    }
    case "error": {
      branch = {
        ...branch,
        status: "failed",
        errorMessage: `${event.code ?? event.error_type ?? "ERROR"}: ${event.message}`,
      };
      break;
    }
    default:
      break;
  }

  return {
    incidentId,
    threadId,
    activeBranchId,
    branchOrder: ensured.branchOrder,
    branches: {
      ...ensured.branches,
      [branchId]: branch,
    },
    seenEventKeys: nextSeen,
    totalEventCount: store.totalEventCount + 1,
  };
}

function sortBranchesParentFirst(
  records: readonly BranchRecordApi[],
): BranchRecordApi[] {
  const byId = new Map<string, BranchRecordApi>();
  for (const record of records) {
    byId.set(record.branch_id, record);
  }
  const ordered: BranchRecordApi[] = [];
  const state = new Map<string, "visiting" | "visited">();

  const visit = (record: BranchRecordApi) => {
    const current = state.get(record.branch_id);
    if (current === "visited" || current === "visiting") {
      return;
    }
    state.set(record.branch_id, "visiting");
    if (record.parent_branch_id) {
      const parent = byId.get(record.parent_branch_id);
      if (parent) {
        visit(parent);
      }
    }
    state.set(record.branch_id, "visited");
    ordered.push(record);
  };

  for (const record of records) {
    visit(record);
  }
  return ordered;
}

/**
 * Hydrate backend BranchRecordApi records from GET /incidents/{id}/branches/{threadId}
 * without overwriting richer live SSE execution telemetry.
 *
 * Topologically orders parent records before children so forked branches always inherit
 * their parent's frozen-prefix telemetry regardless of API response order.
 */
export function mergeBackendBranches(
  store: GraphStoreState,
  records: readonly BranchRecordApi[],
): GraphStoreState {
  if (records.length === 0) {
    return store;
  }
  const branches: Record<string, BranchGraphState> = { ...store.branches };
  const branchOrder = [...store.branchOrder];

  for (const record of sortBranchesParentFirst(records)) {
    const existing = branches[record.branch_id];
    if (!existing) {
      const parent = record.parent_branch_id
        ? branches[record.parent_branch_id]
        : undefined;
      const isFork = record.branch_id !== DEFAULT_BRANCH_ID;
      branches[record.branch_id] = createBranchState(record.branch_id, {
        parentBranchId: record.parent_branch_id,
        branchKind: record.branch_kind,
        forkReason: record.fork_reason,
        forkCheckpointId: record.checkpoint_id,
        sourceCheckpointId: record.parent_checkpoint_id,
        zeroRecompute: isFork,
        sqlExecutions: record.sql_executions,
        ragExecutions: record.rag_executions,
        planStatus: record.status,
        totalCostEur: record.total_cost_eur,
        totalDelayHours: record.total_delay_hours,
        totalCo2T: record.total_co2_t,
        nodes: isFork ? cloneFrozenPrefixFromParent(parent) : createEmptyNodeMap(),
      });
      branchOrder.push(record.branch_id);
      continue;
    }

    branches[record.branch_id] = {
      ...existing,
      parentBranchId: existing.parentBranchId ?? record.parent_branch_id,
      branchKind: existing.branchKind || record.branch_kind,
      forkReason: existing.forkReason ?? record.fork_reason,
      forkCheckpointId: existing.forkCheckpointId ?? record.checkpoint_id,
      sourceCheckpointId: existing.sourceCheckpointId ?? record.parent_checkpoint_id,
      sqlExecutions: Math.max(existing.sqlExecutions, record.sql_executions),
      ragExecutions: Math.max(existing.ragExecutions, record.rag_executions),
      planStatus: existing.planStatus ?? record.status,
      totalCostEur: existing.totalCostEur ?? record.total_cost_eur,
      totalDelayHours: existing.totalDelayHours ?? record.total_delay_hours,
      totalCo2T: existing.totalCo2T ?? record.total_co2_t,
    };
  }

  return {
    ...store,
    branchOrder,
    branches,
  };
}

export function selectBranch(
  store: GraphStoreState,
  branchId: string,
): GraphStoreState {
  if (!store.branches[branchId] || store.activeBranchId === branchId) {
    return store;
  }
  return {
    ...store,
    activeBranchId: branchId,
  };
}

export function getActiveBranch(store: GraphStoreState): BranchGraphState {
  return (
    store.branches[store.activeBranchId] ??
    store.branches[DEFAULT_BRANCH_ID] ??
    createBranchState(DEFAULT_BRANCH_ID)
  );
}

export function getBranchTotalDurationMs(branch: BranchGraphState): number {
  let total = 0;
  for (const node of GRAPH_PIPELINE_NODES) {
    const exec = branch.nodes[node.id];
    if (exec && !exec.cached && exec.durationMs !== null) {
      total += exec.durationMs;
    }
  }
  return Math.round(total * 10) / 10;
}

export function getBranchTotalTokens(branch: BranchGraphState): number | null {
  let seen = false;
  let total = 0;
  for (const node of GRAPH_PIPELINE_NODES) {
    const exec = branch.nodes[node.id];
    if (exec && !exec.cached && exec.totalTokens !== null) {
      seen = true;
      total += exec.totalTokens;
    }
  }
  return seen ? total : null;
}

export function getBranchNodeStatuses(
  branch: BranchGraphState,
): Record<string, NodeRunStatus> {
  const map: Record<string, NodeRunStatus> = {};
  for (const node of GRAPH_PIPELINE_NODES) {
    map[node.id] = branch.nodes[node.id]?.status ?? "pending";
  }
  return map;
}

export function formatDurationBadge(
  durationMs: number | null,
  cached: boolean,
): string {
  if (cached) {
    return "0 ms";
  }
  if (durationMs === null) {
    return "—";
  }
  if (durationMs >= 1000) {
    return `${(durationMs / 1000).toFixed(2)} s`;
  }
  return `${Math.round(durationMs)} ms`;
}

export function formatTokenBadge(
  totalTokens: number | null,
  cached: boolean,
): string | null {
  if (cached) {
    return "0 tok";
  }
  if (totalTokens === null) {
    return null;
  }
  if (totalTokens >= 1000) {
    return `${(totalTokens / 1000).toFixed(1)}k tok`;
  }
  return `${Math.round(totalTokens)} tok`;
}

export function formatCostDelta(
  branchCostEur: number | null,
  baselineCostEur: number | null,
): string | null {
  if (branchCostEur === null || baselineCostEur === null) {
    return null;
  }
  const delta = branchCostEur - baselineCostEur;
  if (Math.abs(delta) < 1) {
    return "±€0";
  }
  const formatted = new Intl.NumberFormat("en-IE", {
    style: "currency",
    currency: "EUR",
    maximumFractionDigits: 0,
  }).format(Math.abs(delta));
  return delta < 0 ? `-${formatted}` : `+${formatted}`;
}
