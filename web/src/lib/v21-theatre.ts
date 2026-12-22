/**
 * Pure v2.1 Theatre domain models & deterministic Replay fallbacks:
 * - Crisis Mode 1-click seed, permalink encoding/decoding, Demo Reset defaults
 * - POST /sim/events timeline projection over the strict 72 h cascade horizon
 * - Event-crossing detection, map fly-to focus & live Recommendation Card synthesis
 * - 2x2 Ghost-vs-Fork counterfactual comparison matrix
 * - 5-role / 4-subgraph narrated timeline + Node Replay Audit fallback
 * - Read-only Ops Copilot deterministic fallback
 */

import type {
  BranchSnapshot,
  CascadeCompareMode,
  ContradictionRecord,
  CopilotAnswerResponse,
  CopilotVerifiedCitation,
  FeedTickerItem,
  GraphNodeId,
  NodeAuditRecord,
  NodeAuditResponse,
  RecommendationCard,
  ScenarioDescriptor,
  ScenarioId,
  ScrubberSpeed,
  StochasticEvent,
  StochasticEventType,
  UnlockMoveType,
  WatchdogRecommendationRecord,
} from "@/types/control-tower";
import {
  CASCADE_BUCKET_COUNT,
  CASCADE_HORIZON_HOURS,
  CASCADE_STEP_HOURS,
  clampBucketIndex,
  computeCascadeTelemetry,
} from "@/lib/cascade-model";
import { IBERIAN_NODES } from "@/lib/map-theme";
import type { BranchGraphState, GraphStoreState } from "@/lib/graph-state";
import type { NetworkTelemetryResponse } from "@/types/control-tower";

export const DEFAULT_CRISIS_SEED = 202701;

export interface CrisisPermalinkState {
  crisis: boolean;
  seed: number;
  scenarioId: ScenarioId;
  bucketIndex: number;
  speed: ScrubberSpeed;
  compareOpen: boolean;
  autoPause: boolean;
}

export function parseCrisisSpeed(raw: string | null): ScrubberSpeed {
  if (raw === "0.5") {
    return 0.5;
  }
  if (raw === "2") {
    return 2;
  }
  return 1;
}

export function parseScenarioIdParam(raw: string | null): ScenarioId {
  if (raw === "S1" || raw === "S2" || raw === "S3" || raw === "S4" || raw === "S5") {
    return raw;
  }
  return "S1";
}

export function parseCrisisSeed(raw: string | null, fallback = DEFAULT_CRISIS_SEED): number {
  if (!raw) {
    return fallback;
  }
  const parsed = Number.parseInt(raw.trim(), 10);
  if (!Number.isFinite(parsed) || parsed < 0 || parsed > 9_999_999_999) {
    return fallback;
  }
  return parsed;
}

export function parseCrisisPermalink(params: URLSearchParams): CrisisPermalinkState {
  const rawHours = params.get("t");
  const parsedHours = rawHours !== null ? Number.parseFloat(rawHours) : 0;
  const bucketIndex = Number.isFinite(parsedHours)
    ? clampBucketIndex(Math.floor(Math.max(0, parsedHours) / CASCADE_STEP_HOURS))
    : 0;
  return {
    crisis: params.get("crisis") === "1",
    seed: parseCrisisSeed(params.get("seed"), DEFAULT_CRISIS_SEED),
    scenarioId: parseScenarioIdParam(params.get("scenario")),
    bucketIndex,
    speed: parseCrisisSpeed(params.get("speed")),
    compareOpen: params.get("compare") === "1",
    autoPause: params.get("autopause") !== "0",
  };
}

export function buildCrisisPermalinkQuery(state: {
  seed: number;
  scenarioId: ScenarioId;
  bucketIndex: number;
  speed: ScrubberSpeed;
  crisis: boolean;
  compareOpen?: boolean;
  autoPause?: boolean;
  tab?: string;
}): string {
  const query = new URLSearchParams();
  query.set("view", "theatre");
  if (state.tab) {
    query.set("tab", state.tab);
  }
  if (state.crisis) {
    query.set("crisis", "1");
  }
  query.set("seed", String(state.seed));
  query.set("scenario", state.scenarioId);
  query.set("t", String(clampBucketIndex(state.bucketIndex) * CASCADE_STEP_HOURS));
  query.set("speed", String(state.speed));
  if (state.compareOpen) {
    query.set("compare", "1");
  }
  if (state.autoPause === false) {
    query.set("autopause", "0");
  }
  return `?${query.toString()}`;
}

export function rollNextCrisisSeed(currentSeed: number): number {
  const next = ((Math.imul(currentSeed ^ 0x5bd1e995, 1664525) + 1013904223) >>> 0) % 899_999;
  return 100_000 + next;
}

/* --- Stochastic Events Timeline Projection (72 h strict horizon) --- */

