/**
 * Pure v2.0 domain view models, deterministic Replay fallbacks, and helpers for:
 * - Proactive Watchdog Recommendation Cards + map hover impact preview (V20-03)
 * - Async Monte Carlo P50/P90/VaR risk envelope streaming state (V20-02)
 * - What-If multi-restriction DSL & active constraint editor (V20-05)
 * - Why-this-plan explainability fallback & formatting (V20-05)
 * - Cost Meter HUD & LLM Budget Guard + Kill Switch (V20-04)
 */

import type {
  AppRuntimeMode,
  BranchSnapshot,
  ConstraintMarginalCost,
  DiscardedAlternative,
  ParetoPointSummary,
  RecommendationCard,
  RiskDistribution,
  RiskEnvelope,
  RiskScenarioMetrics,
  ScenarioDescriptor,
  SensitivityReportSummary,
  UnlockMoveSummary,
  WatchdogRecommendationRecord,
  WhatIfConstraintInput,
  WhatIfConstraintKind,
  WhyThisPlanReport,
} from "@/types/control-tower";

export interface CostMeterState {
  mode: AppRuntimeMode;
  llmDisabled: boolean;
  runCostEur: number;
  maxCostPerRunEur: number;
  dailySpendEur: number;
  dailyBudgetEur: number;
  callsThisRun: number;
  maxCallsPerRun: number;
  cacheHits: number;
  deterministicFallbacks: number;
}

export const DEFAULT_COST_METER_STATE: CostMeterState = {
  mode: "replay",
  llmDisabled: false,
  runCostEur: 0,
  maxCostPerRunEur: 0.05,
  dailySpendEur: 0,
  dailyBudgetEur: 1.0,
  callsThisRun: 0,
  maxCallsPerRun: 6,
  cacheHits: 0,
  deterministicFallbacks: 0,
};

export interface RiskStreamProgress {
  status: "idle" | "streaming" | "ready" | "error";
  source: "sse" | "replay_local" | null;
  seed: number;
  receivedCount: number;
  expectedCount: number;
  computeMs: number | null;
  scenarios: RiskScenarioMetrics[];
  envelope: RiskEnvelope | null;
  error: string | null;
}

export function createInitialRiskProgress(seed = 202701): RiskStreamProgress {
  return {
    status: "idle",
    source: null,
    seed,
    receivedCount: 0,
    expectedCount: 24,
    computeMs: null,
    scenarios: [],
    envelope: null,
    error: null,
  };
}

export interface MapImpactPreview {
  recommendationId: string;
  title: string;
  entityId: string;
  incidentId: string;
  clauseId: string;
  netRoiEur: number;
  expectedCostDeltaEur: number;
  severity: "low" | "medium" | "high" | "critical";
  corridorHint: string | null;
}

export function extractRecommendationMapPreview(
  record: WatchdogRecommendationRecord | null,
): MapImpactPreview | null {
  if (!record) {
    return null;
  }
  const { card } = record;
  const entityId =
    card.shadow_price.node_id ??
    card.trigger.entity_id ??
    card.citation.entity_id;
  return {
    recommendationId: record.recommendation_id,
    title: card.title,
    entityId,
    incidentId: card.incident_id,
    clauseId: card.citation.clause_id,
    netRoiEur: card.net_roi_eur,
    expectedCostDeltaEur: card.expected_impact.expected_cost_delta_eur,
    severity: card.trigger.severity,
    corridorHint: card.shadow_price.edge_id ?? null,
  };
}

/** Format a EUR cost meter value with 2 decimal precision (e.g. "€0.00"). */
export function formatBudgetEur(value: number): string {
  const safe = Number.isFinite(value) ? Math.max(0, value) : 0;
  return `€${safe.toFixed(2)}`;
}

/** Compute effective displayed spend for the Cost Meter HUD (always €0.00 in Replay or when kill switch is on). */
export function resolveDisplayedRunCost(state: CostMeterState): number {
  if (state.mode === "replay" || state.llmDisabled) {
    return 0;
  }
  return Math.max(0, state.runCostEur);
}

