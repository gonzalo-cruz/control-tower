import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";

import {
  PARETO_SVG_HEIGHT,
  PARETO_SVG_WIDTH,
  buildParetoPlotModel,
  buildStructuredUnlockAction,
  getQuickTimeTravelChips,
  rankUnlockMoves,
  resolveEffectiveBranchReliefEur,
} from "@/lib/pareto-chart";
import { decodeControlTowerEvent, parseSseFrame } from "@/lib/sse";
import { prepareDeckScene } from "@/lib/deck-scene";
import type {
  ControlTowerSseEvent,
  ParetoPointSummary,
  UnlockMoveSummary,
} from "@/types/control-tower";

const S1_REPLAY_PATH = path.resolve(
  process.cwd(),
  "..",
  "data",
  "replays",
  "s1.jsonl",
);

function loadS1Events(): ControlTowerSseEvent[] {
  const lines = fs
    .readFileSync(S1_REPLAY_PATH, "utf-8")
    .split(/\r?\n/)
    .filter((line) => line.trim().length > 0);
  const events: ControlTowerSseEvent[] = [];
  for (const line of lines) {
    const parsed = JSON.parse(line) as {
      kind?: string;
      event?: string;
      data?: Record<string, unknown>;
    };
    if (parsed.kind !== "sse_event" || !parsed.event || !parsed.data) {
      continue;
    }
    const frame = parseSseFrame(
      `event: ${parsed.event}\ndata: ${JSON.stringify(parsed.data)}`,
    );
    const decoded = frame ? decodeControlTowerEvent(frame) : null;
    if (decoded) {
      events.push(decoded);
    }
  }
  return events;
}

test("buildParetoPlotModel projects real S1 3-axis frontier in 2D+Z and 3D ISO with finite coords", () => {
  const events = loadS1Events();
  const pareto = events.find((ev) => ev.event === "pareto_ready");
  const unlocks = events.find((ev) => ev.event === "unlock_moves_ready");
  assert.ok(pareto && pareto.event === "pareto_ready");
  assert.ok(unlocks && unlocks.event === "unlock_moves_ready");

  assert.ok(
    (pareto.sensitivity?.binding_bottlenecks.length ?? 0) > 0,
    "expected binding shadow prices from S1 sensitivity_report",
  );

  for (const projection of ["2d_z", "iso_3d"] as const) {
    const plot = buildParetoPlotModel({
      points: pareto.points,
      activeBranchId: "v1",
      selectedPlanId: pareto.recommended_plan_id,
      projection,
      previewUnlock: unlocks.unlock_moves[0] ?? null,
    });

    assert.equal(plot.activeNodes.length, 5);
    // S1 has 0.0 h SLA delay across all 5 plans; Y-axis auto-switches to weighted transit hours
    assert.equal(plot.delayMetric, "weighted_transit");

    for (let i = 0; i < plot.activeNodes.length; i += 1) {
      const node = plot.activeNodes[i]!;
      assert.ok(
        Number.isFinite(node.x) && node.x >= 0 && node.x <= PARETO_SVG_WIDTH,
        `x out of bounds for ${projection}: ${node.x}`,
      );
      assert.ok(
        Number.isFinite(node.y) && node.y >= 0 && node.y <= PARETO_SVG_HEIGHT,
        `y out of bounds for ${projection}: ${node.y}`,
      );
      assert.ok(Number.isFinite(node.floorX) && Number.isFinite(node.floorY));
      if (i > 0) {
        assert.ok(
          node.effectiveCostEur >= plot.activeNodes[i - 1]!.effectiveCostEur,
          "active nodes must be sorted monotonically by cost",
        );
      }
    }

    assert.ok(plot.unlockPreview, "hovering FM unlock should project curve shift");
    assert.equal(plot.unlockPreview.netRoiEur, 64000);
    assert.ok(plot.unlockPreview.projectedCostEur < plot.activeNodes[0]!.effectiveCostEur);
  }
});

