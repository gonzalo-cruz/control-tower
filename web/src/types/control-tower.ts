/**
 * Canonical TypeScript contracts for Iberian Supply Chain Disruption Control Tower (v2.0).
 *
 * Mirrors:
 * - src/control_tower/domain/models.py
 * - src/control_tower/lakehouse/health.py
 * - src/control_tower/graph/state.py
 * - docs/01-project-spec.md (Pillar 4 SSE & API contracts)
 */

export type ControlTowerView = "theatre" | "workbench";
export type InspectorTab = "graph" | "pareto" | "forensics" | "commit";
export type AppRuntimeMode = "replay" | "live";
export type DataRegionState = "loading" | "empty" | "error" | "ready";
export type StreamConnectionState =
  | "idle"
  | "connecting"
  | "streaming"
  | "interrupted"
  | "completed"
  | "error";

export type NodeType = "terminal" | "hub" | "customer";
export type CustomerTier = "VIP" | "STANDARD" | "SPOT";
export type TransportMode = "TRUCK" | "RAIL" | "SEA";
export type SolverStatus = "OPTIMAL" | "FEASIBLE" | "INFEASIBLE" | "TIMEOUT" | "ERROR";
export type ParetoAnchor =
  | "MIN_COST"
  | "MIN_DELAY"
  | "PROTECT_VIP"
  | "MIN_CARBON"
  | "BALANCED";

export type FeedId =
  | "miteco_fuel_prices"
  | "open_meteo_weather"
  | "osrm_routes"
  | "dgt_datex2"
  | "ree_redata_grid";

export type FeedHealthStatus = "ok" | "stale" | "degraded" | "unverified" | "missing";

export interface FeedFreshnessApi {
  feed: FeedId;
  table: string;
  row_count: number;
  mode: string | null;
  requested_mode: string | null;
  degraded: boolean;
  degraded_row_count: number;
  snapshot_sha256: string[];
  expected_snapshot_sha256: string | null;
  snapshot_sha256_verified: boolean;
  source_url: string | null;
  latest_fetched_at: string | null;
  age_hours: number | null;
  max_age_hours: number;
  status: FeedHealthStatus;
  healthy: boolean;
  /** Optional headline telemetry metric emitted by F4-01 /lakehouse/health */
  headline_value?: number | string | null;
  headline_unit?: string | null;
  threshold_breached?: boolean;
  threshold_note?: string | null;
}

export interface DeltaTableStateApi {
  table_name: string;
  versions: number[];
  log_files: string[];
  row_counts: Record<string, number>;
}

export interface TableDiffSummaryApi {
  table_name: string;
  rows_before: number;
  rows_after: number;
  added_rows: number;
  removed_rows: number;
  changed_keys: string[];
}

export interface DeltaTransitionReportApi {
  from_version: number;
  to_version: number;
  tables: TableDiffSummaryApi[];
  added_rows_total: number;
  removed_rows_total: number;
  changed_tables: string[];
}

export interface DeltaHealthReportApi {
  bronze_dir: string;
  expected_versions: number[];
  latest_version: number | null;
  tables: DeltaTableStateApi[];
  transitions: DeltaTransitionReportApi[];
  healthy: boolean;
}

export interface QuarantineImpactReportApi {
  available: boolean;
  total_quarantine_records: number;
  injected_expected_records: number;
  injected_quarantined_records: number;
  coverage_pct: number;
  rejection_rule_counts: Record<string, number>;
  source_table_counts: Record<string, number>;
  phantom_shortfall_tonnes: number;
  corrupt_negative_stock_value_t: number | null;
  clean_inventory_quantity_t: number | null;
  would_trigger_phantom_infeasible: boolean;
  prevented_misallocation_eur: number;
  healthy: boolean;
}

export interface LakehouseHealthResponse {
  healthy: boolean;
  delta: DeltaHealthReportApi;
  feeds: {
    reference_time: string;
    max_age_hours: number;
    feeds: FeedFreshnessApi[];
    healthy: boolean;
  };
  quarantine: QuarantineImpactReportApi;
}

export interface ApiHealthResponse {
  status: string;
  app_mode?: AppRuntimeMode;
  external_feeds_mode?: "live" | "snapshot";
  decision_engine?: string;
  timestamp_utc?: string;
}