export interface TimelineSimEvent {
  event: StochasticEvent;
  /** Offset in hours within [0, 72] relative to batch start. */
  offsetHours: number;
  /** Discrete 6h scrubber bucket index (0..11) where this event fires. */
  bucketIndex: number;
  /** Fractional position [0..100] along the T+0..T+72h scrubber track. */
  trackPct: number;
  /** Primary Iberian node to spotlight/fly to when crossed. */
  primaryNodeId: string;
  /** Short readable event label for markers & live alerts. */
  shortLabel: string;
}

const EVENT_SHORT_LABELS: Record<StochasticEventType, string> = {
  PORT_STRIKE: "Port Strike",
  CORRIDOR_CLOSURE_DGT: "DGT Closure",
  MARINE_STORM: "Marine Storm",
  REFINERY_OUTAGE: "Refinery Outage",
  CARRIER_CAPACITY_DROP: "Carrier Drop",
  DEMAND_SPIKE: "Demand Spike",
  FUEL_PRICE_SHOCK: "Fuel Shock",
  CONTRACT_ADDENDUM: "Contract Addendum",
  WAREHOUSE_FAULT: "Hub Fault",
  CUSTOMS_INSPECTION: "Customs Hold",
};

const KNOWN_NODE_IDS = new Set(IBERIAN_NODES.map((n) => n.id));

function resolvePrimaryNodeId(event: StochasticEvent): string {
  for (const nid of event.affected_node_ids) {
    if (KNOWN_NODE_IDS.has(nid)) {
      return nid;
    }
  }
  // Try matching edge_id pattern EDGE-<SRC>-<DST>-<MODE>
  for (const edgeId of event.affected_edge_ids) {
    for (const node of IBERIAN_NODES) {
      if (edgeId.includes(node.id)) {
        return node.id;
      }
    }
  }
  return "HUB-VAL";
}

/**
 * Project a batch of backend `POST /sim/events` payloads onto the strict
 * 72 h scrubber horizon (`T+0..T+72h`, 12 buckets of 6 h each).
 */
export function projectSimEventsToTimeline(
  events: readonly StochasticEvent[],
  horizonHours = CASCADE_HORIZON_HOURS,
): TimelineSimEvent[] {
  if (events.length === 0) {
    return [];
  }
  const safeHorizon = Math.max(1, Math.min(CASCADE_HORIZON_HOURS, horizonHours));
  const parsedTimes = events.map((ev) => Date.parse(ev.occurred_at));
  const validTimes = parsedTimes.filter((t) => Number.isFinite(t));
  const minTs = validTimes.length > 0 ? Math.min(...validTimes) : 0;
  // Anchor relative to base 00:00 UTC of the first event's day if occurred_at is offset from T+0
  const anchorDate = validTimes.length > 0 ? new Date(minTs) : null;
  const dayStartMs = anchorDate
    ? Date.UTC(
        anchorDate.getUTCFullYear(),
        anchorDate.getUTCMonth(),
        anchorDate.getUTCDate(),
        0,
        0,
        0,
      )
    : minTs;

  // Use dayStartMs if all events fall cleanly inside [0, 72h] from dayStartMs; otherwise relative to minTs
  const maxFromDayStart =
    validTimes.length > 0
      ? Math.max(...validTimes.map((t) => (t - dayStartMs) / 3_600_000))
      : 0;
  const baseMs =
    maxFromDayStart >= 0 && maxFromDayStart <= safeHorizon + 0.5 ? dayStartMs : minTs;

  const projected = events.map((event, idx) => {
    const ts = parsedTimes[idx]!;
    const rawHours = Number.isFinite(ts)
      ? Math.max(0, (ts - baseMs) / 3_600_000)
      : (idx / Math.max(1, events.length)) * (safeHorizon - 6);
    const offsetHours = Math.round(Math.min(safeHorizon - 0.5, rawHours) * 10) / 10;
    const bucketIndex = clampBucketIndex(Math.floor(offsetHours / CASCADE_STEP_HOURS));
    const trackPct = Math.max(
      2,
      Math.min(98, (offsetHours / safeHorizon) * 100),
    );
    return {
      event,
      offsetHours,
      bucketIndex,
      trackPct,
      primaryNodeId: resolvePrimaryNodeId(event),
      shortLabel: EVENT_SHORT_LABELS[event.event_type] ?? event.event_type,
    };
  });

  return projected.sort((a, b) => a.offsetHours - b.offsetHours || a.event.sequence - b.event.sequence);
}

/**
 * Find the first unacknowledged timeline event whose bucket is crossed when moving
 * from `previousBucket` to `nextBucket` (or directly at `nextBucket`).
 */
export function findCrossedSimEvent(params: {
  timeline: readonly TimelineSimEvent[];
  previousBucket: number;
  nextBucket: number;
  triggeredEventIds: ReadonlySet<string>;
}): TimelineSimEvent | null {
  const { timeline, previousBucket, nextBucket, triggeredEventIds } = params;
  if (timeline.length === 0) {
    return null;
  }
  const low = Math.min(previousBucket, nextBucket);
  const high = nextBucket;
  for (const item of timeline) {
    if (triggeredEventIds.has(item.event.event_id)) {
      continue;
    }
    if (
      (nextBucket > previousBucket && item.bucketIndex > low && item.bucketIndex <= high) ||
      item.bucketIndex === nextBucket
    ) {
      return item;
    }
  }
  return null;
}

