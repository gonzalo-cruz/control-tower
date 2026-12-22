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
export type InspectorTab = "graph" | "pareto" | "forensics" | "commit" | "copilot";
export type AppRuntimeMode = "replay" | "live";
export type CascadeCompareMode = "no_action" | "v1" | "fork-1" | "fork-2";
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
  effective_decision_engine?: string;
  live_admin_key_required?: boolean;
  llm_disabled?: boolean;
  llm_max_calls_per_run?: number;
  llm_max_cost_per_run_eur?: number;
  llm_daily_budget_eur?: number;
  llm_daily_spend_eur?: number;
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

export interface OsrmRouteView {
  route_id: string;
  source_node_id: string;
  target_node_id: string;
  corridor: string;
  distance_km: number;
  duration_hours: number;
  coordinates: [number, number][];
}

export interface SeaLaneView {
  edge_id: string;
  source_node_id: string;
  target_node_id: string;
  corridor: string;
  basin: "MEDITERRANEAN" | "ATLANTIC" | "CANTABRIC" | string;
  version: string;
  coordinates: [number, number][];
}

export interface NodeWeatherView {
  node_id: string;
  wave_height_m: number | null;
  wind_gusts_kmh: number | null;
  wind_speed_kmh: number | null;
  temperature_c: number | null;
  precipitation_mm: number | null;
  storm_alert: boolean;
}

export type DgtAlertLevel = "NEGRO" | "ROJO" | "NARANJA" | "AMARILLO" | "BLANCO";

export interface DgtIncidentPinView {
  incident_id: string;
  road_name: string;
  corridor_id: string;
  latitude: number;
  longitude: number;
  province: string | null;
  municipality: string | null;
  cause_type: string | null;
  alert_level: DgtAlertLevel;
  is_closure: boolean;
  is_full_closure: boolean;
  force_majeure_eligible: boolean;
  telemetry_sha256: string;
}

export interface NodeInventoryBaselineView {
  node_id: string;
  total_tonnes: number;
  capacity_tonnes: number;
  by_sku_tonnes: Record<string, number>;
}

export interface GeospatialTelemetryProvenance {
  mode: "live" | "snapshot";
  osrm_sha256: string;
  open_meteo_sha256: string;
  dgt_sha256: string;
  sea_lanes_sha256?: string;
}

export interface GeospatialThresholds {
  wave_storm_m: number;
  wave_swell_warn_m: number;
  wind_gust_storm_kmh: number;
}

export interface NetworkTelemetryResponse {
  osrm_routes: OsrmRouteView[];
  sea_lanes?: SeaLaneView[];
  marine_weather: NodeWeatherView[];
  dgt_incidents: DgtIncidentPinView[];
  dgt_total_count: number;
  dgt_force_majeure_count: number;
  node_inventories: NodeInventoryBaselineView[];
  thresholds?: GeospatialThresholds;
  provenance: GeospatialTelemetryProvenance;
}

export interface SolverFlowRecord {
  edge_id: string;
  source_node_id: string;
  target_node_id: string;
  mode: TransportMode;
  sku_id: string;
  bucket_index: number;
  arrival_bucket: number;
  tonnes: number;
  cost_eur: number;
  co2_t: number;
}