export function resolveCostBudgetTone(
  state: CostMeterState,
): "safe" | "warn" | "breach" | "killed" {
  if (state.llmDisabled) {
    return "killed";
  }
  if (state.mode === "replay") {
    return "safe";
  }
  const runRatio =
    state.maxCostPerRunEur > 0 ? state.runCostEur / state.maxCostPerRunEur : 0;
  const dailyRatio =
    state.dailyBudgetEur > 0 ? state.dailySpendEur / state.dailyBudgetEur : 0;
  if (runRatio >= 1 || dailyRatio >= 1 || state.callsThisRun >= state.maxCallsPerRun) {
    return "breach";
  }
  if (runRatio >= 0.7 || dailyRatio >= 0.7) {
    return "warn";
  }
  return "safe";
}

/** Linearly interpolated percentile matching backend domain/risk.py `_percentile`. */
export function computePercentile(values: readonly number[], q: number): number {
  const ordered = values.filter((v) => Number.isFinite(v)).sort((a, b) => a - b);
  if (ordered.length === 0) {
    return 0;
  }
  if (ordered.length === 1) {
    return Math.round(ordered[0]! * 10000) / 10000;
  }
  const pos = (ordered.length - 1) * (q / 100);
  const lower = Math.floor(pos);
  const upper = Math.ceil(pos);
  if (lower === upper) {
    return Math.round(ordered[lower]! * 10000) / 10000;
  }
  const weight = pos - lower;
  const interp = ordered[lower]! * (1 - weight) + ordered[upper]! * weight;
  return Math.round(interp * 10000) / 10000;
}

export function summarizeDistribution(values: readonly number[]): RiskDistribution {
  const finite = values.filter((v) => Number.isFinite(v));
  if (finite.length === 0) {
    return { p50: 0, p90: 0, mean: 0, min: 0, max: 0 };
  }
  const ordered = [...finite].sort((a, b) => a - b);
  const sum = ordered.reduce((acc, v) => acc + v, 0);
  const p50 = computePercentile(ordered, 50);
  const p90 = Math.max(p50, computePercentile(ordered, 90));
  return {
    p50,
    p90,
    mean: Math.round((sum / ordered.length) * 10000) / 10000,
    min: ordered[0]!,
    max: Math.max(p90, ordered[ordered.length - 1]!),
  };
}

/**
 * Compute progressive running RiskEnvelope from partial SSE `risk_scenario` frames
 * so the Pareto SVG bands animate smoothly as scenarios stream in.
 */
export function aggregateStreamingRiskEnvelope(params: {
  incidentId: string;
  seed: number;
  scenario: string;
  baselinePoint: ParetoPointSummary | null;
  scenarios: readonly RiskScenarioMetrics[];
}): RiskEnvelope | null {
  if (params.scenarios.length === 0) {
    return null;
  }
  const costs = params.scenarios.map((s) => s.cost_eur);
  const delays = params.scenarios.map((s) => s.delay_hours);
  const carbons = params.scenarios.map((s) => s.scope3_tco2e);
  const costDist = summarizeDistribution(costs);
  const delayDist = summarizeDistribution(delays);
  const carbonDist = summarizeDistribution(carbons);
  const var95 = Math.max(costDist.p90, computePercentile(costs, 95));
  const baselineCost =
    params.baselinePoint?.total_cost_eur ?? Math.min(...costs);
  return {
    incident_id: params.incidentId,
    seed: params.seed,
    scenario: params.scenario,
    event_rate: 1.0,
    n_scenarios: params.scenarios.length,
    horizon_hours: 72,
    baseline_cost_eur: baselineCost,
    baseline_delay_hours:
      params.baselinePoint?.total_delay_hours ?? Math.min(...delays),
    baseline_scope3_tco2e:
      params.baselinePoint?.total_scope3_tco2e ?? Math.min(...carbons),
    cost_eur: costDist,
    delay_hours: delayDist,
    scope3_tco2e: carbonDist,
    var_95_eur: var95,
    var_95_loss_eur: Math.max(0, Math.round((var95 - baselineCost) * 100) / 100),
    events_sha256: params.scenarios[params.scenarios.length - 1]!.events_sha256,
    scenarios: [...params.scenarios],
  };
}

/**
 * Deterministic seeded Replay fallback envelope when running against pre-merge
 * backends that do not yet expose `POST /risk/envelope`.
 */
