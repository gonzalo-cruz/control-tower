import assert from "node:assert/strict";
import test from "node:test";

import {
  computeCascadeTelemetry,
  extractBannedNodeIds,
} from "@/lib/cascade-model";
import { buildDeckLayers } from "@/lib/deck-layers";
import {
  buildDashedPolylineSegments,
  prepareDeckScene,
} from "@/lib/deck-scene";
import type {
  BranchSnapshot,
  NetworkTelemetryResponse,
  ParetoPointSummary,
} from "@/types/control-tower";

const SHA = "b".repeat(64);

function makeTelemetry(): NetworkTelemetryResponse {
  return {
    osrm_routes: [
      {
        route_id: "ROUTE-PUE-VAL",
        source_node_id: "TERM-PUE",
        target_node_id: "HUB-VAL",
        corridor: "A-43/AP-7",
        distance_km: 412.8,
        duration_hours: 4.3,
        coordinates: [
          [-4.107, 38.687],
          [-2.12, 39.12],
          [-0.228, 39.654],
        ],
      },
      {
        route_id: "ROUTE-PUE-MAD",
        source_node_id: "TERM-PUE",
        target_node_id: "HUB-MAD",
        corridor: "A-41/A-4",
        distance_km: 247.0,
        duration_hours: 2.7,
        coordinates: [
          [-4.107, 38.687],
          [-3.85, 39.55],
          [-3.561, 40.423],
        ],
      },
      {
        route_id: "ROUTE-TAR-ZAR",
        source_node_id: "TERM-TAR",
        target_node_id: "HUB-ZAR",
        corridor: "AP-2/AP-68",
        distance_km: 233.5,
        duration_hours: 2.4,
        coordinates: [
          [1.245, 41.118],
          [0.22, 41.48],
          [-0.889, 41.648],
        ],
      },
    ],
    sea_lanes: [],
    marine_weather: [
      {
        node_id: "TERM-CAR",
        wave_height_m: 3.8,
        wind_gusts_kmh: 92.0,
        wind_speed_kmh: 54.0,
        temperature_c: 17.0,
        precipitation_mm: 12.0,
        storm_alert: true,
      },
    ],
    dgt_incidents: [],
    dgt_total_count: 0,
    dgt_force_majeure_count: 0,
    node_inventories: [
      {
        node_id: "TERM-CAR",
        total_tonnes: 391.9,
        capacity_tonnes: 500,
        by_sku_tonnes: { "HDPE-BLOW-10": 391.9 },
      },
      {
        node_id: "TERM-PUE",
        total_tonnes: 372.5,
        capacity_tonnes: 500,
        by_sku_tonnes: { "HDPE-BLOW-10": 372.5 },
      },
      {
        node_id: "HUB-VAL",
        total_tonnes: 137.58,
        capacity_tonnes: 360,
        by_sku_tonnes: { "HDPE-BLOW-10": 137.58 },
      },
      {
        node_id: "HUB-MAD",
        total_tonnes: 275.4,
        capacity_tonnes: 360,
        by_sku_tonnes: { "HDPE-BLOW-10": 275.4 },
      },
      {
        node_id: "HUB-ZAR",
        total_tonnes: 144.21,
        capacity_tonnes: 360,
        by_sku_tonnes: { "HDPE-BLOW-10": 144.21 },
      },
    ],
    thresholds: {
      wave_storm_m: 3.5,
      wave_swell_warn_m: 2.52,
      wind_gust_storm_kmh: 90.0,
    },
    provenance: {
      mode: "snapshot",
      osrm_sha256: SHA,
      open_meteo_sha256: SHA,
      dgt_sha256: SHA,
      sea_lanes_sha256: SHA,
    },
  };
}

function makeV1Plan(): ParetoPointSummary {
  return {
    plan_id: "INC-F1-01-p0-min_cost",
    anchor: "MIN_COST",
    total_cost_eur: 132_640,
    total_delay_hours: 0,
    total_scope3_tco2e: 36.8,
    vip_cliffs_triggered: [],
    status: "OPTIMAL",
    flows: [
      {
        edge_id: "EDGE-TERM-PUE-HUB-VAL-RAIL",
        source_node_id: "TERM-PUE",
        target_node_id: "HUB-VAL",
        mode: "RAIL",
        sku_id: "HDPE-BLOW-10",
        bucket_index: 2,
        arrival_bucket: 3,
        tonnes: 120,
        cost_eur: 4800,
        co2_t: 1.4,
      },
      {
        edge_id: "EDGE-TERM-PUE-HUB-MAD-RAIL",
        source_node_id: "TERM-PUE",
        target_node_id: "HUB-MAD",
        mode: "RAIL",
        sku_id: "HDPE-BLOW-10",
        bucket_index: 1,
        arrival_bucket: 2,
        tonnes: 150,
        cost_eur: 5200,
        co2_t: 1.6,
      },
      {
        edge_id: "EDGE-TERM-TAR-HUB-ZAR-RAIL",
        source_node_id: "TERM-TAR",
        target_node_id: "HUB-ZAR",
        mode: "RAIL",
        sku_id: "HDPE-BLOW-10",
        bucket_index: 0,
        arrival_bucket: 1,
        tonnes: 95,
        cost_eur: 3100,
        co2_t: 0.9,
      },
    ],
    inventory_trajectory: Array.from({ length: 12 }, (_, b) => ({
      node_id: "HUB-VAL",
      sku_id: "HDPE-BLOW-10",
      bucket_index: b,
      ending_tonnes: b === 3 ? 220.2 : Math.max(40, 180 - b * 10),
    })),
  };
}

