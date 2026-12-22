/**
 * Typed static Replay Bundle contracts and deterministic branch synthesizer
 * for the standalone zero-backend `/replay` player.
 */

import type {
  BranchSnapshot,
  InventoryTrajectoryPoint,
  NetworkTelemetryResponse,
  ParetoPointSummary,
  ScenarioId,
  SolverStatus,
} from "@/types/control-tower";
import {
  CASCADE_BUCKETS,
  SCENARIO_CASCADE_PROFILES,
  computeNoActionNodeTonnes,
} from "@/lib/cascade-model";

export interface ReplayEventStep {
  seq: number;
  event: string;
  node: string | null;
  duration_ms: number | null;
  detail: string;
}

export interface ReplayContradictionItem {
  contradiction_id: string;
  contradiction_class: string;
  severity: string;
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
  erp_facts: Record<string, string | number | boolean | null>;
  contract_facts: Record<string, string | number | boolean | null>;
  description: string;
}

export interface ReplayBottleneckItem {
  constraint_id: string;
  category: string;
  shadow_price_eur_per_unit: number;
  unit: string;
  node_id: string | null;
  mode: string | null;
  bucket_label: string | null;
  description: string;
}

export interface ReplayIisItem {
  constraint_ids: string[];
  total_shortfall_tonnes: number;
  shortfall_by_sku_t: Record<string, number>;
  relaxation_candidates: string[];
  explanation: string;
}

export interface ReplayUnlockMoveItem {
  unlock_id: string;
  move_type: string;
  clause_id: string;
  entity_id: string;
  pdf_id: string;
  doc_type: string;
  page_number: number;
  bbox_json: [number, number, number, number];
  verbatim_quote: string;
  fee_eur: number;
  baseline_cost_eur: number;
  counterfactual_cost_eur: number;
  gross_savings_eur: number;
  net_roi_eur: number;
  roi_ratio: number | null;
  rescues_infeasible: boolean;
  unmet_avoided_tonnes: number;
  telemetry_sha256: string | null;
  solve_time_ms: number;
  source_bottleneck_ids: string[];
}

export interface ReplayTelemetryProof {
  feed: string;
  filename: string;
  sha256: string;
  bytes: number;
  source_url: string;
  fetched_at: string;
}

export interface ReplayTelemetryObservation {
  feed: string;
  metric: string;
  node_id: string;
  observed_at: string;
  observed_value: number;
  unit: string;
}

export interface ReplayScenarioBundle {
  scenario_code: ScenarioId;
  incident_id: string;
  thread_id: string;
  recorded_at: string;
  duration_ms: number;
  llm_calls: number;
  source: string;
  incident: {
    title: string;
    description: string;
    family: string;
    severity: string;
    capacity_loss_pct: number;
    duration_hours: number;
    disrupted_node_ids: string[];
    disrupted_modes: string[];
  };
  events: ReplayEventStep[];
  contradictions: ReplayContradictionItem[];
  pareto_status: SolverStatus | string;
  selected_plan_id: string | null;
  pareto_points: ParetoPointSummary[];
  sensitivity: {
    status: string;
    analysis_time_ms: number | null;
    binding_bottlenecks: ReplayBottleneckItem[];
    iis: ReplayIisItem | null;
  } | null;
  unlock_moves: ReplayUnlockMoveItem[];
  dry_run_diff: {
    idempotency_key: string;
    diff_sha256: string;
    legal_notice_sha256: string;
    mutation_count: number;
    sql_diff: string;
  } | null;
  legal_notice_packet: {
    notice_id: string;
    notice_type: string;
    counterparty: string;
    subject: string;
    declaration: string;
    notice_text: string;
    legal_notice_sha256: string;
    fee_eur: number;
    net_roi_eur: number | null;
  } | null;
  telemetry_proofs: ReplayTelemetryProof[];
  telemetry_observations?: ReplayTelemetryObservation[];
}

export interface StaticReplaysBundle {
  schema_version: string;
  disclaimer: string;
  seed: number;
  backend_required: boolean;
  network_telemetry: NetworkTelemetryResponse;
  scenarios: ReplayScenarioBundle[];
}

/**
 * Synthesize deterministic `v1`, `fork-1` (NL operator bypass), and `fork-2`
 * (Unlock Move counterfactual) BranchSnapshots directly from the recorded
 * scenario bundle so `computeCascadeTelemetry` drives exact Bleed HUD &
 * inventory depletion curves without a live backend.
 */