test("Unlock Move fork shifts Pareto curve downward against Ghost v1 without double-counting solver-absorbed waivers", () => {
  const events = loadS1Events();
  const pareto = events.find((ev) => ev.event === "pareto_ready");
  const unlocks = events.find((ev) => ev.event === "unlock_moves_ready");
  assert.ok(pareto && pareto.event === "pareto_ready");
  assert.ok(unlocks && unlocks.event === "unlock_moves_ready");

  const fmMove = unlocks.unlock_moves[0]!;
  assert.equal(fmMove.move_type, "INVOKE_FORCE_MAJEURE");
  assert.deepEqual(buildStructuredUnlockAction(fmMove), {
    move_type: "INVOKE_FORCE_MAJEURE",
    unlock_id: fmMove.waiver_id,
    clause_id: "11.3",
  });

  // Case A: Force Majeure legal relief shifts effective cost downward vs v1 ghost
  const shiftedPlot = buildParetoPlotModel({
    points: pareto.points,
    activeBranchId: "fork-2",
    selectedPlanId: pareto.recommended_plan_id,
    projection: "2d_z",
    ghostBranch: {
      branchId: "v1",
      points: pareto.points,
      selectedPlanId: pareto.recommended_plan_id,
      appliedReliefEur: 0,
    },
    appliedUnlock: fmMove,
  });

  assert.equal(shiftedPlot.appliedReliefEur, 64000);
  assert.ok(shiftedPlot.shiftDelta);
  assert.equal(Math.round(shiftedPlot.shiftDelta.deltaCostEur), -64000);
  assert.ok(
    shiftedPlot.shiftDelta.toX < shiftedPlot.shiftDelta.fromX,
    "cost relief must shift the frontier leftward on the Cost axis",
  );

  // Case B: Solver-absorbed Rail Waiver (solver total_cost_eur already dropped) -> 0 extra relief
  const railWaiver: UnlockMoveSummary = {
    waiver_id: "UNLOCK-RAIL-4.1",
    move_type: "APPLY_WAIVER",
    title: "Rail Min-Lot Waiver",
    mechanism: "RAIL_WAIVER",
    clause_id: "4.1",
    fee_eur: 4500,
    gross_savings_eur: 24500,
    net_roi_eur: 20000,
    roi_multiple: 4.4,
    baseline_cost_eur: 150000,
    counterfactual_cost_eur: 130000,
    telemetry_sha256: null,
    notice_deadline_hours: null,
  };
  const alreadyReducedPoints: ParetoPointSummary[] = [
    {
      plan_id: "p-waived",
      anchor: "MIN_COST",
      total_cost_eur: 130000,
      total_delay_hours: 4.5,
      total_scope3_tco2e: 31.0,
      vip_cliffs_triggered: [],
      status: "OPTIMAL",
    },
  ];
  assert.equal(
    resolveEffectiveBranchReliefEur(alreadyReducedPoints, railWaiver),
    0,
  );
});

test("rankUnlockMoves prioritizes IIS rescue moves, handles single-point frontiers, and builds verified quick chips", () => {
  const moves: UnlockMoveSummary[] = [
    {
      waiver_id: "w-low",
      move_type: "APPLY_WAIVER",
      title: "Low ROI waiver",
      mechanism: "RAIL_WAIVER",
      clause_id: "4.2",
      fee_eur: 3000,
      gross_savings_eur: 12000,
      net_roi_eur: 9000,
      roi_multiple: 3.0,
      telemetry_sha256: null,
      notice_deadline_hours: null,
    },
    {
      waiver_id: "w-rescue",
      move_type: "SPOT_CHARTER",
      title: "Spot charter IIS rescue",
      mechanism: "SPOT_CHARTER",
      clause_id: "8.2",
      fee_eur: 18000,
      gross_savings_eur: 18000,
      net_roi_eur: 0,
      roi_multiple: null,
      rescues_infeasible: true,
      telemetry_sha256: null,
      notice_deadline_hours: null,
    },
    {
      waiver_id: "w-fm",
      move_type: "INVOKE_FORCE_MAJEURE",
      title: "Force Majeure 11.3",
      mechanism: "FORCE_MAJEURE",
      clause_id: "11.3",
      fee_eur: 0,
      gross_savings_eur: 64000,
      net_roi_eur: 64000,
      roi_multiple: null,
      telemetry_sha256: "a".repeat(64),
      notice_deadline_hours: 12,
    },
  ];

  const ranked = rankUnlockMoves(moves);
  assert.deepEqual(
    ranked.map((r) => r.move.waiver_id),
    ["w-rescue", "w-fm", "w-low"],
  );
  assert.equal(ranked[0]!.roiLabel, "RESCUES IIS");
  assert.equal(ranked[1]!.roiLabel, "ZERO-FEE RELIEF");

  // Single-point frontier with non-zero SLA delay stays finite and uses sla_delay axis
  const singlePointPlot = buildParetoPlotModel({
    points: [
      {
        plan_id: "solo",
        anchor: "PROTECT_VIP",
        total_cost_eur: 145000,
        total_delay_hours: 6.0,
        total_scope3_tco2e: 42.5,
        vip_cliffs_triggered: ["CUST-IBERPLAST"],
        status: "OPTIMAL",
      },
    ],
    activeBranchId: "v1",
    selectedPlanId: "solo",
    projection: "2d_z",
  });
  assert.equal(singlePointPlot.delayMetric, "sla_delay");
  assert.equal(singlePointPlot.activeNodes.length, 1);
  assert.ok(Number.isFinite(singlePointPlot.activeNodes[0]!.x));
  assert.ok(Number.isFinite(singlePointPlot.activeNodes[0]!.y));

  const chips = getQuickTimeTravelChips("S1", [moves[2]!]);
  assert.ok(chips.some((c) => c.command === "No uses el almacén de Valencia"));
  assert.ok(chips.some((c) => c.command === "Activa fuerza mayor 11.3"));
});