test("Sin Acción S1 drains HUB-VAL to 0 t cliff at T+18h and triggers VIP cliff at T+36h", () => {
  const telemetry = makeTelemetry();

  const t0 = computeCascadeTelemetry({
    mode: "no_action",
    bucketIndex: 0,
    scenarioId: "S1",
    disruptedNodeId: "TERM-CAR",
    telemetry,
    branches: {},
  });
  assert.equal(t0.watchHubId, "HUB-VAL");
  assert.ok(t0.watchHubCurrent.tonnes > 130);
  assert.equal(t0.depletionCliffBucketIndex, 3);
  assert.equal(t0.cliffsTriggeredCount, 0);

  const t18 = computeCascadeTelemetry({
    mode: "no_action",
    bucketIndex: 3,
    scenarioId: "S1",
    disruptedNodeId: "TERM-CAR",
    telemetry,
    branches: {},
  });
  assert.equal(t18.bucketHours, 18);
  assert.equal(t18.watchHubCurrent.tonnes, 0);
  assert.equal(t18.watchHubCurrent.isDepleted, true);
  assert.ok(t18.alerts.some((a) => a.label.includes("HUB-VAL DEPLETED @ T+18h")));

  const t36 = computeCascadeTelemetry({
    mode: "no_action",
    bucketIndex: 6,
    scenarioId: "S1",
    disruptedNodeId: "TERM-CAR",
    telemetry,
    branches: {},
  });
  const t30 = computeCascadeTelemetry({
    mode: "no_action",
    bucketIndex: 5,
    scenarioId: "S1",
    disruptedNodeId: "TERM-CAR",
    telemetry,
    branches: {},
  });
  assert.equal(t36.cliffsTriggeredCount, 1);
  assert.ok(
    t36.currentBleedEur - t30.currentBleedEur >= 85_000,
    "T+36h step must capture the €85,000 VIP furnace-restart cliff",
  );
  assert.equal(t36.horizonTotalEur, 184_200);

  // Scene emits crimson cliff beacon around HUB-VAL at T+18h
  const sceneT18 = prepareDeckScene({
    telemetry,
    selectedScenarioId: "S1",
    disruptedNodeId: "TERM-CAR",
    streamState: "idle",
    activeBranchId: "v1",
    activePlan: null,
    contradictions: [],
    activeBucketIndex: 3,
    cascadeMode: "no_action",
  });
  const valCol = sceneT18.columns.find((c) => c.nodeId === "HUB-VAL");
  assert.ok(valCol);
  assert.equal(valCol.depleted, true);
  assert.equal(valCol.tonnes, 0);
  assert.ok(
    sceneT18.cliffBeacons.some((b) => b.nodeId === "HUB-VAL" && b.kind === "depleted"),
  );
});