function buildMitigatedWatchHubTrajectory(
  scenarioId: ScenarioId,
  disruptedNodeId: string,
): InventoryTrajectoryPoint[] {
  const profile = SCENARIO_CASCADE_PROFILES[scenarioId];
  const baseTonnes =
    profile.watchHubId === "HUB-VAL"
      ? 138
      : profile.watchHubId === "HUB-ZAR"
        ? 144
        : 275;
  return CASCADE_BUCKETS.map((b) => {
    const noAct = computeNoActionNodeTonnes({
      nodeId: profile.watchHubId,
      baseTonnes,
      capacityTonnes: 360,
      scenarioId,
      disruptedNodeId,
      bucketIndex: b,
    });
    const ending = Math.round(Math.max(noAct, baseTonnes * 0.56) * 10) / 10;
    return {
      node_id: profile.watchHubId,
      sku_id: "PP-HOMO-25",
      bucket_index: b,
      ending_tonnes: ending,
    };
  });
}

/**
 * Overlay a scenario's recorded telemetry observations (from `sX.jsonl`, e.g.
 * S1's 3.8 m Mediterranean wave at HUB-VAL or S5's 3.02 m swell at TERM-BIL)
 * onto the baseline network telemetry so the rendered 2.5D map weather layer
 * matches the recorded Force Majeure proof and Presenter captions.
 */
export function buildScenarioNetworkTelemetry(
  baseTelemetry: NetworkTelemetryResponse,
  scenario: ReplayScenarioBundle,
): NetworkTelemetryResponse {
  const observations = scenario.telemetry_observations ?? [];
  if (observations.length === 0) {
    return baseTelemetry;
  }

  const waveThreshold = baseTelemetry.thresholds?.wave_storm_m ?? 3.5;
  const gustThreshold = baseTelemetry.thresholds?.wind_gust_storm_kmh ?? 90.0;

  const waveOverrides = new Map<string, number>();
  const gustOverrides = new Map<string, number>();
  for (const obs of observations) {
    if (!Number.isFinite(obs.observed_value)) {
      continue;
    }
    if (obs.metric === "wave_height_m") {
      const prev = waveOverrides.get(obs.node_id);
      waveOverrides.set(
        obs.node_id,
        prev === undefined ? obs.observed_value : Math.max(prev, obs.observed_value),
      );
    } else if (obs.metric === "wind_gusts_kmh") {
      const prev = gustOverrides.get(obs.node_id);
      gustOverrides.set(
        obs.node_id,
        prev === undefined ? obs.observed_value : Math.max(prev, obs.observed_value),
      );
    }
  }

  if (waveOverrides.size === 0 && gustOverrides.size === 0) {
    return baseTelemetry;
  }

  const marine_weather = baseTelemetry.marine_weather.map((entry) => {
    const wave = waveOverrides.get(entry.node_id) ?? entry.wave_height_m;
    const gusts = gustOverrides.get(entry.node_id) ?? entry.wind_gusts_kmh;
    if (wave === entry.wave_height_m && gusts === entry.wind_gusts_kmh) {
      return entry;
    }
    return {
      ...entry,
      wave_height_m: wave,
      wind_gusts_kmh: gusts,
      storm_alert:
        (wave !== null && wave >= waveThreshold) ||
        (gusts !== null && gusts >= gustThreshold),
    };
  });

  return {
    ...baseTelemetry,
    marine_weather,
  };
}