export interface FeedTickerItem {
  id: FeedId;
  shortName: string;
  sourceLabel: string;
  valueDisplay: string;
  unitDisplay: string;
  status: FeedHealthStatus | "offline";
  provenanceMode: "live" | "snapshot" | "offline";
  thresholdBreached: boolean;
  thresholdDetail: string | null;
  sha256Short: string | null;
  sha256Verified: boolean;
  fetchedAtUtc: string | null;
  rowCount: number | null;
  sourceUrl: string | null;
}

export type ScenarioId = "S1" | "S2" | "S3" | "S4" | "S5";

export interface ScenarioDescriptor {
  id: ScenarioId;
  incidentId: string;
  code: string;
  shortTitle: string;
  title: string;
  corridor: string;
  primaryMechanism: string;
}

export const HEADLINE_SCENARIOS: readonly ScenarioDescriptor[] = [
  {
    id: "S1",
    incidentId: "INC-F1-01",
    code: "TERM-CAR",
    shortTitle: "Cartagena",
    title: "Cartagena 72 h outage + Mediterranean storm",
    corridor: "Cartagena / Valencia / Madrid",
    primaryMechanism: "Addendum 7.2 cliff, Force Majeure 11.3, Valencia fork",
  },
  {
    id: "S2",
    incidentId: "INC-TAR-STRIKE",
    code: "TERM-TAR",
    shortTitle: "Tarragona",
    title: "Tarragona port strike + ADR Class 3 segregation",
    corridor: "Tarragona / Zaragoza / Valencia",
    primaryMechanism: "Rail min-lot shadow price, Waiver 4.1 arbitrage",
  },
  {
    id: "S3",
    incidentId: "INC-MAD-DRIFT",
    code: "HUB-MAD",
    shortTitle: "Madrid",
    title: "Madrid bottleneck + Bronze schema drift & quarantine",
    corridor: "Puertollano / Madrid / Zaragoza",
    primaryMechanism: "Delta v0 to v2 diff, -450 t phantom infeasible guard",
  },
  {
    id: "S4",
    incidentId: "INC-HUE-IIS",
    code: "TERM-HUE",
    shortTitle: "Huelva",
    title: "Huelva outage + dual-constraint IIS conflict",
    corridor: "Huelva / Puertollano / Madrid",
    primaryMechanism: "Minimal IIS conflict, spot-charter rescue option",
  },
  {
    id: "S5",
    incidentId: "INC-BIL-CARBON",
    code: "TERM-BIL",
    shortTitle: "Bilbao",
    title: "Bilbao delay + Scope 3 REData vs MITECO trade-off",
    corridor: "Bilbao / Zaragoza / Madrid",
    primaryMechanism: "3-axis Pareto carbon, Chaos HTTP 500, idempotent commit",
  },
] as const;

export const GRAPH_PIPELINE_NODES = [
  { id: "intake_node", label: "Intake", parallelGroup: null },
  { id: "impact_sql_agent", label: "Impact SQL", parallelGroup: "evidence" },
  { id: "contracts_rag_agent", label: "Contracts RAG", parallelGroup: "evidence" },
  { id: "evidence_join", label: "Evidence Join", parallelGroup: null },
  { id: "constraint_parser", label: "Constraint Parser", parallelGroup: null },
  { id: "optimizer_node", label: "MILP Optimizer", parallelGroup: null },
  { id: "waiver_arbitrage_node", label: "Waiver Arbitrage", parallelGroup: null },
  { id: "verifier_guardrail", label: "Verifier Guardrail", parallelGroup: null },
  { id: "dry_run_diff", label: "Dry-Run Diff", parallelGroup: null },
  { id: "hitl_approval", label: "HITL Gate", parallelGroup: null },
  { id: "erp_executor", label: "ACID Commit", parallelGroup: null },
] as const;

export type GraphNodeId = (typeof GRAPH_PIPELINE_NODES)[number]["id"];
export type NodeRunStatus =
  | "pending"
  | "running"
  | "completed"
  | "cached"
  | "interrupted"
  | "failed";