test("Counterfactual Spatial Diff renders dashed silver Ghost v1 trails underneath live fork-1 corridors", () => {
  const telemetry = makeTelemetry();
  const v1Plan = makeV1Plan();

  assert.deepEqual(
    extractBannedNodeIds(["OP-BAN-NODE-HUB-VAL"]),
    ["HUB-VAL"],
  );
  assert.deepEqual(
    extractBannedNodeIds([], "No uses el almacén de Valencia"),
    ["HUB-VAL"],
  );

  // Dashed polyline generator splits an OSRM polyline into discrete silver segments
  const dashes = buildDashedPolylineSegments(telemetry.osrm_routes[0]!.coordinates);
  assert.ok(dashes.length >= 4);
  assert.ok(dashes.every((seg) => seg.length >= 2));

  // Case: S1 fork-1 banning HUB-VAL (even when backend reports INFEASIBLE plans:[])
  const fork1Scene = prepareDeckScene({
    telemetry,
    selectedScenarioId: "S1",
    disruptedNodeId: "TERM-CAR",
    streamState: "interrupted",
    activeBranchId: "fork-1",
    activePlan: null,
    contradictions: [],
    activeBucketIndex: 3,
    cascadeMode: "fork-1",
    v1BaselinePlan: v1Plan,
    bannedNodeIds: ["HUB-VAL"],
  });

  // Ghost v1 silver trails exist, and Valencia corridor is flagged removedInFork
  assert.ok(fork1Scene.ghostTrails.length > 0);
  assert.ok(
    fork1Scene.ghostTrails.some(
      (g) => g.routeId === "ROUTE-PUE-VAL" && g.removedInFork,
    ),
  );

  // Live fork-1 convoys suppress Valencia completely while keeping inland bypasses alive
  assert.ok(fork1Scene.trips.every((t) => t.targetNodeId !== "HUB-VAL" && t.sourceNodeId !== "HUB-VAL"));
  assert.ok(fork1Scene.trips.some((t) => t.routeId === "ROUTE-PUE-MAD" && t.isForked));
  assert.ok(fork1Scene.trips.some((t) => t.routeId === "ROUTE-TAR-ZAR" && t.isForked));

  // HUB-VAL column drops to BYPASSED pedestal + emits banned beacon
  const valCol = fork1Scene.columns.find((c) => c.nodeId === "HUB-VAL");
  assert.ok(valCol);
  assert.equal(valCol.banned, true);
  assert.equal(valCol.sourceLabel, "BYPASSED");
  assert.ok(
    fork1Scene.cliffBeacons.some((b) => b.nodeId === "HUB-VAL" && b.kind === "banned"),
  );

  // Layer ordering places Ghost v1 silver trails strictly BEFORE (underneath) live fork-1 trips
  const layers = buildDeckLayers(
    fork1Scene,
    { trips: true, arcs: true, columns: true, dgt: true, ghostDiff: true },
    24,
    () => undefined,
  );
  const layerIds = layers.map((l) => l.id);
  const ghostIdx = layerIds.indexOf("ct-deck-ghost-v1-trails");
  const tripsIdx = layerIds.indexOf("ct-deck-osrm-trips");
  assert.ok(ghostIdx >= 0, "Ghost v1 trails layer must be present");
  assert.ok(tripsIdx > ghostIdx, "Live fork-N trips must render ON TOP of Ghost v1 trails");
  assert.ok(layerIds.includes("ct-deck-cliff-rings"), "Banned/cliff ring layer must be present");
});

test("Multi-branch Bleed HUD deltas compare v1 and fork-2 Force Majeure savings accurately", () => {
  const telemetry = makeTelemetry();
  const v1Plan = makeV1Plan();

  const branches: Record<string, BranchSnapshot> = {
    v1: {
      branchId: "v1",
      parentBranchId: null,
      label: "v1 · Baseline MILP",
      branchKind: "baseline",
      status: "OPTIMAL",
      paretoPoints: [v1Plan],
      selectedPlanId: v1Plan.plan_id,
      exposureEur: 132_640,
      appliedWaiverSavingsEur: 0,
      appliedConstraintIds: [],
      appliedWaiverIds: [],
      bannedNodeIds: [],
      infeasibleReason: null,
      unlockMoves: [],
      latencyMs: null,
      recomputedEvidenceCalls: 0,
    },
    "fork-2": {
      branchId: "fork-2",
      parentBranchId: "v1",
      label: "fork-2 · Clause 11.3 Unlock",
      branchKind: "unlock_move",
      status: "OPTIMAL",
      paretoPoints: [v1Plan],
      selectedPlanId: v1Plan.plan_id,
      exposureEur: 132_640,
      appliedWaiverSavingsEur: 64_000,
      appliedConstraintIds: [],
      appliedWaiverIds: ["UNLOCK-INC-F1-01-FM-11.3-CUST-IBERPLAST"],
      bannedNodeIds: [],
      infeasibleReason: null,
      unlockMoves: [],
      latencyMs: 142,
      recomputedEvidenceCalls: 0,
    },
  };

  const v1Hud = computeCascadeTelemetry({
    mode: "v1",
    bucketIndex: 3,
    scenarioId: "S1",
    disruptedNodeId: "TERM-CAR",
    telemetry,
    branches,
  });
  assert.equal(v1Hud.watchHubCurrent.tonnes, 220.2);
  assert.equal(v1Hud.horizonTotalEur, 132_640);
  assert.equal(v1Hud.deltaVsNoActionEur, -51_560);

  const fork2Hud = computeCascadeTelemetry({
    mode: "fork-2",
    bucketIndex: 11,
    scenarioId: "S1",
    disruptedNodeId: "TERM-CAR",
    telemetry,
    branches,
  });
  assert.equal(fork2Hud.horizonTotalEur, 68_640);
  assert.equal(fork2Hud.deltaVsV1Eur, -64_000);
  assert.equal(fork2Hud.latencyMs, 142);
  assert.equal(fork2Hud.recomputedEvidenceCalls, 0);
});