/**
 * Build a deterministic seeded ~10-event fallback stream over T+0..T+72h when
 * `/sim/events` is offline (e.g., static preview or mocked CI without backend).
 */
export function buildDeterministicFallbackSimEvents(
  seed: number,
  scenario = "iberia-baseline",
): StochasticEvent[] {
  const taxonomy: readonly StochasticEventType[] = [
    "MARINE_STORM",
    "CORRIDOR_CLOSURE_DGT",
    "PORT_STRIKE",
    "REFINERY_OUTAGE",
    "CARRIER_CAPACITY_DROP",
    "DEMAND_SPIKE",
    "FUEL_PRICE_SHOCK",
    "CONTRACT_ADDENDUM",
    "WAREHOUSE_FAULT",
    "CUSTOMS_INSPECTION",
  ];
  const targetNodes = [
    "TERM-CAR",
    "HUB-VAL",
    "TERM-TAR",
    "TERM-SIN",
    "HUB-LIS",
    "HUB-MAD",
    "TERM-ALG",
    "TERM-BIL",
    "HUB-ZAR",
    "HUB-BAR",
  ];

  let state = (seed ^ 0x9e3779b9) >>> 0;
  const nextRand = (): number => {
    state = (Math.imul(state, 1664525) + 1013904223) >>> 0;
    return state / 0x100000000;
  };

  const baseMs = Date.UTC(2027, 0, 1, 0, 0, 0);
  const streamId = `sim-local-${seed.toString(16)}`;
  const events: StochasticEvent[] = [];

  for (let i = 0; i < taxonomy.length; i += 1) {
    const r = nextRand();
    const evType = taxonomy[(i + Math.floor(r * 3)) % taxonomy.length]!;
    const node = targetNodes[(i + Math.floor(nextRand() * targetNodes.length)) % targetNodes.length]!;
    const hourOffset = Math.min(68, Math.round((4 + i * 6.4 + nextRand() * 2.5) * 10) / 10);
    const sevRoll = nextRand();
    const severity: StochasticEvent["severity"] =
      sevRoll > 0.72 ? "critical" : sevRoll > 0.4 ? "high" : "medium";
    const severityScore =
      severity === "critical"
        ? 91.5
        : severity === "high"
          ? 76.0
          : 54.0;
    const duration = 6 + Math.round(nextRand() * 18);
    const isMarine = evType === "MARINE_STORM" || evType === "PORT_STRIKE";
    const clauseId = isMarine ? "11.3" : evType === "CONTRACT_ADDENDUM" ? "7.2" : "4.1";
    const shaSeed = `${seed.toString(16)}${i.toString(16)}`.padEnd(64, "a").slice(0, 64);

    events.push({
      event_id: `SIM-${seed}-${String(i + 1).padStart(2, "0")}`,
      stream_id: streamId,
      sequence: i + 1,
      event_type: evType,
      scenario,
      seed,
      occurred_at: new Date(baseMs + hourOffset * 3_600_000).toISOString(),
      duration_hours: duration,
      severity,
      severity_score: severityScore,
      curve_shape: "ramp_plateau",
      severity_curve: [
        { offset_hours: 0, severity_pct: Math.round(severityScore * 0.55) },
        { offset_hours: duration, severity_pct: severityScore },
      ],
      affected_node_ids: [node],
      affected_edge_ids: [`EDGE-${node}-HUB-MAD-${isMarine ? "SEA" : "TRUCK"}`],
      affected_modes: isMarine ? ["SEA", "TRUCK"] : ["TRUCK", "RAIL"],
      affected_sku_ids: ["PP-HOMO-25"],
      legal_trigger: {
        kind: isMarine ? "force_majeure" : "waiver_arbitrage",
        clause_id: clauseId,
        title: isMarine
          ? `Force Majeure · Cl. ${clauseId} (${node})`
          : `Rail/Corridor Waiver · Cl. ${clauseId} (${node})`,
        requires_written_notice: isMarine,
        notice_window_hours: isMarine ? 12 : null,
        evidence_feed: isMarine ? "open_meteo_marine" : "dgt_datex2",
      },
      telemetry_measurements: isMarine
        ? { wave_height_m: 4.3, wind_gusts_kmh: 94.0 }
        : { capacity_loss_pct: 62.0, queue_vessels: 4 },
      telemetry_proof_sha256: shaSeed,
      cascades: [
        {
          cascade_id: `CASC-${seed}-${i + 1}`,
          source_event_type: evType,
          target_event_type: "CARRIER_CAPACITY_DROP",
          delay_hours: 6,
          severity_pct: Math.round(severityScore * 0.7),
          impact_pct: 35,
          affected_node_ids: [node],
          affected_edge_ids: [],
          affected_modes: ["TRUCK"],
          affected_sku_ids: ["PP-HOMO-25"],
          rationale: `Secondary queue spillover triggered by ${evType} at ${node}`,
        },
      ],
    });
  }
  return events;
}

