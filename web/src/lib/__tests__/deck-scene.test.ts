import assert from "node:assert/strict";
import test from "node:test";

import { buildDeckLayers } from "@/lib/deck-layers";
import { prepareDeckScene, TRIP_LOOP_LENGTH } from "@/lib/deck-scene";
import type {
  ContradictionRecord,
  NetworkTelemetryResponse,
  ParetoPointSummary,
} from "@/types/control-tower";

const SHA = "a".repeat(64);

function makeTelemetry(): NetworkTelemetryResponse {
  return {
    osrm_routes: [
      {
        route_id: "ROUTE-CAR-VAL",
        source_node_id: "TERM-CAR",
        target_node_id: "HUB-VAL",
        corridor: "A-30/AP-7",
        distance_km: 307.8,
        duration_hours: 3.4,
        coordinates: [
          [-0.986, 37.605],
          [-0.6, 38.6],
          [-0.228, 39.654],
        ],
      },
      {
        route_id: "ROUTE-PUE-MAD",
        source_node_id: "TERM-PUE",
        target_node_id: "HUB-MAD",
        corridor: "A-4",
        distance_km: 245.0,
        duration_hours: 2.7,
        coordinates: [
          [-4.107, 38.687],
          [-3.85, 39.55],
          [-3.561, 40.423],
        ],
      },
      {
        route_id: "ROUTE-DEGENERATE",
        source_node_id: "HUB-MAD",
        target_node_id: "HUB-ZAR",
        corridor: "A-2",
        distance_km: 310.0,
        duration_hours: 3.1,
        coordinates: [[-3.561, 40.423]],
      },
    ],
    sea_lanes: [],
    marine_weather: [
      {
        node_id: "TERM-CAR",
        wave_height_m: 1.4,
        wind_gusts_kmh: 35.0,
        wind_speed_kmh: 22.0,
        temperature_c: 18.0,
        precipitation_mm: 0.0,
        storm_alert: false,
      },
      {
        node_id: "TERM-BIL",
        wave_height_m: 3.1,
        wind_gusts_kmh: 20.0,
        wind_speed_kmh: 12.0,
        temperature_c: 14.0,
        precipitation_mm: 0.0,
        storm_alert: false,
      },
    ],
    dgt_incidents: [
      // Close to HUB-MAD (filtered out so node label stays legible)
      {
        incident_id: "DGT-TOO-CLOSE-NODE",
        road_name: "M-40",
        corridor_id: "A-4",
        latitude: 40.43,
        longitude: -3.56,
        province: "Madrid",
        municipality: "Madrid",
        cause_type: "obstruction",
        alert_level: "NEGRO",
        is_closure: true,
        is_full_closure: true,
        force_majeure_eligible: true,
        telemetry_sha256: SHA,
      },
      // Valid corridor Force-Majeure closure on AP-7
      {
        incident_id: "DGT-AP7-FM",
        road_name: "AP-7",
        corridor_id: "AP-7",
        latitude: 38.45,
        longitude: -0.45,
        province: "Alicante",
        municipality: "Elche",
        cause_type: "environmentalObstruction",
        alert_level: "NEGRO",
        is_closure: true,
        is_full_closure: true,
        force_majeure_eligible: true,
        telemetry_sha256: SHA,
      },
      // Duplicate within ~10 km of DGT-AP7-FM (thinned out)
      {
        incident_id: "DGT-AP7-DUP",
        road_name: "AP-7",
        corridor_id: "AP-7",
        latitude: 38.47,
        longitude: -0.44,
        province: "Alicante",
        municipality: "Elche",
        cause_type: "roadMaintenance",
        alert_level: "AMARILLO",
        is_closure: false,
        is_full_closure: false,
        force_majeure_eligible: false,
        telemetry_sha256: SHA,
      },
    ],
    dgt_total_count: 3,
    dgt_force_majeure_count: 2,
    node_inventories: [
      {
        node_id: "TERM-CAR",
        total_tonnes: 400,
        capacity_tonnes: 500,
        by_sku_tonnes: { "HDPE-BLOW-10": 400 },
      },
      {
        node_id: "TERM-PUE",
        total_tonnes: 350,
        capacity_tonnes: 500,
        by_sku_tonnes: { "HDPE-BLOW-10": 350 },
      },
      {
        node_id: "HUB-VAL",
        total_tonnes: 144,
        capacity_tonnes: 360,
        by_sku_tonnes: { "HDPE-BLOW-10": 144 },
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

test("prepareDeckScene skips degenerate routes, thins DGT clusters, and honors server thresholds", () => {
  const scene = prepareDeckScene({
    telemetry: makeTelemetry(),
    selectedScenarioId: "S5",
    disruptedNodeId: "TERM-BIL",
    streamState: "idle",
    activeBranchId: "v1",
    activePlan: null,
    contradictions: [],
  });

  // Degenerate 1-coord route skipped; 2 valid OSRM tracks remain
  assert.equal(scene.tracks.length, 2);
  assert.ok(scene.trips.length > 0);
  assert.ok(
    scene.trips.every(
      (trip) =>
        trip.timestamps.length === trip.path.length &&
        trip.timestamps[0]! <= TRIP_LOOP_LENGTH + 40,
    ),
  );

  // Atlantic arcs see 3.1m wave >= server wave_swell_warn_m (2.52m), not fractured
  assert.equal(scene.stormFracturedCount, 0);
  const atlantic = scene.seaArcs.filter((arc) => arc.basin === "ATLANTIC");
  assert.equal(atlantic.length, 2);
  assert.ok(atlantic.every((arc) => arc.elevatedSwell && !arc.fractured));

  // DGT thinning removes both node-colliding and clustered duplicate pin
  assert.equal(scene.dgtPins.length, 1);
  assert.equal(scene.dgtPins[0]!.pin.incident_id, "DGT-AP7-FM");

  // Columns use server capacity_tonnes (no hardcoded duplication)
  assert.equal(scene.columns.length, 3);
  const val = scene.columns.find((col) => col.nodeId === "HUB-VAL");
  assert.ok(val);
  assert.equal(val.capacityTonnes, 360);
  assert.equal(val.sourceLabel, "ERP baseline");
});

test("prepareDeckScene reacts to SSE pareto_ready, Force Majeure storm fracture, and Time-Travel forks", () => {
  const solvedPlan: ParetoPointSummary = {
    plan_id: "INC-F1-01-p0",
    anchor: "MIN_COST",
    total_cost_eur: 132640,
    total_delay_hours: 0,
    total_scope3_tco2e: 36.8,
    vip_cliffs_triggered: [],
    status: "OPTIMAL",
    flows: [
      {
        edge_id: "EDGE-TERM-PUE-HUB-MAD-RAIL",
        source_node_id: "TERM-PUE",
        target_node_id: "HUB-MAD",
        mode: "RAIL",
        sku_id: "HDPE-BLOW-10",
        bucket_index: 1,
        arrival_bucket: 2,
        tonnes: 180,
        cost_eur: 5400,
        co2_t: 1.2,
      },
    ],
    inventory_trajectory: [
      { node_id: "TERM-CAR", sku_id: "HDPE-BLOW-10", bucket_index: 3, ending_tonnes: 40 },
      { node_id: "TERM-PUE", sku_id: "HDPE-BLOW-10", bucket_index: 3, ending_tonnes: 290 },
      { node_id: "HUB-VAL", sku_id: "HDPE-BLOW-10", bucket_index: 3, ending_tonnes: 65 },
    ],
  };

  const fmContradiction: ContradictionRecord = {
    contradiction_id: "CONTRA-INC-F1-01-FM-11.3",
    severity: "CONTRADICTION_CRITICAL",
    trap_class: "FORCE_MAJEURE",
    erp_table: "erp.orders",
    erp_row_pk: "ORD-1",
    erp_value: "NO_EXEMPTION",
    contract_value: "FM_11.3",
    financial_delta_eur: 64000,
    citation: {
      pdf_id: "CTR-1",
      page_number: 2,
      clause_id: "11.3",
      bbox: [0.1, 0.2, 0.8, 0.3],
      verbatim_quote: "Force Majeure marine storm >= 3.5m",
    },
  };

  const scene = prepareDeckScene({
    telemetry: makeTelemetry(),
    selectedScenarioId: "S1",
    disruptedNodeId: "TERM-CAR",
    streamState: "interrupted",
    activeBranchId: "fork-1",
    activePlan: solvedPlan,
    contradictions: [fmContradiction],
  });

  // Zero-flow disrupted ROUTE-CAR-VAL convoys suppressed; active ROUTE-PUE-MAD convoys marked RAIL + forked
  assert.ok(scene.trips.every((t) => t.routeId === "ROUTE-PUE-MAD"));
  assert.ok(scene.trips.every((t) => t.mode === "RAIL" && t.isForked && t.isActiveFlow));

  // Mediterranean cabotage arcs fractured (2 arcs -> 6 fractured segments)
  assert.equal(scene.stormFracturedCount, 2);
  assert.ok(scene.seaArcs.filter((a) => a.fractured).length === 6);

  // Inventory columns switch to MILP trajectory at T+18h
  const carCol = scene.columns.find((c) => c.nodeId === "TERM-CAR");
  assert.ok(carCol);
  assert.equal(carCol.sourceLabel, "MILP");
  assert.equal(carCol.tonnes, 40);
  assert.equal(carCol.bucketHours, 18);

  // DGT Force Majeure pin on S1 corridor AP-7 enters pulse ring set
  assert.equal(scene.dgtPulsePins.length, 1);

  // buildDeckLayers honors visibility toggles cleanly
  const allLayers = buildDeckLayers(
    scene,
    { trips: true, arcs: true, columns: true, dgt: true },
    42,
    () => undefined,
  );
  assert.deepEqual(
    allLayers.map((layer) => layer.id),
    [
      "ct-deck-osrm-tracks",
      "ct-deck-osrm-trips",
      "ct-deck-sea-cabotage-arcs",
      "ct-deck-inventory-columns",
      "ct-deck-dgt-pulse-rings",
      "ct-deck-dgt-pins",
    ],
  );

  const arcsOnly = buildDeckLayers(
    scene,
    { trips: false, arcs: true, columns: false, dgt: false },
    42,
    () => undefined,
  );
  assert.deepEqual(
    arcsOnly.map((layer) => layer.id),
    ["ct-deck-sea-cabotage-arcs"],
  );
});