export function buildDeterministicFallbackRiskEnvelope(params: {
  incidentId: string;
  scenarioCode: string;
  seed: number;
  baselinePoint: ParetoPointSummary;
  nScenarios?: number;
}): RiskEnvelope {
  const n = Math.max(20, Math.min(30, params.nScenarios ?? 24));
  const baseCost = Math.max(1000, params.baselinePoint.total_cost_eur);
  const baseDelay =
    params.baselinePoint.total_delay_hours > 0.01
      ? params.baselinePoint.total_delay_hours
      : (params.baselinePoint.weighted_transit_hours ?? 4.0);
  const baseCarbon = Math.max(5, params.baselinePoint.total_scope3_tco2e);

  let state = (params.seed ^ 0x9e3779b9) >>> 0;
  const nextRand = (): number => {
    state = (Math.imul(state, 1664525) + 1013904223) >>> 0;
    return state / 0x100000000;
  };

  const fakeSha = "d".repeat(64);
  const scenarios: RiskScenarioMetrics[] = [];
  for (let i = 0; i < n; i += 1) {
    const r1 = nextRand();
    const r2 = nextRand();
    const r3 = nextRand();
    // Right-skewed disruption shock multiplier matching domain/risk.py
    const tail = r1 > 0.78 ? 0.16 + (r1 - 0.78) * 0.75 : r1 * 0.14;
    const costDelta = Math.round(baseCost * (0.03 + tail));
    const delayDelta = Math.round((0.4 + r2 * 4.8 + tail * 8.0) * 100) / 100;
    const carbonDelta = Math.round(baseCarbon * (0.02 + r3 * 0.18) * 100) / 100;
    scenarios.push({
      scenario_index: i,
      scenario_seed: params.seed + i * 17,
      event_count: 1 + (i % 3),
      event_types: [i % 2 === 0 ? "MARINE_STORM" : "CORRIDOR_CLOSURE_DGT"],
      events_sha256: fakeSha,
      cost_eur: baseCost + costDelta,
      delay_hours: Math.round((baseDelay + delayDelta) * 100) / 100,
      scope3_tco2e: Math.round((baseCarbon + carbonDelta) * 100) / 100,
      cost_delta_eur: costDelta,
      delay_delta_hours: delayDelta,
      scope3_delta_tco2e: carbonDelta,
    });
  }

  return aggregateStreamingRiskEnvelope({
    incidentId: params.incidentId,
    seed: params.seed,
    scenario: params.scenarioCode,
    baselinePoint: params.baselinePoint,
    scenarios,
  })!;
}

/**
 * Known Iberian targets for the What-If structured constraint editor.
 */
export const WHAT_IF_TARGET_OPTIONS: Record<
  WhatIfConstraintKind,
  readonly { id: string; label: string }[]
> = {
  ban_node: [
    { id: "HUB-VAL", label: "HUB-VAL · Valencia" },
    { id: "HUB-MAD", label: "HUB-MAD · Madrid" },
    { id: "HUB-ZAR", label: "HUB-ZAR · Zaragoza" },
    { id: "TERM-CAR", label: "TERM-CAR · Cartagena" },
    { id: "TERM-TAR", label: "TERM-TAR · Tarragona" },
    { id: "TERM-HUE", label: "TERM-HUE · Huelva" },
    { id: "TERM-PUE", label: "TERM-PUE · Puertollano" },
    { id: "TERM-BIL", label: "TERM-BIL · Bilbao" },
  ],
  ban_mode: [
    { id: "RAIL", label: "RAIL · Iberian Rail" },
    { id: "SEA", label: "SEA · Maritime Cabotage" },
    { id: "TRUCK", label: "TRUCK · Road Freight" },
  ],
  ban_edge: [
    { id: "EDGE-CAR-VAL-TRUCK", label: "TERM-CAR -> HUB-VAL (AP-7)" },
    { id: "EDGE-TAR-VAL-RAIL", label: "TERM-TAR -> HUB-VAL (Rail)" },
    { id: "EDGE-VAL-MAD-TRUCK", label: "HUB-VAL -> HUB-MAD (A-3)" },
    { id: "EDGE-TAR-ZAR-RAIL", label: "TERM-TAR -> HUB-ZAR (Ebro Rail)" },
    { id: "EDGE-PUE-MAD-TRUCK", label: "TERM-PUE -> HUB-MAD (A-4)" },
  ],
};

/**
 * Convert structured What-If constraints into canonical ES/EN NL clauses for
 * `POST /incidents/{id}/time-travel` (`pending_nl_constraints`).
 */