export interface InventoryTrajectoryPoint {
  node_id: string;
  sku_id: string;
  bucket_index: number;
  ending_tonnes: number;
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
    incidentId: "INC-F2-01",
    code: "TERM-TAR",
    shortTitle: "Tarragona",
    title: "Tarragona port strike + ADR Class 3 segregation",
    corridor: "Tarragona / Zaragoza / Valencia",
    primaryMechanism: "Rail min-lot shadow price, Waiver 4.1 arbitrage",
  },
  {
    id: "S3",
    incidentId: "INC-F4-01",
    code: "HUB-MAD",
    shortTitle: "Madrid",
    title: "Madrid bottleneck + Bronze schema drift & quarantine",
    corridor: "Puertollano / Madrid / Zaragoza",
    primaryMechanism: "Delta v0 to v2 diff, -450 t phantom infeasible guard",
  },
  {
    id: "S4",
    incidentId: "INC-F5-01",
    code: "TERM-HUE",
    shortTitle: "Huelva",
    title: "Huelva outage + dual-constraint IIS conflict",
    corridor: "Huelva / Puertollano / Madrid",
    primaryMechanism: "Minimal IIS conflict, spot-charter rescue option",
  },
  {
    id: "S5",
    incidentId: "INC-F3-01",
    code: "TERM-BIL",
    shortTitle: "Bilbao",
    title: "Bilbao delay + Scope 3 REData vs MITECO trade-off",
    corridor: "Bilbao / Zaragoza / Madrid",
    primaryMechanism: "3-axis Pareto carbon, Chaos HTTP 500, idempotent commit",
  },
] as const;

export const GRAPH_PIPELINE_NODES = [
  { id: "intake", label: "Intake", sublabel: "Telemetry hash", parallelGroup: null },
  { id: "impact_sql_agent", label: "Impact SQL", sublabel: "DuckDB Gold", parallelGroup: "evidence" },
  { id: "contracts_rag_agent", label: "Contracts RAG", sublabel: "pgvector + bbox", parallelGroup: "evidence" },
  { id: "evidence_join", label: "Evidence Join", sublabel: "Checkpoint anchor", parallelGroup: null },
  { id: "constraint_parser", label: "Constraint Parser", sublabel: "System 1 / NL", parallelGroup: null },
  { id: "optimizer", label: "MILP Optimizer", sublabel: "72 h Pareto + IIS", parallelGroup: null },
  { id: "waiver_arbitrage", label: "Waiver Arbitrage", sublabel: "Shadow price -> RAG", parallelGroup: null },
  { id: "verifier_guardrail", label: "Verifier Guardrail", sublabel: "Physics + System 1", parallelGroup: null },
  { id: "dry_run_diff", label: "Dry-Run Diff", sublabel: "SQL + Legal Packet", parallelGroup: null },
  { id: "hitl_approval", label: "HITL Gate", sublabel: "interrupt() gate", parallelGroup: null },
  { id: "erp_executor", label: "ACID Commit", sublabel: "idempotency_key", parallelGroup: null },
] as const;

export type GraphNodeId = (typeof GRAPH_PIPELINE_NODES)[number]["id"];
export type BranchKind = "baseline" | "nl_constraint" | "unlock_move";
export type NodeRunStatus =
  | "pending"
  | "running"
  | "completed"
  | "cached"
  | "skipped"
  | "interrupted"
  | "failed";

export interface BranchRecordApi {
  thread_id: string;
  branch_id: string;
  parent_branch_id: string | null;
  branch_kind: BranchKind;
  checkpoint_id: string;
  parent_checkpoint_id: string | null;
  next_nodes: string[];
  fork_reason: string | null;
  status: string | null;
  total_cost_eur: number | null;
  total_delay_hours: number | null;
  total_co2_t: number | null;
  sql_executions: number;
  rag_executions: number;
}

export interface BranchListResponseApi {
  thread_id: string;
  branches: BranchRecordApi[];
}

export interface PdfBboxCitation {
  pdf_id: string;
  page_number: number;
  clause_id: string;
  bbox: [number, number, number, number];
  verbatim_quote: string;
  doc_type?: string;
}

export type JsonScalar = string | number | boolean | null;

export interface BackendClauseCitation {
  pdf_id: string;
  doc_type: string;
  entity_id: string;
  clause_id: string;
  page_number: number;
  bbox_json: [number, number, number, number];
  verbatim_quote: string;
}

export interface ContractClauseBoxApi {
  clause_id: string;
  section_title: string;
  bbox_json: [number, number, number, number];
  pixel_bbox: [number, number, number, number];
  verbatim_quote: string;
}

