import assert from "node:assert/strict";
import test from "node:test";

import {
  PARETO_SVG_HEIGHT,
  PARETO_SVG_WIDTH,
  buildParetoPlotModel,
} from "@/lib/pareto-chart";
import { prepareDeckScene } from "@/lib/deck-scene";
import {
  DEFAULT_COST_METER_STATE,
  aggregateStreamingRiskEnvelope,
  buildDeterministicFallbackRiskEnvelope,
  buildFallbackWhyThisPlanReport,
  buildReplayFallbackRecommendations,
  extractRecommendationMapPreview,
  parseLocalWhatIfConstraints,
  resolveCostBudgetTone,
  resolveDisplayedRunCost,
} from "@/lib/v2-surfaces";
import { HEADLINE_SCENARIOS, type ParetoPointSummary } from "@/types/control-tower";

const SAMPLE_POINTS: ParetoPointSummary[] = [
  {
    plan_id: "PLAN-MIN-COST",
    anchor: "MIN_COST",
    total_cost_eur: 142000,
    total_delay_hours: 4.5,
    weighted_transit_hours: 11.2,
    total_scope3_tco2e: 28.4,
    vip_cliffs_triggered: [],
    status: "OPTIMAL",
  },
  {
    plan_id: "PLAN-BALANCED",
    anchor: "BALANCED",
    total_cost_eur: 156000,
    total_delay_hours: 2.0,
    weighted_transit_hours: 8.6,
    total_scope3_tco2e: 33.1,
    vip_cliffs_triggered: [],
    status: "OPTIMAL",
  },
  {
    plan_id: "PLAN-MIN-DELAY",
    anchor: "MIN_DELAY",
    total_cost_eur: 178000,
    total_delay_hours: 0.5,
    weighted_transit_hours: 6.4,
    total_scope3_tco2e: 41.8,
    vip_cliffs_triggered: [],
    status: "OPTIMAL",
  },
];

test("Pareto SVG projects P50/P90/VaR risk bands in both 2D+Z and 3D ISO within viewBox bounds", () => {
  const envelope = buildDeterministicFallbackRiskEnvelope({
    incidentId: "INC-F1-01",
    scenarioCode: "S1",
    seed: 202701,
    baselinePoint: SAMPLE_POINTS[0]!,
    nScenarios: 24,
  });

  assert.equal(envelope.n_scenarios, 24);
  assert.ok(envelope.cost_eur.p50 <= envelope.cost_eur.p90);
  assert.ok(envelope.cost_eur.p90 <= envelope.var_95_eur);

  const partial = aggregateStreamingRiskEnvelope({
    incidentId: "INC-F1-01",
    seed: 202701,
    scenario: "S1",
    baselinePoint: SAMPLE_POINTS[0]!,
    scenarios: envelope.scenarios.slice(0, 6),
  });
  assert.ok(partial && partial.n_scenarios === 6);

  for (const projection of ["2d_z", "iso_3d"] as const) {
    const plot = buildParetoPlotModel({
      points: SAMPLE_POINTS,
      activeBranchId: "v1",
      selectedPlanId: "PLAN-BALANCED",
      projection,
      riskEnvelope: envelope,
    });
    assert.ok(plot.riskBand, `expected riskBand for ${projection}`);
    assert.ok(plot.riskBand.bandRect.width > 0);
    assert.ok(plot.riskBand.bandRect.height > 0);
    assert.ok(
      plot.riskBand.p90Point.x >= 0 &&
        plot.riskBand.p90Point.x <= PARETO_SVG_WIDTH &&
        plot.riskBand.p90Point.y >= 0 &&
        plot.riskBand.p90Point.y <= PARETO_SVG_HEIGHT,
    );
    assert.equal(plot.riskBand.isoPillars.length, 4);
  }
});

test("Recommendation Card hover preview drives Deck.gl impact beacon on target Iberian node", () => {
  const recs = buildReplayFallbackRecommendations({
    scenario: HEADLINE_SCENARIOS[0]!,
    threadId: "thread-INC-F1-01",
    unlockMoves: [],
    branchSnapshot: null,
  });
  assert.equal(recs.length, 1);

  const preview = extractRecommendationMapPreview(recs[0]!);
  assert.ok(preview);
  assert.equal(preview.entityId, "TERM-CAR");
  assert.equal(preview.clauseId, "11.3");

  const scene = prepareDeckScene({
    telemetry: null,
    selectedScenarioId: "S1",
    disruptedNodeId: "TERM-CAR",
    streamState: "idle",
    activeBranchId: "v1",
    activePlan: null,
    contradictions: [],
    previewImpactNodeId: preview.entityId,
  });

  const beacon = scene.cliffBeacons.find((b) => b.kind === "impact_preview");
  assert.ok(beacon, "expected impact_preview beacon on hovered recommendation node");
  assert.equal(beacon.nodeId, "TERM-CAR");
});

test("What-If local multi-restriction parser and Why-this-plan fallback stay deterministic and EUR 0.00", () => {
  const parsed = parseLocalWhatIfConstraints(
    "No uses el almacén de Valencia y evita tren",
  );
  assert.deepEqual(
    parsed.map((c) => `${c.kind}:${c.target_id}`),
    ["ban_node:HUB-VAL", "ban_mode:RAIL"],
  );

  const why = buildFallbackWhyThisPlanReport({
    incidentId: "INC-F1-01",
    branchId: "v1",
    points: SAMPLE_POINTS,
    selectedPlanId: "PLAN-BALANCED",
    sensitivity: null,
    activeConstraints: parsed,
  });
  assert.equal(why.cost_eur, 0);
  assert.equal(why.deterministic, true);
  assert.equal(why.alternatives.length, 2);
  assert.equal(why.marginal_constraints.length, 2);
});

test("Cost Meter HUD enforces EUR 0.00 in Replay and Kill Switch states and flags Live budget warnings", () => {
  assert.equal(resolveDisplayedRunCost(DEFAULT_COST_METER_STATE), 0);
  assert.equal(resolveCostBudgetTone(DEFAULT_COST_METER_STATE), "safe");

  const liveMid = {
    ...DEFAULT_COST_METER_STATE,
    mode: "live" as const,
    runCostEur: 0.04,
    callsThisRun: 3,
  };
  assert.equal(resolveDisplayedRunCost(liveMid), 0.04);
  assert.equal(resolveCostBudgetTone(liveMid), "warn");

  const killed = {
    ...liveMid,
    llmDisabled: true,
  };
  assert.equal(resolveDisplayedRunCost(killed), 0);
  assert.equal(resolveCostBudgetTone(killed), "killed");
});