export function constraintToNlClause(item: WhatIfConstraintInput): string {
  if (item.nl_text && item.nl_text.trim().length > 0) {
    return item.nl_text.trim();
  }
  switch (item.kind) {
    case "ban_node":
      return `Avoid node ${item.target_id}`;
    case "ban_mode":
      return `Ban mode ${item.target_id}`;
    case "ban_edge":
      return `Avoid edge ${item.target_id}`;
  }
}

export function constraintToOperatorId(item: WhatIfConstraintInput): string {
  const suffix =
    item.kind === "ban_node"
      ? "NODE"
      : item.kind === "ban_edge"
        ? "EDGE"
        : "MODE";
  return `OP-BAN-${suffix}-${item.target_id}`;
}

/**
 * Parse a quick deterministic preview of ES/EN multi-restrictions locally when
 * the backend `/what-if` endpoint is unavailable (pre-merge fallback).
 */
export function parseLocalWhatIfConstraints(rawText: string): WhatIfConstraintInput[] {
  const text = rawText.toLowerCase();
  const found: WhatIfConstraintInput[] = [];
  const add = (kind: WhatIfConstraintKind, target_id: string, nl_text: string) => {
    if (!found.some((c) => c.kind === kind && c.target_id === target_id)) {
      found.push({ kind, target_id, nl_text });
    }
  };

  const nodeAliases: readonly [RegExp, string][] = [
    [/valencia|hub-val/, "HUB-VAL"],
    [/madrid|hub-mad/, "HUB-MAD"],
    [/zaragoza|hub-zar/, "HUB-ZAR"],
    [/cartagena|term-car/, "TERM-CAR"],
    [/tarragona|term-tar/, "TERM-TAR"],
    [/huelva|term-hue/, "TERM-HUE"],
    [/puertollano|term-pue/, "TERM-PUE"],
    [/bilbao|term-bil/, "TERM-BIL"],
  ];

  const hasNegation =
    /\b(no|sin|evita|avoid|ban|prohib|excl|cerr|close|block|sin usar|no uses)\b/.test(
      text,
    );

  if (hasNegation) {
    for (const [pattern, nodeId] of nodeAliases) {
      if (pattern.test(text)) {
        add("ban_node", nodeId, rawText.trim());
      }
    }
    if (/\b(tren|rail|ferrocarril)\b/.test(text)) {
      add("ban_mode", "RAIL", rawText.trim());
    }
    if (/\b(barco|sea|marit|cabotaje|vessel|ship)\b/.test(text)) {
      add("ban_mode", "SEA", rawText.trim());
    }
    if (/\b(camion|camión|truck|carretera|road)\b/.test(text)) {
      add("ban_mode", "TRUCK", rawText.trim());
    }
  }

  return found;
}

/**
 * Synthesize a faithful deterministic `WhyThisPlanReport` from active frontier +
 * sensitivity data when running against a pre-merge backend without `/why-this-plan`.
 */