/**
 * Convert a crossed `StochasticEvent` into an actionable Recommendation Card
 * that auto-opens in the Watchdog Recommendation Tray for Approve & Fork / Reject.
 */
export function buildRecommendationFromSimEvent(params: {
  item: TimelineSimEvent;
  scenario: ScenarioDescriptor;
  threadId: string | null;
}): WatchdogRecommendationRecord {
  const { item, scenario, threadId } = params;
  const { event, primaryNodeId, shortLabel, offsetHours } = item;
  const recId = `REC-SIM-${event.event_id}`;
  const moveType: UnlockMoveType =
    event.legal_trigger.kind === "force_majeure"
      ? "INVOKE_FORCE_MAJEURE"
      : event.event_type === "REFINERY_OUTAGE"
        ? "SPOT_CHARTER"
        : "APPLY_WAIVER";
  const netRoi = Math.round(18_000 + event.severity_score * 520);
  const fee = moveType === "INVOKE_FORCE_MAJEURE" ? 0 : 4_200;
  const baselineCost = 184_200;
  const metricEntry = Object.entries(event.telemetry_measurements)[0] ?? [
    "severity_score",
    event.severity_score,
  ];
  const card: RecommendationCard = {
    recommendation_id: recId,
    dedupe_key: `sim:${event.event_id}`,
    incident_id: scenario.incidentId,
    scenario_code: scenario.id,
    thread_id: threadId ?? `thread-${scenario.incidentId}`,
    source_branch_id: "v1",
    trigger: {
      dedupe_key: `sim:${event.event_id}`,
      source: event.legal_trigger.evidence_feed,
      entity_id: primaryNodeId,
      metric: metricEntry[0],
      value: Math.round(metricEntry[1] * 10) / 10,
      unit: metricEntry[0].includes("wave")
        ? "m"
        : metricEntry[0].includes("pct")
          ? "%"
          : "idx",
      threshold: metricEntry[0].includes("wave") ? 3.5 : 40,
      comparison: "ge",
      severity: event.severity,
      breach_kind: "threshold+ewma_shock",
      ewma_value: Math.round(metricEntry[1] * 0.72 * 10) / 10,
      previous_ewma: Math.round(metricEntry[1] * 0.6 * 10) / 10,
      sample_count: event.sequence,
      observed_at: event.occurred_at,
      telemetry_sha256: event.telemetry_proof_sha256,
      description: `T+${offsetHours.toFixed(0)}h ${shortLabel} on ${primaryNodeId} (${event.duration_hours}h window)`,
      details: {
        event_id: event.event_id,
        seed: String(event.seed),
      },
    },
    action: {
      move_type: moveType,
      unlock_id: `UNLOCK-SIM-${event.sequence}-${event.legal_trigger.clause_id}`,
      clause_id: event.legal_trigger.clause_id,
      fork_reason: `Crisis T+${offsetHours.toFixed(0)}h · ${shortLabel} on ${primaryNodeId}`,
    },
    title: `T+${offsetHours.toFixed(0)}h ${shortLabel} · ${event.legal_trigger.title}`,
    summary: `Live crisis event #${event.sequence} (${event.event_type}) on ${primaryNodeId}. Approve & Fork mitigates €${netRoi.toLocaleString("en-IE")} net with 0 SQL/RAG recalls.`,
    expected_impact: {
      baseline_cost_eur: baselineCost,
      expected_cost_eur: Math.max(0, baselineCost - netRoi),
      expected_cost_delta_eur: -netRoi,
      expected_savings_eur: netRoi + fee,
      fee_eur: fee,
      expected_delay_hours: 0,
      expected_scope3_tco2e: 35.4,
      unmet_avoided_tonnes: 130,
      solver_status: "OPTIMAL",
      counterfactual_plan_id: `PLAN-SIM-${event.sequence}`,
      counterfactual_status: "OPTIMAL",
    },
    net_roi_eur: netRoi,
    roi_ratio: fee > 0 ? Math.round((netRoi / fee) * 10) / 10 : null,
    shadow_price: {
      constraint_id: `CAP-${primaryNodeId}-T${Math.round(offsetHours)}`,
      category: event.event_type.toLowerCase(),
      shadow_price_eur_per_unit: Math.round(280 + event.severity_score * 2.2),
      unit: "tonne",
      edge_id: event.affected_edge_ids[0] ?? null,
      node_id: primaryNodeId,
      sku_id: event.affected_sku_ids[0] ?? "PP-HOMO-25",
      mode: event.affected_modes[0] ?? "TRUCK",
      bucket_index: item.bucketIndex,
      bucket_label: `T+${item.bucketIndex * CASCADE_STEP_HOURS}h`,
      source_constraint_id: null,
      current_rhs: 220,
      slack: 0,
      description: `Shadow price triggered by ${event.event_type} at ${primaryNodeId}`,
      matched_unlock_source_ids: [],
    },
    citation: {
      pdf_id: "CONTRACT-IBERPLAST-SLA",
      doc_type: "customer_sla",
      entity_id: primaryNodeId,
      clause_id: event.legal_trigger.clause_id,
      page_number: 2,
      bbox_json: [0.08, 0.24, 0.92, 0.36],
      verbatim_quote: `Clause ${event.legal_trigger.clause_id}: ${event.legal_trigger.title} verified by ${event.legal_trigger.evidence_feed}.`,
    },
    evidence_hashes: {
      alert_sha256: event.telemetry_proof_sha256,
      trigger_evidence_sha256: event.telemetry_proof_sha256,
      solver_evidence_sha256: event.telemetry_proof_sha256,
      citation_sha256: event.telemetry_proof_sha256,
      telemetry_proof_sha256: event.telemetry_proof_sha256,
      dry_run_diff_sha256: null,
      legal_notice_sha256: null,
      evidence_sha256: event.telemetry_proof_sha256,
    },
    created_at: event.occurred_at,
    card_sha256: event.telemetry_proof_sha256,
  };
  return {
    recommendation_id: recId,
    queue_id: 900 + event.sequence,
    dedupe_key: card.dedupe_key,
    incident_id: scenario.incidentId,
    thread_id: card.thread_id,
    status: "pending",
    card,
    card_sha256: card.card_sha256,
    actor: null,
    reason: null,
    branch_id: null,
    created_at: event.occurred_at,
    updated_at: event.occurred_at,
    decided_at: null,
  };
}

