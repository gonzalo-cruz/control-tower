/**
 * Strict TypeScript contract & pure formatting helpers for the static
 * MLflow-free `/evals.json` export produced by V21-04 (`export_static.py`).
 */

export interface EvalsProvenance {
  reference_customer: string;
  disclaimer: string;
  seed: number;
  external_feeds_mode: string;
  mlflow_experiment: string;
  mlflow_publicly_exposed: boolean;
  golden_split_isolated: boolean;
  generated_from: string[];
}

export interface StaticEvalMetric {
  name: string;
  value: number;
  unit: string;
  threshold: string;
  passed: boolean;
  note: string;
}

export interface StaticEvalSplit {
  split: string;
  label: string;
  incidents_total: number;
  incidents_evaluated: number;
  elapsed_seconds: number;
  all_passed: boolean;
  mlflow_run_id: string | null;
  source: string;
  golden_incidents_used: number;
  metrics: StaticEvalMetric[];
  caveats: string[];
}

export interface GoldenIncidentRow {
  incident_id: string;
  family: string;
  plan_status: "OPTIMAL" | "INFEASIBLE" | string;
  citations_valid: number;
  citations_total: number;
  contradictions_predicted: number;
  contradictions_expected: number;
  critical_fn: number;
  critical_gt: number;
  plan_valid: boolean;
  zero_recompute: boolean;
  e2e_ms: number;
}

export interface AblationEngineRow {
  engine: "jev" | "deepseek" | string;
  display_name: string;
  decisions: number;
  fallback_decisions: number;
  fallback_rate_pct: number;
  gate_latency_p50_ms: number;
  gate_latency_p95_ms: number;
  cost_eur_per_100_incidents: number;
  contradiction_f1: number;
  brier_score: number;
  ece: number;
  constraint_parser_accuracy: number;
  escalation_tier_accuracy: number;
  effective_engines: string[];
}

export interface AblationRunEntry {
  id: string;
  label: string;
  split: string;
  mlflow_run_id: string;
  source: string;
  summary: string;
  engines: AblationEngineRow[];
}

export interface StaticChaosScenario {
  scenario_id: string;
  title: string;
  fault_injected: string;
  acceptance: string;
  status: "PASS" | "FAIL" | string;
  passed: boolean;
  duration_ms: number;
  summary: string;
}

export interface StaticChaosBundle {
  schema_version: string;
  seed: number;
  total: number;
  passed: number;
  failed: number;
  all_passed: boolean;
  duration_ms: number;
  scenarios: StaticChaosScenario[];
}

export interface StaticEvalsBundle {
  schema_version: string;
  provenance: EvalsProvenance;
  v1_dev: StaticEvalSplit;
  v1_golden: StaticEvalSplit;
  v1_golden_incidents: GoldenIncidentRow[];
  v2_events_dev: StaticEvalSplit;
  ablation_runs: AblationRunEntry[];
  chaos: StaticChaosBundle;
}

export function formatEvalMetricValue(metric: StaticEvalMetric): string {
  if (metric.unit === "%") {
    const decimals = Number.isInteger(metric.value) ? 0 : 2;
    return `${metric.value.toFixed(decimals)}%`;
  }
  if (metric.unit === "f1") {
    return metric.value.toFixed(4);
  }
  if (metric.unit === "ms") {
    return `${metric.value.toFixed(1)} ms`;
  }
  if (metric.unit.startsWith("EUR")) {
    return `€${metric.value.toFixed(2)}`;
  }
  return `${metric.value} ${metric.unit}`.trim();
}

export function formatMetricLabel(name: string): string {
  const MAP: Record<string, string> = {
    sql_impact_exact_match: "SQL impact exact match",
    sql_recovery_rate: "SQL AST retry recovery",
    citation_faithfulness: "Verbatim citation faithfulness",
    bbox_citation_validity: "PyMuPDF bbox coordinate validity",
    contradiction_detection_f1: "Contradiction detection F1",
    plan_mathematical_validity: "MILP mathematical validity",
    optimality_gap_pct: "Pareto optimality gap",
    waiver_arbitrage_precision_and_roi: "Waiver arbitrage precision & ROI",
    time_travel_zero_recompute: "Time-Travel 0-recompute forks",
    cost_and_latency: "Replay cost & interactive SLA",
    event_detection_rate: "Stochastic event detection rate",
    recommendation_acceptance_rate: "Recommendation acceptance rate",
    p90_calibration_coverage: "Monte Carlo P90 coverage",
    fork_p95_latency_ms: "Warm-start fork p95 latency",
    zero_recompute_rate: "Evidence checkpoint 0-recompute",
    llm_cost_eur_per_event: "LLM cost per event (Replay)",
  };
  return MAP[name] ?? name.replaceAll("_", " ");
}