export function buildFallbackWhyThisPlanReport(params: {
  incidentId: string;
  branchId: string;
  points: readonly ParetoPointSummary[];
  selectedPlanId: string | null;
  sensitivity: SensitivityReportSummary | null;
  activeConstraints: readonly WhatIfConstraintInput[];
}): WhyThisPlanReport {
  const selected =
    params.points.find((p) => p.plan_id === params.selectedPlanId) ??
    params.points[0] ??
    null;

  const selectedDelay = selected
    ? selected.total_delay_hours + (selected.weighted_transit_hours ?? 0)
    : 0;

  const alternatives: DiscardedAlternative[] = selected
    ? params.points
        .filter((p) => p.plan_id !== selected.plan_id)
        .map((plan) => {
          const deltaCost =
            Math.round((plan.total_cost_eur - selected.total_cost_eur) * 100) /
            100;
          const planDelay =
            plan.total_delay_hours + (plan.weighted_transit_hours ?? 0);
          const deltaDelay = Math.round((planDelay - selectedDelay) * 100) / 100;
          const deltaCarbon =
            Math.round(
              (plan.total_scope3_tco2e - selected.total_scope3_tco2e) * 1000,
            ) / 1000;

          let reason: DiscardedAlternative["reason"] = "pareto_tradeoff";
          if (deltaCost > 1 && deltaDelay >= -0.01 && deltaCarbon >= -0.01) {
            reason = "dominated_by_selected";
          } else if (deltaCost > 1 && Math.abs(deltaDelay) < 0.05) {
            reason = "higher_cost";
          } else if (deltaDelay > 0.05 && Math.abs(deltaCost) <= 1) {
            reason = "higher_delay";
          } else if (deltaCarbon > 0.05 && Math.abs(deltaCost) <= 1) {
            reason = "higher_carbon";
          }

          return {
            plan_id: plan.plan_id,
            anchor: plan.anchor,
            status: plan.status,
            metrics: {
              total_cost_eur: plan.total_cost_eur,
              total_delay_hours: plan.total_delay_hours,
              weighted_transit_hours: plan.weighted_transit_hours ?? 0,
              scope3_tco2e: plan.total_scope3_tco2e,
              vip_cliffs_triggered: plan.vip_cliffs_triggered,
            },
            delta_cost_eur: deltaCost,
            delta_delay_hours: deltaDelay,
            delta_scope3_tco2e: deltaCarbon,
            reason,
            summary: `${plan.anchor} discarded vs ${selected.plan_id}: cost ${
              deltaCost >= 0 ? "+" : ""
            }${deltaCost.toFixed(0)} EUR, delay ${
              deltaDelay >= 0 ? "+" : ""
            }${deltaDelay.toFixed(1)} h, Scope 3 ${
              deltaCarbon >= 0 ? "+" : ""
            }${deltaCarbon.toFixed(2)} tCO2e.`,
          };
        })
    : [];

  const iisIds = params.sensitivity?.iis?.constraint_ids ?? [];
  const marginalFromBottlenecks: ConstraintMarginalCost[] = (
    params.sensitivity?.binding_bottlenecks ?? []
  )
    .slice(0, 4)
    .map((b) => ({
      constraint_id: b.constraint_id,
      kind: b.category,
      target_id: b.node_id ?? b.edge_id ?? b.mode ?? b.category,
      description:
        b.description ||
        `Binding ${b.category} shadow price €${b.shadow_price_eur_per_unit.toFixed(2)}/${b.unit}`,
      binding: true,
      restores_feasibility: iisIds.includes(b.constraint_id),
      baseline_status: selected?.status ?? params.sensitivity?.status ?? "OPTIMAL",
      relaxation_status: "OPTIMAL",
      baseline_cost_eur: selected?.total_cost_eur ?? null,
      relaxed_cost_eur: selected
        ? Math.max(0, selected.total_cost_eur - b.shadow_price_eur_per_unit * 40)
        : null,
      marginal_cost_eur: Math.round(b.shadow_price_eur_per_unit * 40),
      marginal_delay_hours: 0,
      marginal_scope3_tco2e: 0,
      relaxed_plan_id: null,
      explanation: `Shadow price €${b.shadow_price_eur_per_unit.toFixed(2)}/${b.unit} on ${
        b.node_id ?? b.edge_id ?? b.constraint_id
      }.`,
    }));

  const marginalFromEditor: ConstraintMarginalCost[] = params.activeConstraints
    .map((c) => {
      const cid = constraintToOperatorId(c);
      return {
        constraint_id: cid,
        kind: c.kind,
        target_id: c.target_id,
        description: c.nl_text || `${c.kind} ${c.target_id}`,
        binding: iisIds.includes(cid) || params.sensitivity?.status === "INFEASIBLE",
        restores_feasibility: iisIds.includes(cid),
        baseline_status: params.sensitivity?.status ?? selected?.status ?? "OPTIMAL",
        relaxation_status: "OPTIMAL",
        baseline_cost_eur: selected?.total_cost_eur ?? null,
        relaxed_cost_eur: null,
        marginal_cost_eur: null,
        marginal_delay_hours: null,
        marginal_scope3_tco2e: null,
        relaxed_plan_id: null,
        explanation: `Active operator restriction (${c.kind}: ${c.target_id}).`,
      };
    })
    .filter(
      (item) =>
        !marginalFromBottlenecks.some(
          (b) => b.constraint_id === item.constraint_id,
        ),
    );

  return {
    incident_id: params.incidentId,
    branch_id: params.branchId,
    status:
      selected?.status ??
      (params.sensitivity?.status === "INFEASIBLE" ? "INFEASIBLE" : "OPTIMAL"),
    selected_plan_id: selected?.plan_id ?? null,
    selected_anchor: selected?.anchor ?? null,
    selected_metrics: selected
      ? {
          total_cost_eur: selected.total_cost_eur,
          total_delay_hours: selected.total_delay_hours,
          weighted_transit_hours: selected.weighted_transit_hours ?? 0,
          scope3_tco2e: selected.total_scope3_tco2e,
          vip_cliffs_triggered: selected.vip_cliffs_triggered,
        }
      : null,
    pareto_frontier_size: params.points.length,
    alternatives,
    marginal_constraints: [...marginalFromEditor, ...marginalFromBottlenecks],
    sensitivity_status: params.sensitivity?.status ?? null,
    iis_constraint_ids: iisIds,
    explanation: selected
      ? `Selected ${selected.anchor} (${selected.plan_id}) on branch ${params.branchId} across ${params.points.length} Pareto frontier plans.`
      : `Branch ${params.branchId} has no feasible plan; inspect active IIS constraints below to relax bottlenecks.`,
    deterministic: true,
    cost_eur: 0,
  };
}