export interface ContractPageMetadataApi {
  pdf_id: string;
  filename: string;
  doc_type: string | null;
  entity_id: string | null;
  page_number: number;
  page_count: number | null;
  dpi: number;
  width_pt: number;
  height_pt: number;
  width_px: number;
  height_px: number;
  pdf_sha256: string;
  image_url: string;
  metadata_url: string;
  clauses: ContractClauseBoxApi[];
}

export interface BackendContractContradiction {
  contradiction_id: string;
  contradiction_class:
    | "stale_erp_vs_addendum_cliff"
    | "hidden_carrier_surcharge_min_lot_adr"
    | "force_majeure_eligibility"
    | "scope3_carbon_excess_penalty"
    | string;
  severity: "LOW" | "MEDIUM" | "HIGH" | "CRITICAL" | string;
  requires_escalation: boolean;
  entity_table: string;
  entity_id: string;
  erp_record_pk: string;
  pdf_id: string;
  doc_type: string;
  page_number: number;
  clause_id: string;
  section_title: string;
  bbox_json: [number, number, number, number];
  verbatim_quote: string;
  erp_facts: Record<string, JsonScalar>;
  contract_facts: Record<string, JsonScalar>;
  description: string;
  superseded_citation?: BackendClauseCitation | null;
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

export type UnlockMoveType =
  | "APPLY_WAIVER"
  | "INVOKE_FORCE_MAJEURE"
  | "SPOT_CHARTER";

export interface StructuredUnlockActionPayload {
  move_type: UnlockMoveType;
  unlock_id?: string;
  clause_id?: string;
}

export interface BindingBottleneckSummary {
  constraint_id: string;
  category: string;
  shadow_price_eur_per_unit: number;
  unit: string;
  node_id: string | null;
  edge_id: string | null;
  sku_id: string | null;
  mode: TransportMode | null;
  bucket_label: string | null;
  description: string;
}

export interface IisConflictSummary {
  constraint_ids: string[];
  constraint_kinds: Record<string, string>;
  total_shortfall_tonnes: number;
  shortfall_by_sku_t: Record<string, number>;
  relaxation_candidates: string[];
  explanation: string;
}

export interface SensitivityReportSummary {
  status: "FEASIBLE" | "INFEASIBLE" | "ERROR";
  analysis_time_ms: number | null;
  binding_bottlenecks: BindingBottleneckSummary[];
  iis: IisConflictSummary | null;
}

export type ContradictionInput = ContradictionRecord | BackendContractContradiction;

export interface ParetoPointSummary {
  plan_id: string;
  anchor: ParetoAnchor;
  total_cost_eur: number;
  total_delay_hours: number;
  weighted_transit_hours?: number;
  total_scope3_tco2e: number;
  /** Customer IDs whose factory stoppage cliff triggered (mirrors PlanMetrics.vip_cliffs_triggered). */
  vip_cliffs_triggered: string[];
  status: SolverStatus;
  transport_cost_eur?: number;
  cliff_penalty_eur?: number;
  sla_penalty_eur?: number;
  waiver_fee_eur?: number;
  truck_share_pct?: number;
  rail_share_pct?: number;
  sea_share_pct?: number;
  total_delivered_tonnes?: number;
  unmet_final_tonnes?: number;
  vip_late_hours?: number;
  flows?: SolverFlowRecord[];
  inventory_trajectory?: InventoryTrajectoryPoint[];
}

export interface ParetoBranchSnapshot {
  branchId: string;
  points: ParetoPointSummary[];
  selectedPlanId: string | null;
  appliedReliefEur: number;
}

export interface BackendWaiverRelaxation {
  waiver_id: string;
  fee_eur: number;
  waive_rail_min_lots: boolean;
  waived_rail_edge_ids: string[];
  lifted_constraint_ids: string[];
  extra_terminal_supply_t: Record<string, Record<string, number>>;
  extra_edge_capacity_pct: number;
  sla_penalty_discount_pct: number;
  sla_waived_customer_ids: string[];
  cliff_waived_customer_ids: string[];
}

export interface BackendUnlockMove {
  unlock_id: string;
  move_type: "APPLY_WAIVER" | "INVOKE_FORCE_MAJEURE" | "SPOT_CHARTER" | string;
  pdf_id: string;
  doc_type: string;
  entity_id: string;
  clause_id: string;
  page_number: number;
  bbox_json: [number, number, number, number];
  verbatim_quote: string;
  source_bottleneck_ids: string[];
  waiver: BackendWaiverRelaxation;
  fee_eur: number;
  baseline_cost_eur: number;
  counterfactual_cost_eur: number;
  gross_savings_eur: number;
  net_roi_eur: number;
  roi_ratio: number | null;
  exposure_basis: string;
  rescues_infeasible: boolean;
  unmet_avoided_tonnes: number;
  telemetry_sha256: string | null;
  verified: boolean;
  roi_verified: boolean;
  citation_verified_independently: boolean;
  verification_issues: string[];
  counterfactual_plan_id: string;
  counterfactual_status: SolverStatus | string;
  solve_time_ms: number;
}

export interface UnlockMoveSummary {
  waiver_id: string;
  move_type: UnlockMoveType;
  title: string;
  mechanism: "RAIL_WAIVER" | "FORCE_MAJEURE" | "SPOT_CHARTER" | string;
  clause_id: string;
  entity_id?: string | null;
  fee_eur: number;
  gross_savings_eur: number;
  net_roi_eur: number;
  roi_multiple: number | null;
  baseline_cost_eur?: number | null;
  counterfactual_cost_eur?: number | null;
  counterfactual_status?: SolverStatus | null;
  rescues_infeasible?: boolean;
  unmet_avoided_tonnes?: number;
  roi_verified?: boolean;
  verified?: boolean;
  solve_time_ms?: number | null;
  source_bottleneck_ids?: string[];
  telemetry_sha256: string | null;
  notice_deadline_hours: number | null;
  citation?: PdfBboxCitation;
}

export type UnlockMoveInput = BackendUnlockMove | UnlockMoveSummary;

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

/* --- Canonical Typed SSE Event Union (11 event types matching api/events.py) --- */

export interface SseEventBase {
  incident_id: string;
  thread_id?: string;
  branch_id: string;
  stream_id?: string;
  seq?: number;
  sequence?: number;
  timestamp?: string;
  timestamp_utc: string;
}

export interface RunStartedEvent extends SseEventBase {
  event: "run_started";
  mode?: "run" | "resume" | "fork";
  parent_branch_id?: string | null;
  branch_kind?: BranchKind | null;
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
  status?: "completed" | "skipped" | "interrupted" | "failed";
  duration_ms: number;
  output_keys?: string[];
  cached?: boolean;
  summary?: string;
  tokens?: number | null;
  prompt_tokens?: number | null;
  completion_tokens?: number | null;
  total_tokens?: number | null;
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
  sensitivity?: SensitivityReportSummary | null;
  applied_constraint_ids?: string[];
  applied_waiver_ids?: string[];
  infeasible_reason?: string | null;
  /* Canonical backend wire fields (api/events.py) */
  pareto_frontier?: {
    status?: SolverStatus;
    plans?: Array<{
      plan_id: string;
      anchor: ParetoAnchor;
      status?: SolverStatus;
      metrics?: {
        total_cost_eur?: number;
        total_delay_hours?: number;
        total_co2_t?: number;
        total_scope3_tco2e?: number;
        vip_cliffs_triggered?: string[] | number;
      };
    }>;
  };
  sensitivity_report?: Record<string, unknown> | null;
  selected_plan_id?: string | null;
  plan_status?: SolverStatus | string | null;
}

export interface BranchSnapshot {
  branchId: string;
  parentBranchId: string | null;
  label: string;
  branchKind: "baseline" | "nl_constraint" | "unlock_move";
  status: SolverStatus;
  paretoPoints: ParetoPointSummary[];
  selectedPlanId: string | null;
  exposureEur: number | null;
  /** Applied waiver/Force Majeure net savings deducted on this branch (EUR). */
  appliedWaiverSavingsEur: number;
  appliedConstraintIds: string[];
  appliedWaiverIds: string[];
  bannedNodeIds: string[];
  infeasibleReason: string | null;
  unlockMoves: UnlockMoveInput[];
  latencyMs: number | null;
  recomputedEvidenceCalls: number;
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
  idempotency_key: string;
  payload?: HitlInterruptPayload;
}

export interface ForkCreatedEvent extends SseEventBase {
  event: "fork_created";
  parent_branch_id: string;
  branch_kind: BranchKind;
  fork_reason: string | null;
  source_checkpoint_id?: string;
  fork_checkpoint_id?: string;
  recomputed_evidence_calls: number;
  zero_recompute?: boolean;
  sql_executions?: number;
  rag_executions?: number;
  latency_ms?: number;
}

export interface ErpCommittedEvent extends SseEventBase {
  event: "erp_committed";
  idempotency_key?: string;
  diff_sha256?: string;
  legal_notice_sha256?: string | null;
  rows_affected?: number;
  already_executed?: boolean;
  receipt?: Partial<ErpExecutionReceipt> & Record<string, unknown>;
}

export interface RunCompletedEvent extends SseEventBase {
  event: "run_completed";
  outcome: RunOutcome;
  interrupt?: boolean;
  plan_status?: string | null;
  selected_plan_id?: string | null;
  checkpoint_id?: string | null;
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
  | RunCompletedEvent
  | StreamErrorEvent;

export type ControlTowerSseEventName = ControlTowerSseEvent["event"];

/* --- v2.0 Contracts: Watchdog Recommendations (V20-03), Risk Envelope (V20-02), What-If/Why/Post-mortem (V20-05) --- */

export type AlertSeverity = "low" | "medium" | "high" | "critical";
export type BreachKind = "threshold" | "ewma_shock" | "threshold+ewma_shock";
export type RecommendationStatus = "pending" | "approved" | "rejected";

export interface WatchdogAlert {
  dedupe_key: string;
  source: string;
  entity_id: string;
  metric: string;
  value: number;
  unit: string;
  threshold: number;
  comparison: "ge" | "gt" | "le" | "lt";
  severity: AlertSeverity;
  breach_kind: BreachKind;
  ewma_value: number;
  previous_ewma: number | null;
  sample_count: number;
  observed_at: string;
  telemetry_sha256: string;
  description: string;
  details: Record<string, string>;
}

export interface RecommendationAction {
  move_type: UnlockMoveType;
  unlock_id: string;
  clause_id: string;
  fork_reason: string;
}

export interface ExpectedImpact {
  baseline_cost_eur: number;
  expected_cost_eur: number;
  expected_cost_delta_eur: number;
  expected_savings_eur: number;
  fee_eur: number;
  expected_delay_hours: number;
  expected_scope3_tco2e: number;
  unmet_avoided_tonnes: number;
  solver_status: SolverStatus;
  counterfactual_plan_id: string;
  counterfactual_status: SolverStatus;
}

export interface CausalShadowPrice {
  constraint_id: string;
  category: string;
  shadow_price_eur_per_unit: number;
  unit: "tonne" | "lot" | string;
  edge_id: string | null;
  node_id: string | null;
  sku_id: string | null;
  mode: string | null;
  bucket_index: number | null;
  bucket_label: string | null;
  source_constraint_id: string | null;
  current_rhs: number;
  slack: number;
  description: string;
  matched_unlock_source_ids: string[];
}

export interface RecommendationCitation {
  pdf_id: string;
  doc_type: string;
  entity_id: string;
  clause_id: string;
  page_number: number;
  bbox_json: [number, number, number, number];
  verbatim_quote: string;
}

export interface RecommendationHashes {
  alert_sha256: string;
  trigger_evidence_sha256: string;
  solver_evidence_sha256: string;
  citation_sha256: string;
  telemetry_proof_sha256: string | null;
  dry_run_diff_sha256: string | null;
  legal_notice_sha256: string | null;
  evidence_sha256: string;
}

export interface RecommendationCard {
  recommendation_id: string;
  dedupe_key: string;
  incident_id: string;
  scenario_code: string | null;
  thread_id: string;
  source_branch_id: string;
  trigger: WatchdogAlert;
  action: RecommendationAction;
  title: string;
  summary: string;
  expected_impact: ExpectedImpact;
  net_roi_eur: number;
  roi_ratio: number | null;
  shadow_price: CausalShadowPrice;
  citation: RecommendationCitation;
  evidence_hashes: RecommendationHashes;
  created_at: string;
  card_sha256: string;
}

export interface WatchdogRecommendationRecord {
  recommendation_id: string;
  queue_id: number;
  dedupe_key: string;
  incident_id: string;
  thread_id: string;
  status: RecommendationStatus;
  card: RecommendationCard;
  card_sha256: string;
  actor: string | null;
  reason: string | null;
  branch_id: string | null;
  created_at: string;
  updated_at: string;
  decided_at: string | null;
}

export interface WatchdogRecommendationListResponse {
  count: number;
  items: WatchdogRecommendationRecord[];
}

export interface WatchdogScanResult {
  scanned_at: string;
  duration_ms: number;
  sources: string[];
  observations_evaluated: number;
  alerts_detected: number;
  queue_inserted: number;
  queue_deduped: number;
  recommendations_created: number;
  recommendations: RecommendationCard[];
}

export interface WatchdogDecisionResult {
  recommendation_id: string;
  queue_id: number;
  status: "approved" | "rejected";
  actor: string;
  reason: string | null;
  branch_id: string | null;
  decided_at: string;
  card_sha256: string;
  audit_event_id: number | null;
}

export interface RiskDistribution {
  p50: number;
  p90: number;
  mean: number;
  min: number;
  max: number;
}

export interface RiskScenarioMetrics {
  scenario_index: number;
  scenario_seed: number;
  event_count: number;
  event_types: string[];
  events_sha256: string;
  cost_eur: number;
  delay_hours: number;
  scope3_tco2e: number;
  cost_delta_eur: number;
  delay_delta_hours: number;
  scope3_delta_tco2e: number;
}

export interface RiskEnvelope {
  incident_id: string;
  seed: number;
  scenario: string;
  event_rate: number;
  n_scenarios: number;
  horizon_hours: number;
  baseline_cost_eur: number;
  baseline_delay_hours: number;
  baseline_scope3_tco2e: number;
  cost_eur: RiskDistribution;
  delay_hours: RiskDistribution;
  scope3_tco2e: RiskDistribution;
  var_95_eur: number;
  var_95_loss_eur: number;
  events_sha256: string;
  scenarios: RiskScenarioMetrics[];
}

export interface RiskScenarioFrame {
  stream_id: string;
  seq: number;
  metrics: RiskScenarioMetrics;
}

export interface RiskEnvelopeFrame {
  stream_id: string;
  seq: number;
  envelope: RiskEnvelope;
  total_compute_ms: number;
}

export type WhatIfConstraintKind = "ban_node" | "ban_edge" | "ban_mode";

export interface WhatIfConstraintInput {
  kind: WhatIfConstraintKind;
  target_id: string;
  nl_text?: string;
}

export interface WhatIfConstraintDslItem {
  kind: WhatIfConstraintKind;
  target_id: string;
  nl_text: string;
  constraint_id?: string | null;
}

export interface WhatIfDsl {
  raw_text: string | null;
  constraints: WhatIfConstraintDslItem[];
  warnings: string[];
  confidence: number;
  requires_review: boolean;
  source: "nl" | "structured" | "mixed";
}

export interface WhatIfRequestBody {
  nl_command?: string | null;
  nl_text?: string | null;
  pending_nl_constraints?: string[];
  constraints?: WhatIfConstraintInput[];
  thread_id?: string | null;
  branch_id?: string | null;
}

export interface WhatIfResponse {
  incident_id: string;
  thread_id: string | null;
  branch_id: string | null;
  dsl: WhatIfDsl;
  operator_constraints: Array<{
    constraint_id: string;
    kind: WhatIfConstraintKind;
    target_id: string;
    nl_text: string;
  }>;
  warnings: string[];
  requires_review: boolean;
  status: SolverStatus | string;
  feasible: boolean;
  selected_plan: Record<string, unknown> | null;
  pareto_frontier: {
    status?: SolverStatus;
    plans?: Array<Record<string, unknown>>;
    applied_constraint_ids?: string[];
    applied_waiver_ids?: string[];
    infeasible_reason?: string | null;
  };
  sensitivity_report: SensitivityReportSummary | null;
  iis: IisConflictSummary | null;
  cost_eur: number;
  deterministic: boolean;
}

export interface WhyPlanMetrics {
  total_cost_eur: number;
  total_delay_hours: number;
  weighted_transit_hours?: number;
  scope3_tco2e: number;
  vip_cliffs_triggered?: string[];
}

export type AlternativeReason =
  | "higher_cost"
  | "higher_delay"
  | "higher_carbon"
  | "pareto_tradeoff"
  | "dominates_selected"
  | "dominated_by_selected";

export interface DiscardedAlternative {
  plan_id: string;
  anchor: string;
  status: string;
  metrics: WhyPlanMetrics;
  delta_cost_eur: number;
  delta_delay_hours: number;
  delta_scope3_tco2e: number;
  reason: AlternativeReason;
  summary: string;
}

export interface ConstraintMarginalCost {
  constraint_id: string;
  kind: string;
  target_id: string;
  description: string;
  binding: boolean;
  restores_feasibility: boolean;
  baseline_status: string;
  relaxation_status: string;
  baseline_cost_eur: number | null;
  relaxed_cost_eur: number | null;
  marginal_cost_eur: number | null;
  marginal_delay_hours: number | null;
  marginal_scope3_tco2e: number | null;
  relaxed_plan_id: string | null;
  explanation: string;
}

export interface WhyThisPlanReport {
  incident_id: string;
  branch_id: string | null;
  status: string;
  selected_plan_id: string | null;
  selected_anchor: string | null;
  selected_metrics: WhyPlanMetrics | null;
  pareto_frontier_size: number;
  alternatives: DiscardedAlternative[];
  marginal_constraints: ConstraintMarginalCost[];
  sensitivity_status: string | null;
  iis_constraint_ids: string[];
  explanation: string;
  deterministic: boolean;
  cost_eur: number;
}

export interface PostMortemDownloadReceipt {
  filename: string;
  pdfSha256: string | null;
  signature: string | null;
  contentSha256: string | null;
  ledgerSignature: string | null;
  costEur: string;
  sizeBytes: number;
}

/* --- v2.1 Contracts: Stochastic Event Engine (POST /sim/events), Ops Copilot (V21-03), Node Replay Audit --- */

export type StochasticEventType =
  | "PORT_STRIKE"
  | "CORRIDOR_CLOSURE_DGT"
  | "MARINE_STORM"
  | "REFINERY_OUTAGE"
  | "CARRIER_CAPACITY_DROP"
  | "DEMAND_SPIKE"
  | "FUEL_PRICE_SHOCK"
  | "CONTRACT_ADDENDUM"
  | "WAREHOUSE_FAULT"
  | "CUSTOMS_INSPECTION";

export type ScrubberSpeed = 0.5 | 1 | 2;

export interface SeverityCurvePoint {
  offset_hours: number;
  severity_pct: number;
}

export interface StochasticLegalTrigger {
  kind: string;
  clause_id: string;
  title: string;
  requires_written_notice: boolean;
  notice_window_hours: number | null;
  evidence_feed: string;
}

export interface StochasticEventCascade {
  cascade_id: string;
  source_event_type: StochasticEventType;
  target_event_type: StochasticEventType;
  delay_hours: number;
  severity_pct: number;
  impact_pct: number;
  affected_node_ids: string[];
  affected_edge_ids: string[];
  affected_modes: TransportMode[];
  affected_sku_ids: string[];
  rationale: string;
}

export interface StochasticEvent {
  event_id: string;
  stream_id: string;
  sequence: number;
  event_type: StochasticEventType;
  scenario: string;
  seed: number;
  occurred_at: string;
  duration_hours: number;
  severity: AlertSeverity;
  severity_score: number;
  curve_shape: string;
  severity_curve: SeverityCurvePoint[];
  affected_node_ids: string[];
  affected_edge_ids: string[];
  affected_modes: TransportMode[];
  affected_sku_ids: string[];
  legal_trigger: StochasticLegalTrigger;
  telemetry_measurements: Record<string, number>;
  telemetry_proof_sha256: string;
  cascades: StochasticEventCascade[];
}

export interface SimEventBatchSummary {
  stream_id: string;
  seed: number;
  scenario: string;
  event_rate: number;
  horizon_hours: number;
  event_count: number;
  event_types: StochasticEventType[];
  events_sha256: string;
  persisted: boolean;
  bronze_table: string | null;
  bronze_version: number | null;
  rows_written: number;
}

export interface SimEventsRequestBody {
  seed?: number;
  scenario?: string;
  event_rate?: number;
  horizon_hours?: number;
  persist?: boolean;
}

export type CopilotToolName =
  | "sql_query"
  | "contract_rag"
  | "audit_replay"
  | "lakehouse_status"
  | "memory_search"
  | "carrier_reliability";

export interface CopilotVerifiedCitation {
  pdf_id: string;
  doc_type: string;
  entity_id: string;
  clause_id: string;
  page_number: number;
  bbox_json: [number, number, number, number];
  verbatim_quote: string;
  verified: boolean;
  injection_detected?: boolean;
  injection_risk?: string;
  injection_flags?: string[];
  source?: string;
}

export interface CopilotToolCall {
  tool: CopilotToolName | string;
  arguments: Record<string, unknown>;
  ok: boolean;
  summary: string;
  latency_ms: number;
  read_only: boolean;
  result: Record<string, unknown>;
  citations: CopilotVerifiedCitation[];
  error: string | null;
}

export interface CopilotAskRequestBody {
  question: string;
  incident_id?: string | null;
  thread_id?: string | null;
  branch_id?: string | null;
  tool?: CopilotToolName | null;
  arguments?: Record<string, unknown>;
  top_k?: number;
}

export interface CopilotAnswerResponse {
  question: string;
  answer: string;
  mode: "deterministic" | string;
  read_only: boolean;
  tool_calls: CopilotToolCall[];
  citations: CopilotVerifiedCitation[];
  rate_limit_remaining: number | null;
}

export interface NodeAuditRecord {
  run_id: string;
  incident_id: string;
  thread_id: string;
  branch_id: string;
  node_name: string;
  status: "completed" | "skipped" | "interrupted" | "failed" | "cached" | string;
  input: Record<string, unknown>;
  output: Record<string, unknown>;
  prompt_hash: string;
  cost_eur: number;
  latency_ms: number;
  llm_calls: number;
  cache_hits: number;
  fallback_used: boolean;
  role: string;
  subgraph: string;
  source: string;
  created_at: string;
}

export interface NodeAuditResponse {
  count: number;
  total_cost_eur: number;
  total_latency_ms: number;
  runs: NodeAuditRecord[];
}