/* --- 2x2 Ghost-vs-Fork Comparison Matrix --- */

export interface Compare2x2Quadrant {
  mode: CascadeCompareMode;
  title: string;
  subtitle: string;
  computed: boolean;
  isActive: boolean;
  status: string;
  currentBleedEur: number;
  horizonTotalEur: number;
  deltaVsNoActionEur: number;
  deltaVsV1Eur: number | null;
  delayHours: number;
  scope3Tco2e: number;
  cliffsTriggered: number;
  watchHubId: string;
  watchHubTonnes: number;
  watchHubBanned: boolean;
  watchHubDepleted: boolean;
  bannedNodeIds: string[];
  latencyMs: number | null;
  zeroRecompute: boolean;
  bleedCurve: number[];
  noActionCurve: number[];
}

export function buildCompare2x2Quadrants(params: {
  activeMode: CascadeCompareMode;
  bucketIndex: number;
  scenarioId: ScenarioId;
  disruptedNodeId: string;
  telemetry: NetworkTelemetryResponse | null;
  branches: Readonly<Record<string, BranchSnapshot>>;
  selectedPlanByBranch: Readonly<Record<string, string | null>>;
}): Compare2x2Quadrant[] {
  const specs: readonly {
    mode: CascadeCompareMode;
    title: string;
    subtitle: string;
  }[] = [
    {
      mode: "no_action",
      title: "Sin Acción · Counterfactual",
      subtitle: "Unmitigated 72 h depletion cascade",
    },
    {
      mode: "v1",
      title: "v1 · Baseline MILP",
      subtitle: "Ghost baseline reference corridors",
    },
    {
      mode: "fork-1",
      title: "fork-1 · Constraint Fork",
      subtitle: "Ghost v1 vs operator hub bypass",
    },
    {
      mode: "fork-2",
      title: "fork-2 · Unlock Arbitrage",
      subtitle: "Contract waiver / Force Majeure ROI",
    },
  ];

  return specs.map((spec) => {
    const computed = spec.mode === "no_action" || Boolean(params.branches[spec.mode]);
    const summary = computeCascadeTelemetry({
      mode: spec.mode,
      bucketIndex: params.bucketIndex,
      scenarioId: params.scenarioId,
      disruptedNodeId: params.disruptedNodeId,
      telemetry: params.telemetry,
      branches: params.branches,
      selectedPlanByBranch: params.selectedPlanByBranch,
    });
    return {
      mode: spec.mode,
      title: spec.title,
      subtitle: spec.subtitle,
      computed,
      isActive: params.activeMode === spec.mode,
      status: computed ? summary.status : "UNCOMPUTED",
      currentBleedEur: summary.currentBleedEur,
      horizonTotalEur: summary.horizonTotalEur,
      deltaVsNoActionEur: summary.deltaVsNoActionEur,
      deltaVsV1Eur: summary.deltaVsV1Eur,
      delayHours: summary.totalDelayHours,
      scope3Tco2e: summary.totalScope3Tco2e,
      cliffsTriggered: summary.cliffsTriggeredCount,
      watchHubId: summary.watchHubId,
      watchHubTonnes: summary.watchHubCurrent.tonnes,
      watchHubBanned: summary.watchHubCurrent.isBanned,
      watchHubDepleted: summary.watchHubCurrent.isDepleted,
      bannedNodeIds: summary.bannedNodeIds,
      latencyMs: summary.latencyMs,
      zeroRecompute: spec.mode === "fork-1" || spec.mode === "fork-2",
      bleedCurve: summary.activeBleedCurve,
      noActionCurve: summary.noActionBleedCurve,
    };
  });
}

/* --- 5-Role / 4-Subgraph Narrator & Node Replay Audit Fallback --- */