test("selecting distinct Pareto points from S1 updates Deck.gl 2.5D map flows live", () => {
  const events = loadS1Events();
  const pareto = events.find((ev) => ev.event === "pareto_ready");
  assert.ok(pareto && pareto.event === "pareto_ready");

  const minCost = pareto.points.find((p) => p.anchor === "MIN_COST")!;
  const minDelay = pareto.points.find((p) => p.anchor === "MIN_DELAY")!;
  assert.ok(minCost && minDelay);

  const syntheticRoutes = [
    {
      route_id: "r-tar-val",
      source_node_id: "TERM-TAR",
      target_node_id: "HUB-VAL",
      corridor: "AP-7",
      distance_km: 315,
      duration_hours: 3.4,
      coordinates: [
        [1.24, 41.12],
        [-0.37, 39.47],
      ] as [number, number][],
    },
    {
      route_id: "r-pue-mad",
      source_node_id: "TERM-PUE",
      target_node_id: "HUB-MAD",
      corridor: "A-4",
      distance_km: 240,
      duration_hours: 2.7,
      coordinates: [
        [-4.11, 38.69],
        [-3.7, 40.42],
      ] as [number, number][],
    },
    {
      route_id: "r-tar-zar",
      source_node_id: "TERM-TAR",
      target_node_id: "HUB-ZAR",
      corridor: "AP-2",
      distance_km: 245,
      duration_hours: 2.7,
      coordinates: [
        [1.24, 41.12],
        [-0.88, 41.65],
      ] as [number, number][],
    },
  ];

  const telemetry = {
    osrm_routes: syntheticRoutes,
    sea_lanes: [],
    marine_weather: [],
    dgt_incidents: [],
    dgt_total_count: 0,
    dgt_force_majeure_count: 0,
    node_inventories: [],
    provenance: {
      mode: "snapshot" as const,
      osrm_sha256: "a".repeat(64),
      open_meteo_sha256: "b".repeat(64),
      dgt_sha256: "c".repeat(64),
      sea_lanes_sha256: "d".repeat(64),
    },
  };

  const sceneMinCost = prepareDeckScene({
    telemetry,
    selectedScenarioId: "S1",
    disruptedNodeId: "TERM-CAR",
    streamState: "interrupted",
    activeBranchId: "v1",
    activePlan: minCost,
    contradictions: [],
  });

  const sceneMinDelay = prepareDeckScene({
    telemetry,
    selectedScenarioId: "S1",
    disruptedNodeId: "TERM-CAR",
    streamState: "interrupted",
    activeBranchId: "v1",
    activePlan: minDelay,
    contradictions: [],
  });

  const railTripsMinCost = sceneMinCost.trips.filter((t) => t.mode === "RAIL").length;
  const railTripsMinDelay = sceneMinDelay.trips.filter((t) => t.mode === "RAIL").length;
  // MIN_COST uses ~28.5% rail while MIN_DELAY uses 0% rail (99% truck)
  assert.notEqual(
    JSON.stringify(sceneMinCost.trips.map((t) => [t.routeId, t.mode, t.tonnes])),
    JSON.stringify(sceneMinDelay.trips.map((t) => [t.routeId, t.mode, t.tonnes])),
  );
  assert.ok(railTripsMinCost >= railTripsMinDelay);
});