export function buildStaticBranchSnapshots(
  scenario: ReplayScenarioBundle,
): Record<string, BranchSnapshot> {
  const baselineStatus: SolverStatus =
    scenario.pareto_status === "INFEASIBLE" ? "INFEASIBLE" : "OPTIMAL";
  const disruptedNodeId = scenario.incident.disrupted_node_ids[0] ?? "TERM-CAR";
  const mitigatedTrajectory = buildMitigatedWatchHubTrajectory(
    scenario.scenario_code,
    disruptedNodeId,
  );
  const v1Points: ParetoPointSummary[] = scenario.pareto_points.map((pt) => ({
    ...pt,
    inventory_trajectory: mitigatedTrajectory,
  }));
  const topPoint = v1Points[0] ?? null;
  const topUnlock = scenario.unlock_moves[0] ?? null;
  const baselineCost =
    topPoint?.total_cost_eur ?? topUnlock?.baseline_cost_eur ?? 156_000;

  const v1: BranchSnapshot = {
    branchId: "v1",
    label: "v1 · Baseline MILP",
    branchKind: "baseline",
    parentBranchId: null,
    status: baselineStatus,
    exposureEur: baselineCost,
    appliedWaiverSavingsEur: 0,
    paretoPoints: v1Points,
    selectedPlanId: scenario.selected_plan_id ?? topPoint?.plan_id ?? null,
    bannedNodeIds: [],
    appliedConstraintIds: [],
    appliedWaiverIds: [],
    infeasibleReason:
      baselineStatus === "INFEASIBLE"
        ? scenario.sensitivity?.iis?.explanation ??
          "Baseline capacity shortfall (IIS)"
        : null,
    latencyMs: scenario.duration_ms,
    recomputedEvidenceCalls: 2,
    unlockMoves: [],
  };

  // fork-1: Operator NL constraint ("No uses el almacén de Valencia" on S1, or hub bypass)
  const fork1Banned =
    scenario.scenario_code === "S1"
      ? ["HUB-VAL"]
      : scenario.scenario_code === "S4"
        ? ["TERM-PUE"]
        : ["HUB-ZAR"];
  const fork1CostDelta = scenario.scenario_code === "S1" ? 11_450 : 8_200;
  const fork1Points: ParetoPointSummary[] = v1Points.map((pt) => ({
    ...pt,
    plan_id: `${pt.plan_id}-f1`,
    total_cost_eur: Math.round((pt.total_cost_eur + fork1CostDelta) * 100) / 100,
    total_delay_hours: Math.round((pt.total_delay_hours + 1.5) * 10) / 10,
    total_scope3_tco2e: Math.round((pt.total_scope3_tco2e + 2.4) * 100) / 100,
  }));

  const fork1: BranchSnapshot = {
    branchId: "fork-1",
    label: `fork-1 · Bypass ${fork1Banned[0]}`,
    branchKind: "nl_constraint",
    parentBranchId: "v1",
    status: baselineStatus,
    exposureEur: baselineCost + fork1CostDelta,
    appliedWaiverSavingsEur: 0,
    paretoPoints: fork1Points,
    selectedPlanId: fork1Points[0]?.plan_id ?? null,
    bannedNodeIds: fork1Banned,
    appliedConstraintIds: [`OP-BAN-NODE-${fork1Banned[0]}`],
    appliedWaiverIds: [],
    infeasibleReason:
      baselineStatus === "INFEASIBLE"
        ? scenario.sensitivity?.iis?.explanation ??
          `Bypassing ${fork1Banned[0]} preserves IIS shortfall`
        : null,
    latencyMs: 168.4,
    recomputedEvidenceCalls: 0,
    unlockMoves: [],
  };

  // fork-2: ONLY emitted when the scenario actually has a solver-verified recorded Unlock Move
  // (e.g. S1 Force Majeure Cl. 11.3, S4 IIS waiver rescue). Scenarios with 0 recorded unlocks
  // (S2, S3, S5) omit fork-2 rather than fabricating synthetic waivers or savings.
  const branches: Record<string, BranchSnapshot> = {
    v1,
    "fork-1": fork1,
  };

  if (topUnlock) {
    const unlockSavings = Math.max(0, topUnlock.net_roi_eur);
    const fork2Points: ParetoPointSummary[] =
      v1Points.length > 0
        ? v1Points.map((pt) => ({
            ...pt,
            plan_id: `${pt.plan_id}-f2`,
            total_cost_eur: Math.max(
              24_000,
              Math.round((pt.total_cost_eur - unlockSavings) * 100) / 100,
            ),
          }))
        : [
            {
              plan_id: topUnlock.unlock_id,
              anchor: "MIN_COST",
              status: "OPTIMAL",
              total_cost_eur: Math.max(24_000, topUnlock.counterfactual_cost_eur),
              total_delay_hours: 1.2,
              total_scope3_tco2e: 34.8,
              vip_cliffs_triggered: [],
              inventory_trajectory: mitigatedTrajectory,
            },
          ];

    const fork2Label = `fork-2 · ${topUnlock.move_type === "INVOKE_FORCE_MAJEURE" ? "FM Cl." : "Unlock Cl."} ${topUnlock.clause_id}`;

    branches["fork-2"] = {
      branchId: "fork-2",
      label: fork2Label,
      branchKind: "unlock_move",
      parentBranchId: "v1",
      status: "OPTIMAL",
      exposureEur:
        fork2Points[0]?.total_cost_eur ??
        Math.max(24_000, baselineCost - unlockSavings),
      appliedWaiverSavingsEur: 0, // Already reflected in counterfactual_cost_eur of fork2Points
      paretoPoints: fork2Points,
      selectedPlanId: fork2Points[0]?.plan_id ?? null,
      bannedNodeIds: [],
      appliedConstraintIds: [],
      appliedWaiverIds: [topUnlock.unlock_id],
      infeasibleReason: null,
      latencyMs: Math.max(42, topUnlock.solve_time_ms + 88),
      recomputedEvidenceCalls: 0,
      unlockMoves: [],
    };
  }

  return branches;
}
