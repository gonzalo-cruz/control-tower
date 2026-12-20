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
  added_samples?: Record<string, unknown>[];
  removed_samples?: Record<string, unknown>[];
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
  injected_corrupt_expected?: number;
  injected_corrupt_quarantined?: number;
  malformed_xml_expected?: number;
  malformed_xml_quarantined?: number;
  injected_missing_records?: string[];
  extra_quarantine_records?: number;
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

export interface LakehouseDeltaDiffResponse {
  schema_version: string;
  bronze_dir: string;
  versions: number[];
  latest_version: number | null;
  tables: DeltaTableStateApi[];
  transitions: DeltaTransitionReportApi[];
  quarantine: QuarantineImpactReportApi;
  healthy: boolean;
}

export interface QuarantineRecordRowApi {
  quarantine_id: string;
  source_table: string;
  record_pk: string;
  rejection_rule: string;
  raw_payload_json: string;
  detected_at: string | null;
}

export interface QuarantineRecordsResponse {
  available: boolean;
  total_count: number;
  filtered_count: number;
  returned_count: number;
  source_table_counts: Record<string, number>;
  rejection_rule_counts: Record<string, number>;
  records: QuarantineRecordRowApi[];
}

export interface MedallionTableSummaryApi {
  schema_name: "bronze" | "silver" | "gold";
  table_name: string;
  row_count: number;
  latest_version: number | null;
  log_file: string | null;
}

export interface MedallionLayerSummaryApi {
  layer: "bronze" | "silver" | "gold";
  engine: string;
  available: boolean;
  table_count: number;
  total_rows: number;
  tables: MedallionTableSummaryApi[];
}

export interface MedallionFlowResponse {
  available: boolean;
  bronze_dir: string;
  warehouse_path: string;
  delta_versions: number[];
  latest_delta_version: number | null;
  layers: MedallionLayerSummaryApi[];
}

export interface FeedFreshnessReportResponse {
  reference_time: string;
  max_age_hours: number;
  feeds: FeedFreshnessApi[];
  healthy: boolean;
}

export interface AblationRowApi {
  engine: string;
  display_name: string;
  requested_engine: string;
  effective_engines: string[];
  decisions: number;
  fallback_decisions: number;
  gate_latency_p50_ms: number;
  gate_latency_p95_ms: number;
  cost_eur_per_100_incidents: number;
  contradiction_f1: number;
  contradiction_precision: number;
  contradiction_recall: number;
  escalation_tier_accuracy: number;
  constraint_parser_accuracy: number;
  brier_score: number;
  ece: number;
  calibration_samples: number;
  parse_cases: number;
  guardrail_cases: number;
}

export interface EvalMetricResultApi {
  name: string;
  value: number;
  unit: string;
  threshold: string;
  passed: boolean;
  details: Record<string, unknown>;
}

export interface AblationResponse {
  split: "dev" | "golden";
  available: boolean;
  source_path: string;
  generated_at: string | null;
  rows: AblationRowApi[];
  metrics: EvalMetricResultApi[];
  all_passed: boolean | null;
}

export interface ChaosScenarioResultApi {
  scenario_id: string;
  title: string;
  fault_injected: string;
  acceptance: string;
  status: "PASS" | "FAIL";
  passed: boolean;
  duration_ms: number;
  summary: string;
  evidence: Record<string, unknown>;
  error: string | null;
}

export interface ChaosReportResponse {
  schema_version: string;
  generated_at: string;
  seed: number;
  requested_mode: string;
  total: number;
  passed: number;
  failed: number;
  all_passed: boolean;
  duration_ms: number;
  scenarios: ChaosScenarioResultApi[];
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
    incidentId: "INC-CAR-OUTAGE",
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

/* --- Canonical Typed SSE Event Union (9 event types per docs/01-project-spec.md) --- */

export interface SseEventBase {
  incident_id: string;
  thread_id?: string;
  branch_id: string;
  timestamp_utc: string;
  sequence?: number;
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
  cached?: boolean;
  summary?: string;
  payload?: Record<string, unknown>;
}

export interface ContradictionDetectedEvent extends SseEventBase {
  event: "contradiction_detected";
  contradiction: ContradictionRecord;
}

export interface ParetoReadyEvent extends SseEventBase {
  event: "pareto_ready";
  status: SolverStatus;
  points: ParetoPointSummary[];
  recommended_plan_id: string | null;
  exposure_at_risk_eur?: number | null;
}

export interface UnlockMovesReadyEvent extends SseEventBase {
  event: "unlock_moves_ready";
  unlock_moves: UnlockMoveSummary[];
}

export interface InterruptWaitingEvent extends SseEventBase {
  event: "interrupt_waiting";
  checkpoint_id: string;
  diff_sha256: string | null;
  legal_notice_sha256: string | null;
  idempotency_key: string;
  payload?: Record<string, unknown>;
}

export interface ForkCreatedEvent extends SseEventBase {
  event: "fork_created";
  parent_branch_id: string;
  branch_kind: "nl_constraint" | "unlock_move";
  fork_reason: string;
  recomputed_evidence_calls: number;
  latency_ms?: number;
}

export interface ErpCommittedEvent extends SseEventBase {
  event: "erp_committed";
  idempotency_key: string;
  diff_sha256: string;
  legal_notice_sha256: string | null;
  rows_affected: number;
  duplicate_prevented?: boolean;
}

export interface StreamErrorEvent extends SseEventBase {
  event: "error";
  code: string;
  message: string;
  recoverable: boolean;
}

export type ControlTowerSseEvent =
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