export function formatFamilyLabel(family: string): string {
  const MAP: Record<string, string> = {
    terminal_cascade: "Terminal cascade",
    storm_adr_scope3: "Storm · ADR · Scope 3",
    multidoc_force_majeure: "Multi-doc · Force Majeure",
    schema_drift_quarantine: "Schema drift · Quarantine",
    iis_waiver_arbitrage: "IIS · Waiver arbitrage",
  };
  return MAP[family] ?? family;
}

export interface AblationComparisonDelta {
  p50Speedup: number;
  p95Speedup: number;
  deepseekFallbackPct: number;
  jevFallbackPct: number;
  costSavingsEurPer100: number;
  brierAdvantageDeepSeek: number;
}

export function computeAblationDelta(
  run: AblationRunEntry,
): AblationComparisonDelta | null {
  const jev = run.engines.find((e) => e.engine === "jev");
  const deepseek = run.engines.find((e) => e.engine === "deepseek");
  if (!jev || !deepseek) {
    return null;
  }
  const p50Speedup =
    jev.gate_latency_p50_ms > 0
      ? deepseek.gate_latency_p50_ms / jev.gate_latency_p50_ms
      : 1;
  const p95Speedup =
    jev.gate_latency_p95_ms > 0
      ? deepseek.gate_latency_p95_ms / jev.gate_latency_p95_ms
      : 1;
  return {
    p50Speedup: Math.round(p50Speedup * 10) / 10,
    p95Speedup: Math.round(p95Speedup * 10) / 10,
    deepseekFallbackPct: deepseek.fallback_rate_pct,
    jevFallbackPct: jev.fallback_rate_pct,
    costSavingsEurPer100: Math.max(
      0,
      deepseek.cost_eur_per_100_incidents - jev.cost_eur_per_100_incidents,
    ),
    brierAdvantageDeepSeek: Math.max(0, jev.brier_score - deepseek.brier_score),
  };
}

export interface GoldenIncidentSummary {
  total: number;
  optimalCount: number;
  infeasibleCount: number;
  totalCitations: number;
  validCitations: number;
  totalCriticalGt: number;
  totalCriticalFn: number;
  meanE2eMs: number;
  maxE2eMs: number;
}

export function summarizeGoldenIncidents(
  rows: readonly GoldenIncidentRow[],
): GoldenIncidentSummary {
  if (rows.length === 0) {
    return {
      total: 0,
      optimalCount: 0,
      infeasibleCount: 0,
      totalCitations: 0,
      validCitations: 0,
      totalCriticalGt: 0,
      totalCriticalFn: 0,
      meanE2eMs: 0,
      maxE2eMs: 0,
    };
  }
  let optimalCount = 0;
  let infeasibleCount = 0;
  let totalCitations = 0;
  let validCitations = 0;
  let totalCriticalGt = 0;
  let totalCriticalFn = 0;
  let e2eSum = 0;
  let maxE2eMs = 0;

  for (const row of rows) {
    if (row.plan_status === "OPTIMAL") optimalCount += 1;
    if (row.plan_status === "INFEASIBLE") infeasibleCount += 1;
    totalCitations += row.citations_total;
    validCitations += row.citations_valid;
    totalCriticalGt += row.critical_gt;
    totalCriticalFn += row.critical_fn;
    e2eSum += row.e2e_ms;
    if (row.e2e_ms > maxE2eMs) maxE2eMs = row.e2e_ms;
  }

  return {
    total: rows.length,
    optimalCount,
    infeasibleCount,
    totalCitations,
    validCitations,
    totalCriticalGt,
    totalCriticalFn,
    meanE2eMs: Math.round((e2eSum / rows.length) * 10) / 10,
    maxE2eMs,
  };
}