export interface RoleSubgraphMeta {
  nodeId: GraphNodeId;
  role: string;
  subgraph: string;
  narrationCompleted: string;
  narrationCached: string;
  narrationPending: string;
}

export const GRAPH_ROLE_SUBGRAPH_MAP: Record<GraphNodeId, RoleSubgraphMeta> = {
  intake: {
    nodeId: "intake",
    role: "Watchdog Coordinator",
    subgraph: "SG-1 · Evidence",
    narrationCompleted: "Anchored telemetry SHA-256 & incident scope across 18 ES+PT hubs.",
    narrationCached: "Reused frozen intake envelope from checkpoint (0 ms).",
    narrationPending: "Awaiting disruption intake & feed fingerprint.",
  },
  impact_sql_agent: {
    nodeId: "impact_sql_agent",
    role: "SQL Impact Analyst",
    subgraph: "SG-1 · Evidence",
    narrationCompleted: "Queried DuckDB Gold order exposure & VIP stoppage cliffs.",
    narrationCached: "0 ms CACHED CHECKPOINT · 0 SQL re-executions on fork.",
    narrationPending: "Ready to compute Gold order exposure.",
  },
  contracts_rag_agent: {
    nodeId: "contracts_rag_agent",
    role: "Legal RAG Counsel",
    subgraph: "SG-1 · Evidence",
    narrationCompleted: "Extracted bbox-grounded MSA/Addendum contradictions & escape clauses.",
    narrationCached: "0 ms CACHED CHECKPOINT · 0 RAG re-executions on fork.",
    narrationPending: "Ready to retrieve PDF bbox clauses.",
  },
  evidence_join: {
    nodeId: "evidence_join",
    role: "Watchdog Coordinator",
    subgraph: "SG-1 · Evidence",
    narrationCompleted: "Persisted immutable PostgresSaver fork anchor for <300 ms Time-Travel.",
    narrationCached: "Active fork anchor point · downstream branches fan out here.",
    narrationPending: "Will synchronize parallel SQL + RAG evidence.",
  },
  constraint_parser: {
    nodeId: "constraint_parser",
    role: "Operations Optimizer",
    subgraph: "SG-2 · Optimization",
    narrationCompleted: "Compiled operator NL restrictions into strict MILP domain constraints.",
    narrationCached: "Parsed constraint set reused.",
    narrationPending: "Ready to parse operator NL/What-If constraints.",
  },
  optimizer: {
    nodeId: "optimizer",
    role: "Operations Optimizer",
    subgraph: "SG-2 · Optimization",
    narrationCompleted: "Solved 72 h Time-Expanded MILP (Cost × Delay × Scope 3) + dual shadow prices.",
    narrationCached: "Cached Pareto frontier reused.",
    narrationPending: "Ready to run OR-Tools multi-period solver.",
  },
  waiver_arbitrage: {
    nodeId: "waiver_arbitrage",
    role: "Legal RAG Counsel",
    subgraph: "SG-2 · Optimization",
    narrationCompleted: "Mapped binding shadow prices to contractual waivers & Force Majeure ROI.",
    narrationCached: "Verified Unlock Moves reused.",
    narrationPending: "Ready to arbitrage binding bottlenecks against contracts.",
  },
  verifier_guardrail: {
    nodeId: "verifier_guardrail",
    role: "Compliance Verifier",
    subgraph: "SG-3 · Verification",
    narrationCompleted: "Verified physics, ADR Class 3 segregation, bbox provenance & System 1 gate.",
    narrationCached: "Guardrail checks passed.",
    narrationPending: "Will independently verify solver & citation integrity.",
  },
  dry_run_diff: {
    nodeId: "dry_run_diff",
    role: "Compliance Verifier",
    subgraph: "SG-3 · Verification",
    narrationCompleted: "Synthesized Git-style ERP SQL diff & auto-drafted Legal Notice Packet.",
    narrationCached: "Dual dry-run packet ready.",
    narrationPending: "Will draft SQL diff + Legal Notice Packet.",
  },
  hitl_approval: {
    nodeId: "hitl_approval",
    role: "Execution Steward",
    subgraph: "SG-4 · Execution",
    narrationCompleted: "Operator HITL decision captured at interrupt() checkpoint.",
    narrationCached: "Paused awaiting human approval.",
    narrationPending: "Pauses via interrupt() before any ERP write.",
  },
  erp_executor: {
    nodeId: "erp_executor",
    role: "Execution Steward",
    subgraph: "SG-4 · Execution",
    narrationCompleted: "Committed idempotent ACID ERP mutation with ledger SHA-256 receipt.",
    narrationCached: "Idempotency key already committed.",
    narrationPending: "Guards erp.* behind idempotency_key ledger.",
  },
};

export interface NarratedStepEntry {
  nodeId: GraphNodeId;
  role: string;
  subgraph: string;
  status: string;
  durationMs: number | null;
  cached: boolean;
  narration: string;
}