export interface PdfBboxCitation {
  pdf_id: string;
  page_number: number;
  clause_id: string;
  bbox: [number, number, number, number];
  verbatim_quote: string;
  doc_type?: string;
}

export interface ContradictionRecord {
  contradiction_id: string;
  severity: "CONTRADICTION_CRITICAL" | "CONTRADICTION_MODERATE" | "INFO";
  trap_class: string;
  erp_table: string;
  erp_row_pk: string;
  erp_value: string;
  contract_value: string;
  financial_delta_eur: number | null;
  citation: PdfBboxCitation;
}

export interface ParetoPointSummary {
  plan_id: string;
  anchor: ParetoAnchor;
  total_cost_eur: number;
  total_delay_hours: number;
  total_scope3_tco2e: number;
  vip_cliffs_triggered: number;
  status: SolverStatus;
}

export interface UnlockMoveSummary {
  waiver_id: string;
  title: string;
  mechanism: "RAIL_WAIVER" | "FORCE_MAJEURE" | "SPOT_CHARTER" | string;
  clause_id: string;
  fee_eur: number;
  gross_savings_eur: number;
  net_roi_eur: number;
  roi_multiple: number | null;
  telemetry_sha256: string | null;
  notice_deadline_hours: number | null;
  citation?: PdfBboxCitation;
}

/* --- Dry-Run SQL Diff, Auto-Drafted Legal Packet & HITL Execution Contracts --- */

export type LegalNoticeType = "INVOKE_FORCE_MAJEURE" | "APPLY_WAIVER";
export type HitlDecision = "APPROVED" | "REJECTED";
export type RunOutcome =
  | "interrupted"
  | "completed"
  | "rejected"
  | "committed"
  | "approved_no_commit"
  | "error";

export interface ErpDryRunDiff {
  incident_id?: string;
  thread_id?: string;
  branch_id?: string;
  plan_id?: string;
  selected_plan?: string;
  idempotency_key: string;
  sql_diff: string;
  diff_sha256: string | null;
  legal_notice_sha256: string | null;
  mutation_count?: number;
  rows_affected?: number;
  affected_tables?: string[];
}

export interface LegalPacketCitation {
  pdf_id: string;
  doc_type: string;
  entity_id: string;
  clause_id: string;
  page_number: number;
  bbox_json: [number, number, number, number];
  verbatim_quote: string;
  section_title?: string | null;
}

export interface TelemetryProofRecord {
  feed: string;
  filename: string;
  sha256: string;
  bytes: number;
  source_url: string;
  fetched_at: string;
  publication_time?: string | null;
}

export interface LegalNoticePacket {
  notice_id: string;
  notice_type: LegalNoticeType;
  incident_id: string;
  thread_id: string;
  branch_id: string;
  plan_id: string;
  issued_at: string;
  entity_id: string;
  counterparty: string;
  subject: string;
  unlock_id?: string | null;
  citations: LegalPacketCitation[];
  telemetry_proofs: TelemetryProofRecord[];
  fee_eur: number;
  gross_savings_eur?: number | null;
  net_roi_eur?: number | null;
  declaration: string;
  notice_text: string;
  legal_notice_sha256: string;
}

export interface HitlInterruptPayload {
  incident_id: string;
  thread_id: string;
  branch_id: string;
  branch_kind?: string;
  parent_branch_id?: string | null;
  idempotency_key: string;
  infeasible?: boolean;
  selected_plan?: Record<string, unknown> | null;
  dry_run_diff?: ErpDryRunDiff | null;
  legal_notice_packet?: LegalNoticePacket | null;
  telemetry_proofs?: TelemetryProofRecord[];
  verifier_guardrail?: Record<string, unknown> | null;
}

export interface HitlPayloadApiResponse {
  incident_id: string;
  thread_id: string;
  branch_id: string;
  checkpoint_id?: string | null;
  next_nodes: string[];
  payload: HitlInterruptPayload;
}

export interface ThreadPendingInterrupt {
  interrupt_id?: string | null;
  value?: HitlInterruptPayload;
}

export interface ThreadStateApiResponse {
  incident_id?: string | null;
  thread_id: string;
  branch_id?: string | null;
  checkpoint_id?: string | null;
  next_nodes: string[];
  pending_interrupts?: ThreadPendingInterrupt[];
  branches?: unknown[];
  state: Record<string, unknown>;
}