/**
 * Synthesize deterministic Replay Recommendation Cards when running without the
 * V20-03 `/watchdog/recommendations` backend endpoint (graceful preview mode).
 */
export function buildReplayFallbackRecommendations(params: {
  scenario: ScenarioDescriptor;
  threadId: string | null;
  unlockMoves: readonly UnlockMoveSummary[];
  branchSnapshot: BranchSnapshot | null;
}): WatchdogRecommendationRecord[] {
  const nowIso = "2026-12-21T18:00:00Z";
  const sha = "a".repeat(64);
  const threadId = params.threadId ?? `thread-${params.scenario.incidentId}`;

  if (params.unlockMoves.length > 0) {
    return params.unlockMoves.slice(0, 3).map((move, idx) => {
      const recId = `REC-${params.scenario.id}-${String(idx + 1).padStart(2, "0")}`;
      const baselineCost =
        move.baseline_cost_eur ??
        params.branchSnapshot?.paretoPoints[0]?.total_cost_eur ??
        196000;
      const expectedCost =
        move.counterfactual_cost_eur ?? Math.max(0, baselineCost - move.net_roi_eur);
      const card: RecommendationCard = {
        recommendation_id: recId,
        dedupe_key: `watchdog:${params.scenario.code}:${move.clause_id}`,
        incident_id: params.scenario.incidentId,
        scenario_code: params.scenario.id,
        thread_id: threadId,
        source_branch_id: "v1",
        trigger: {
          dedupe_key: `watchdog:${params.scenario.code}:${move.clause_id}`,
          source:
            move.move_type === "INVOKE_FORCE_MAJEURE"
              ? "open_meteo_weather"
              : "erp.inventory",
          entity_id: params.scenario.code,
          metric:
            move.move_type === "INVOKE_FORCE_MAJEURE"
              ? "wave_height_m"
              : "rail_min_lot_slack",
          value: move.move_type === "INVOKE_FORCE_MAJEURE" ? 4.2 : 18.5,
          unit: move.move_type === "INVOKE_FORCE_MAJEURE" ? "m" : "t",
          threshold: move.move_type === "INVOKE_FORCE_MAJEURE" ? 3.5 : 40.0,
          comparison: move.move_type === "INVOKE_FORCE_MAJEURE" ? "ge" : "le",
          severity: idx === 0 ? "critical" : "high",
          breach_kind: "threshold+ewma_shock",
          ewma_value: move.move_type === "INVOKE_FORCE_MAJEURE" ? 2.1 : 32.0,
          previous_ewma: move.move_type === "INVOKE_FORCE_MAJEURE" ? 1.8 : 36.0,
          sample_count: 6,
          observed_at: nowIso,
          telemetry_sha256: move.telemetry_sha256 ?? sha,
          description: `${params.scenario.title} — proactive trigger on ${params.scenario.code}.`,
          details: { corridor: params.scenario.corridor },
        },
        action: {
          move_type: move.move_type,
          unlock_id: move.waiver_id,
          clause_id: move.clause_id,
          fork_reason: `Watchdog Approve & Fork · ${move.move_type} Cl. ${move.clause_id}`,
        },
        title: move.title,
        summary: `Solver-proven ${move.mechanism} via Clause ${move.clause_id} saves €${Math.round(
          move.net_roi_eur,
        ).toLocaleString("en-IE")} net on ${params.scenario.code}.`,
        expected_impact: {
          baseline_cost_eur: baselineCost,
          expected_cost_eur: expectedCost,
          expected_cost_delta_eur: -Math.abs(move.net_roi_eur),
          expected_savings_eur: Math.max(0, move.gross_savings_eur),
          fee_eur: move.fee_eur,
          expected_delay_hours: 0,
          expected_scope3_tco2e:
            params.branchSnapshot?.paretoPoints[0]?.total_scope3_tco2e ?? 34.2,
          unmet_avoided_tonnes: move.unmet_avoided_tonnes ?? 120,
          solver_status: "OPTIMAL",
          counterfactual_plan_id: `PLAN-UNLOCK-${move.clause_id}`,
          counterfactual_status: move.counterfactual_status ?? "OPTIMAL",
        },
        net_roi_eur: move.net_roi_eur,
        roi_ratio: move.roi_multiple,
        shadow_price: {
          constraint_id:
            move.source_bottleneck_ids?.[0] ?? `CAP-${params.scenario.code}`,
          category: "capacity_cap",
          shadow_price_eur_per_unit: 420.0,
          unit: "tonne",
          edge_id: null,
          node_id: params.scenario.code,
          sku_id: "PP-HOMO-25",
          mode: move.move_type === "APPLY_WAIVER" ? "RAIL" : "SEA",
          bucket_index: 3,
          bucket_label: "T+18h",
          source_constraint_id: null,
          current_rhs: 240,
          slack: 0,
          description: `Binding corridor bottleneck at ${params.scenario.code}`,
          matched_unlock_source_ids: move.source_bottleneck_ids ?? [],
        },
        citation: {
          pdf_id: move.citation?.pdf_id ?? "CONTRACT-IBERPLAST-SLA",
          doc_type: move.citation?.doc_type ?? "customer_sla",
          entity_id: move.entity_id ?? params.scenario.code,
          clause_id: move.clause_id,
          page_number: move.citation?.page_number ?? 2,
          bbox_json: move.citation?.bbox ?? [0.08, 0.24, 0.92, 0.36],
          verbatim_quote:
            move.citation?.verbatim_quote ||
            `Clause ${move.clause_id}: Telemetry-verified relief on ${params.scenario.corridor}.`,
        },
        evidence_hashes: {
          alert_sha256: sha,
          trigger_evidence_sha256: sha,
          solver_evidence_sha256: sha,
          citation_sha256: sha,
          telemetry_proof_sha256: move.telemetry_sha256 ?? sha,
          dry_run_diff_sha256: null,
          legal_notice_sha256: null,
          evidence_sha256: sha,
        },
        created_at: nowIso,
        card_sha256: sha,
      };
      return {
        recommendation_id: recId,
        queue_id: idx + 1,
        dedupe_key: card.dedupe_key,
        incident_id: params.scenario.incidentId,
        thread_id: threadId,
        status: "pending",
        card,
        card_sha256: sha,
        actor: null,
        reason: null,
        branch_id: null,
        created_at: nowIso,
        updated_at: nowIso,
        decided_at: null,
      };
    });
  }

  // Default proactive recommendation before baseline run (based on active scenario)
  const defaultClause = params.scenario.id === "S2" ? "4.1" : "11.3";
  const defaultMoveType =
    params.scenario.id === "S2" ? "APPLY_WAIVER" : "INVOKE_FORCE_MAJEURE";
  const defaultRoi = params.scenario.id === "S2" ? 21500 : 64000;
  const defaultFee = params.scenario.id === "S2" ? 4500 : 0;
  const recId = `REC-${params.scenario.id}-01`;
  const card: RecommendationCard = {
    recommendation_id: recId,
    dedupe_key: `watchdog:${params.scenario.code}:${defaultClause}`,
    incident_id: params.scenario.incidentId,
    scenario_code: params.scenario.id,
    thread_id: threadId,
    source_branch_id: "v1",
    trigger: {
      dedupe_key: `watchdog:${params.scenario.code}:${defaultClause}`,
      source:
        defaultMoveType === "INVOKE_FORCE_MAJEURE"
          ? "open_meteo_weather"
          : "dgt_datex2",
      entity_id: params.scenario.code,
      metric:
        defaultMoveType === "INVOKE_FORCE_MAJEURE"
          ? "wave_height_m"
          : "corridor_closure_count",
      value: defaultMoveType === "INVOKE_FORCE_MAJEURE" ? 4.4 : 3.0,
      unit: defaultMoveType === "INVOKE_FORCE_MAJEURE" ? "m" : "closures",
      threshold: defaultMoveType === "INVOKE_FORCE_MAJEURE" ? 3.5 : 1.0,
      comparison: "ge",
      severity: "critical",
      breach_kind: "threshold+ewma_shock",
      ewma_value: 2.1,
      previous_ewma: 1.7,
      sample_count: 5,
      observed_at: nowIso,
      telemetry_sha256: sha,
      description: `${params.scenario.title} — EWMA shock detected on ${params.scenario.code}.`,
      details: { corridor: params.scenario.corridor },
    },
    action: {
      move_type: defaultMoveType,
      unlock_id: `UNLOCK-${params.scenario.id}-${defaultClause}`,
      clause_id: defaultClause,
      fork_reason: `Proactive Watchdog · ${defaultMoveType} Cl. ${defaultClause}`,
    },
    title:
      defaultMoveType === "INVOKE_FORCE_MAJEURE"
        ? `Force Majeure Relief · Cl. ${defaultClause} (${params.scenario.shortTitle})`
        : `Contractual Rail Waiver · Cl. ${defaultClause} (${params.scenario.shortTitle})`,
    summary: `${params.scenario.primaryMechanism}. Solver-verified net ROI €${defaultRoi.toLocaleString(
      "en-IE",
    )} with 0 SQL/RAG recompute.`,
    expected_impact: {
      baseline_cost_eur: 196000,
      expected_cost_eur: 196000 - defaultRoi,
      expected_cost_delta_eur: -defaultRoi,
      expected_savings_eur: defaultRoi + defaultFee,
      fee_eur: defaultFee,
      expected_delay_hours: 0,
      expected_scope3_tco2e: 34.8,
      unmet_avoided_tonnes: 145,
      solver_status: "OPTIMAL",
      counterfactual_plan_id: `PLAN-REC-${params.scenario.id}`,
      counterfactual_status: "OPTIMAL",
    },
    net_roi_eur: defaultRoi,
    roi_ratio: defaultFee > 0 ? Math.round((defaultRoi / defaultFee) * 10) / 10 : null,
    shadow_price: {
      constraint_id: `CAP-${params.scenario.code}-T18`,
      category: "terminal_outage",
      shadow_price_eur_per_unit: 445.0,
      unit: "tonne",
      edge_id: null,
      node_id: params.scenario.code,
      sku_id: "PP-HOMO-25",
      mode: defaultMoveType === "APPLY_WAIVER" ? "RAIL" : "SEA",
      bucket_index: 3,
      bucket_label: "T+18h",
      source_constraint_id: null,
      current_rhs: 220,
      slack: 0,
      description: `Shadow price at ${params.scenario.code} prior to T+18h depletion cliff`,
      matched_unlock_source_ids: [`CAP-${params.scenario.code}-T18`],
    },
    citation: {
      pdf_id: "CONTRACT-IBERPLAST-SLA",
      doc_type: "customer_sla",
      entity_id: params.scenario.code,
      clause_id: defaultClause,
      page_number: 2,
      bbox_json: [0.08, 0.24, 0.92, 0.36],
      verbatim_quote: `Clause ${defaultClause}: Verified telemetry proof unlocks contractual relief on ${params.scenario.corridor}.`,
    },
    evidence_hashes: {
      alert_sha256: sha,
      trigger_evidence_sha256: sha,
      solver_evidence_sha256: sha,
      citation_sha256: sha,
      telemetry_proof_sha256: sha,
      dry_run_diff_sha256: null,
      legal_notice_sha256: null,
      evidence_sha256: sha,
    },
    created_at: nowIso,
    card_sha256: sha,
  };

  return [
    {
      recommendation_id: recId,
      queue_id: 1,
      dedupe_key: card.dedupe_key,
      incident_id: params.scenario.incidentId,
      thread_id: threadId,
      status: "pending",
      card,
      card_sha256: sha,
      actor: null,
      reason: null,
      branch_id: null,
      created_at: nowIso,
      updated_at: nowIso,
      decided_at: null,
    },
  ];
}