export function buildRoleSubgraphNarration(branch: BranchGraphState): NarratedStepEntry[] {
  const ordered: GraphNodeId[] = [
    "intake",
    "impact_sql_agent",
    "contracts_rag_agent",
    "evidence_join",
    "constraint_parser",
    "optimizer",
    "waiver_arbitrage",
    "verifier_guardrail",
    "dry_run_diff",
    "hitl_approval",
    "erp_executor",
  ];
  return ordered.map((nodeId) => {
    const meta = GRAPH_ROLE_SUBGRAPH_MAP[nodeId];
    const exec = branch.nodes[nodeId];
    const narration = exec.cached
      ? meta.narrationCached
      : exec.status === "completed" || exec.status === "interrupted"
        ? exec.summary || meta.narrationCompleted
        : meta.narrationPending;
    return {
      nodeId,
      role: meta.role,
      subgraph: meta.subgraph,
      status: exec.status,
      durationMs: exec.durationMs,
      cached: exec.cached,
      narration,
    };
  });
}

function deterministicHexHash(seedText: string): string {
  let h1 = 0xdeadbeef;
  let h2 = 0x41c6ce57;
  for (let i = 0; i < seedText.length; i += 1) {
    const ch = seedText.charCodeAt(i);
    h1 = Math.imul(h1 ^ ch, 2654435761);
    h2 = Math.imul(h2 ^ ch, 1597334677);
  }
  const part = `${(h1 >>> 0).toString(16).padStart(8, "0")}${(h2 >>> 0)
    .toString(16)
    .padStart(8, "0")}`;
  return part.repeat(4).slice(0, 64);
}

/**
 * Synthesize deterministic NodeAuditResponse from live `GraphStoreState` when
 * the V21-03 `/incidents/{id}/audit/{thread}` endpoint is not yet mounted.
 */
export function buildFallbackNodeAuditResponse(
  store: GraphStoreState,
  branchId?: string | null,
): NodeAuditResponse {
  const targetBranchId = branchId || store.activeBranchId;
  const branch = store.branches[targetBranchId] ?? store.branches[store.activeBranchId];
  if (!branch) {
    return { count: 0, total_cost_eur: 0, total_latency_ms: 0, runs: [] };
  }
  const runs: NodeAuditRecord[] = [];
  let totalLatency = 0;
  for (const [nodeId, exec] of Object.entries(branch.nodes)) {
    if (exec.status === "pending") {
      continue;
    }
    const meta = GRAPH_ROLE_SUBGRAPH_MAP[nodeId as GraphNodeId];
    const latency = exec.cached ? 0 : exec.durationMs ?? 0;
    totalLatency += latency;
    runs.push({
      run_id: `audit-${branch.branchId}-${nodeId}`,
      incident_id: store.incidentId ?? "INC-F1-01",
      thread_id: store.threadId ?? "thread-local",
      branch_id: branch.branchId,
      node_name: nodeId,
      status: exec.cached ? "cached" : exec.status,
      input: {
        branch_id: branch.branchId,
        parent_branch_id: branch.parentBranchId,
        fork_reason: branch.forkReason,
        cached_checkpoint: exec.cached,
      },
      output: {
        output_keys: exec.outputKeys,
        summary: exec.summary ?? meta?.narrationCompleted ?? "ok",
        pareto_plans: nodeId === "optimizer" ? branch.paretoPoints.length : undefined,
        contradictions:
          nodeId === "contracts_rag_agent" ? branch.contradictions.length : undefined,
        unlock_moves:
          nodeId === "waiver_arbitrage" ? branch.unlockMoves.length : undefined,
      },
      prompt_hash: deterministicHexHash(
        `${store.incidentId}:${branch.branchId}:${nodeId}:${exec.status}`,
      ),
      cost_eur: 0,
      latency_ms: latency,
      llm_calls: exec.cached ? 0 : exec.totalTokens ? 1 : 0,
      cache_hits: exec.cached ? 1 : 0,
      fallback_used: false,
      role: meta?.role ?? "Agent",
      subgraph: meta?.subgraph ?? "SG-Core",
      source: "replay",
      created_at: exec.completedAt ?? exec.startedAt ?? new Date().toISOString(),
    });
  }
  return {
    count: runs.length,
    total_cost_eur: 0,
    total_latency_ms: Math.round(totalLatency * 100) / 100,
    runs,
  };
}

/**
 * Strictly read-only local Ops Copilot responder for Replay / pre-merge fallback.
 * Never claims write SQL; grounds answers in active branch state, feeds, and citations.
 */