export interface HitlResumeRequestBody {
  decision: HitlDecision;
  actor: string;
  notes: string;
  selected_plan_id?: string | null;
  idempotency_key_override?: string | null;
  branch_id?: string | null;
}

export interface ErpExecutionReceipt {
  idempotency_key: string;
  applied: boolean;
  already_executed: boolean;
  rows_affected: number;
  diff_sha256: string;
  legal_notice_sha256: string;
  selected_plan: string;
  executed_by: string;
  executed_at: string;
}

/* --- Canonical Typed SSE Event Union (mirrors src/control_tower/api/events.py) --- */

export interface SseEventBase {
  incident_id: string;
  thread_id?: string;
  branch_id: string;
  stream_id?: string;
  seq?: number;
  timestamp?: string;
  timestamp_utc: string;
  sequence?: number;
}

export interface RunStartedEvent extends SseEventBase {
  event: "run_started";
  mode?: "run" | "resume" | "fork";
  parent_branch_id?: string | null;
  branch_kind?: string | null;
}

export interface RunCompletedEvent extends SseEventBase {
  event: "run_completed";
  outcome: RunOutcome;
  interrupt?: boolean;
  plan_status?: string | null;
  selected_plan_id?: string | null;
  checkpoint_id?: string | null;
}

export interface NodeStartedEvent extends SseEventBase {
  event: "node_started";
  node: GraphNodeId | string;
  cached?: boolean;
}

export interface NodeCompletedEvent extends SseEventBase {
  event: "node_completed";
  node: GraphNodeId | string;
  duration_ms: number;
  status?: string;
  cached?: boolean;
  summary?: string;
  output_keys?: string[];
  payload?: Record<string, unknown>;
}

export interface ContradictionDetectedEvent extends SseEventBase {
  event: "contradiction_detected";
  contradiction: ContradictionRecord;
}

export interface ParetoReadyEvent extends SseEventBase {
  event: "pareto_ready";
  status?: SolverStatus;
  plan_status?: SolverStatus | string | null;
  selected_plan_id?: string | null;
  points?: ParetoPointSummary[];
  pareto_frontier?: {
    status?: SolverStatus;
    plans?: ParetoPointSummary[];
    infeasible_exposure_eur?: number | null;
  };
  recommended_plan_id?: string | null;
  exposure_at_risk_eur?: number | null;
}

export interface UnlockMovesReadyEvent extends SseEventBase {
  event: "unlock_moves_ready";
  unlock_moves: UnlockMoveSummary[];
}

export interface InterruptWaitingEvent extends SseEventBase {
  event: "interrupt_waiting";
  checkpoint_id?: string;
  diff_sha256?: string | null;
  legal_notice_sha256?: string | null;
  idempotency_key?: string;
  payload?: HitlInterruptPayload;
}

export interface ForkCreatedEvent extends SseEventBase {
  event: "fork_created";
  parent_branch_id: string;
  branch_kind: "nl_constraint" | "unlock_move" | string;
  fork_reason?: string | null;
  zero_recompute?: boolean;
  recomputed_evidence_calls?: number;
  sql_executions?: number;
  rag_executions?: number;
  latency_ms?: number;
}

export interface ErpCommittedEvent extends SseEventBase {
  event: "erp_committed";
  receipt?: ErpExecutionReceipt;
  idempotency_key?: string;
  diff_sha256?: string;
  legal_notice_sha256?: string | null;
  rows_affected?: number;
  duplicate_prevented?: boolean;
}

export interface StreamErrorEvent extends SseEventBase {
  event: "error";
  code?: string;
  error_type?: string;
  stage?: string | null;
  message: string;
  recoverable: boolean;
}

export type ControlTowerSseEvent =
  | RunStartedEvent
  | RunCompletedEvent
  | NodeStartedEvent
  | NodeCompletedEvent
  | ContradictionDetectedEvent
  | ParetoReadyEvent
  | UnlockMovesReadyEvent
  | InterruptWaitingEvent
  | ForkCreatedEvent
  | ErpCommittedEvent
  | StreamErrorEvent;

export type ControlTowerSseEventName = ControlTowerSseEvent["event"];