export function buildFallbackCopilotAnswer(params: {
  question: string;
  scenario: ScenarioDescriptor;
  activeBranchId: string;
  branches: Readonly<Record<string, BranchSnapshot>>;
  contradictions: readonly ContradictionRecord[];
  feeds: readonly FeedTickerItem[];
  simEventsCount: number;
  seed: number;
}): CopilotAnswerResponse {
  const q = params.question.toLowerCase();
  const branch = params.branches[params.activeBranchId] ?? params.branches["v1"] ?? null;
  const v1 = params.branches["v1"] ?? null;
  const citations: CopilotVerifiedCitation[] = params.contradictions
    .slice(0, 3)
    .map((c) => ({
      pdf_id: c.citation.pdf_id,
      doc_type: c.citation.doc_type ?? "customer_sla",
      entity_id: c.erp_row_pk || params.scenario.code,
      clause_id: c.citation.clause_id,
      page_number: c.citation.page_number,
      bbox_json: c.citation.bbox,
      verbatim_quote: c.citation.verbatim_quote,
      verified: true,
      source: "contract_pdf",
    }));

  if (/\b(delete|update|insert|drop|alter|truncate|write)\b/i.test(q)) {
    return {
      question: params.question,
      answer:
        "Blocked by read-only SQL guardrail: Ops Copilot is strictly read-only and never executes mutating SQL. All ERP mutations require the verified HITL Commit tab with an idempotency_key.",
      mode: "deterministic",
      read_only: true,
      tool_calls: [
        {
          tool: "sql_query",
          arguments: { read_only_guard: true },
          ok: false,
          summary: "Rejected mutating intent before execution",
          latency_ms: 1.2,
          read_only: true,
          result: { blocked: true },
          citations: [],
          error: "Only SELECT / read-only inspection queries are permitted.",
        },
      ],
      citations: [],
      rate_limit_remaining: 19,
    };
  }

  const parts: string[] = [
    `Read-only Ops Copilot (${params.scenario.id} · ${params.scenario.code} · branch ${params.activeBranchId}):`,
  ];
  const toolCalls: CopilotAnswerResponse["tool_calls"] = [];

  if (q.includes("feed") || q.includes("weather") || q.includes("storm") || q.includes("grid") || q.includes("dgt")) {
    const breached = params.feeds.filter((f) => f.thresholdBreached);
    parts.push(
      `Lakehouse feeds active: ${params.feeds.length}/5 monitored (${breached.length} threshold breach${breached.length === 1 ? "" : "es"}).`,
    );
    toolCalls.push({
      tool: "lakehouse_status",
      arguments: { feeds: params.feeds.length },
      ok: true,
      summary: `Checked ${params.feeds.length} Iberian feeds & quarantine guard`,
      latency_ms: 4.1,
      read_only: true,
      result: {
        feeds: params.feeds.map((f) => `${f.shortName}:${f.valueDisplay}${f.unitDisplay}`),
      },
      citations: [],
      error: null,
    });
  } else if (q.includes("contract") || q.includes("clause") || q.includes("bbox") || q.includes("waiver") || q.includes("force")) {
    parts.push(
      citations.length > 0
        ? `Found ${citations.length} bbox-grounded contract citation(s): ${citations
            .map((c) => `${c.pdf_id} p.${c.page_number} Cl.${c.clause_id}`)
            .join(", ")}.`
        : `Scenario ${params.scenario.id} primary legal mechanism: ${params.scenario.primaryMechanism}. Inject a run to attach verified PDF bboxes.`,
    );
    toolCalls.push({
      tool: "contract_rag",
      arguments: { incident_id: params.scenario.incidentId, top_k: 5 },
      ok: true,
      summary: `Retrieved ${citations.length} verified bbox citations`,
      latency_ms: 6.4,
      read_only: true,
      result: { citation_count: citations.length },
      citations,
      error: null,
    });
  } else {
    const bestPlan = branch?.paretoPoints[0] ?? null;
    const v1Cost = v1?.paretoPoints[0]?.total_cost_eur ?? null;
    parts.push(
      bestPlan
        ? `Active branch ${branch?.branchId} (${branch?.status}) projects €${Math.round(
            Math.max(0, bestPlan.total_cost_eur - (branch?.appliedWaiverSavingsEur ?? 0)),
          ).toLocaleString("en-IE")}, delay ${bestPlan.total_delay_hours.toFixed(1)} h, Scope 3 ${bestPlan.total_scope3_tco2e.toFixed(1)} tCO2e${
            v1Cost !== null && branch?.branchId !== "v1"
              ? ` (delta vs v1: ${Math.round(
                  Math.max(0, bestPlan.total_cost_eur - (branch?.appliedWaiverSavingsEur ?? 0)) - v1Cost,
                ).toLocaleString("en-IE")} EUR, 0 SQL/RAG recalls)`
              : ""
          }.`
        : `No solved branch yet for ${params.scenario.id}. Activate Crisis Mode (seed ${params.seed}, ${params.simEventsCount} events) or Inject v1 to inspect solver metrics.`,
    );
    toolCalls.push({
      tool: "audit_replay",
      arguments: {
        incident_id: params.scenario.incidentId,
        branch_id: params.activeBranchId,
      },
      ok: true,
      summary: `Read-only state inspection on ${params.activeBranchId}`,
      latency_ms: 3.2,
      read_only: true,
      result: {
        branch_status: branch?.status ?? "IDLE",
        crisis_seed: params.seed,
        sim_events: params.simEventsCount,
      },
      citations: citations.slice(0, 1),
      error: null,
    });
  }

  return {
    question: params.question,
    answer: parts.join(" "),
    mode: "deterministic",
    read_only: true,
    tool_calls: toolCalls,
    citations,
    rate_limit_remaining: 19,
  };
}

export { CASCADE_BUCKET_COUNT };
