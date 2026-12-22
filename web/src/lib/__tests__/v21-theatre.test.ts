import assert from "node:assert/strict";
import test from "node:test";

import { buildDeckLayers } from "@/lib/deck-layers";
import { prepareDeckScene } from "@/lib/deck-scene";
import { createInitialGraphStore } from "@/lib/graph-state";
import { IBERIAN_NODES } from "@/lib/map-theme";
import { FALLBACK_SEA_LANES } from "@/lib/sea-lanes-fallback";
import {
  buildCompare2x2Quadrants,
  buildCrisisPermalinkQuery,
  buildDeterministicFallbackSimEvents,
  buildFallbackCopilotAnswer,
  buildFallbackNodeAuditResponse,
  buildRecommendationFromSimEvent,
  buildRoleSubgraphNarration,
  findCrossedSimEvent,
  parseCrisisPermalink,
  projectSimEventsToTimeline,
} from "@/lib/v21-theatre";
import { HEADLINE_SCENARIOS } from "@/types/control-tower";

test("18-hub ES+PT topology & 19 cached GeoJSON sea-lanes emit maritime convoys, port queues, storm overlay & TTB labels", () => {
  assert.equal(IBERIAN_NODES.length, 18);
  assert.ok(IBERIAN_NODES.some((n) => n.id === "TERM-SIN" && n.country === "PT"));
  assert.ok(IBERIAN_NODES.some((n) => n.id === "HUB-LIS" && n.country === "PT"));
  assert.ok(IBERIAN_NODES.some((n) => n.id === "TERM-ALG" && n.country === "ES"));
  assert.equal(FALLBACK_SEA_LANES.length, 19);

  const simEvents = buildDeterministicFallbackSimEvents(202701, "S1");
  const scene = prepareDeckScene({
    telemetry: {
      osrm_routes: [],
      sea_lanes: [...FALLBACK_SEA_LANES],
      marine_weather: [
        {
          node_id: "TERM-CAR",
          wave_height_m: 4.1,
          wind_gusts_kmh: 95,
          wind_speed_kmh: 58,
          temperature_c: 16,
          precipitation_mm: 14,
          storm_alert: true,
        },
        {
          node_id: "TERM-SIN",
          wave_height_m: 3.0,
          wind_gusts_kmh: 60,
          wind_speed_kmh: 35,
          temperature_c: 15,
          precipitation_mm: 2,
          storm_alert: false,
        },
      ],
      dgt_incidents: [],
      dgt_total_count: 0,
      dgt_force_majeure_count: 0,
      node_inventories: [
        { node_id: "TERM-CAR", total_tonnes: 390, capacity_tonnes: 500, by_sku_tonnes: {} },
        { node_id: "HUB-VAL", total_tonnes: 138, capacity_tonnes: 360, by_sku_tonnes: {} },
        { node_id: "TERM-SIN", total_tonnes: 410, capacity_tonnes: 500, by_sku_tonnes: {} },
        { node_id: "HUB-LIS", total_tonnes: 220, capacity_tonnes: 360, by_sku_tonnes: {} },
      ],
      thresholds: {
        wave_storm_m: 3.5,
        wave_swell_warn_m: 2.52,
        wind_gust_storm_kmh: 90,
      },
      provenance: {
        mode: "snapshot",
        osrm_sha256: "a".repeat(64),
        open_meteo_sha256: "a".repeat(64),
        dgt_sha256: "a".repeat(64),
        sea_lanes_sha256: "b".repeat(64),
      },
    },
    selectedScenarioId: "S1",
    disruptedNodeId: "TERM-CAR",
    streamState: "idle",
    activeBranchId: "v1",
    activePlan: null,
    contradictions: [],
    activeBucketIndex: 2,
    cascadeMode: "no_action",
    activeSimEvents: simEvents.slice(0, 2),
    spotlightNodeId: "TERM-SIN",
  });

  assert.equal(scene.seaLaneTracks.length, 19);
  assert.ok(scene.seaLaneTrips.length >= 19);
  assert.ok(scene.portQueues.length >= 10);
  assert.ok(scene.stormCells.some((c) => c.nodeId === "TERM-CAR" && c.isStorm));
  assert.ok(scene.hubLabels.some((l) => l.nodeId === "HUB-VAL" && l.text.includes("TTB")));
  assert.ok(scene.cliffBeacons.some((b) => b.kind === "sim_event" && b.nodeId === "TERM-SIN"));

  const layers = buildDeckLayers(
    scene,
    {
      trips: true,
      seaLanes: true,
      portQueues: true,
      stormOverlay: true,
      hubLabels: true,
      arcs: false,
      columns: true,
      dgt: true,
    },
    24,
    () => undefined,
  );
  const ids = layers.map((l) => l.id);
  assert.ok(ids.includes("ct-deck-storm-overlay"));
  assert.ok(ids.includes("ct-deck-sea-lane-tracks"));
  assert.ok(ids.includes("ct-deck-sea-lane-trips"));
  assert.ok(ids.includes("ct-deck-port-queues"));
  assert.ok(ids.includes("ct-deck-hub-ttb-labels"));
});

test("Crisis Mode permalink, 72h POST /sim/events projection, crossing alert & Recommendation Card synthesis", () => {
  const query = buildCrisisPermalinkQuery({
    seed: 904211,
    scenarioId: "S2",
    bucketIndex: 3,
    speed: 0.5,
    crisis: true,
    compareOpen: true,
    autoPause: true,
    tab: "copilot",
  });
  const parsed = parseCrisisPermalink(new URLSearchParams(query));
  assert.equal(parsed.crisis, true);
  assert.equal(parsed.seed, 904211);
  assert.equal(parsed.scenarioId, "S2");
  assert.equal(parsed.bucketIndex, 3);
  assert.equal(parsed.speed, 0.5);
  assert.equal(parsed.compareOpen, true);
  assert.equal(parsed.autoPause, true);

  const rawEvents = buildDeterministicFallbackSimEvents(202701, "S1");
  assert.equal(rawEvents.length, 10);
  const timeline = projectSimEventsToTimeline(rawEvents, 72);
  assert.equal(timeline.length, 10);
  assert.ok(timeline.every((t) => t.offsetHours >= 0 && t.offsetHours <= 72));
  assert.ok(timeline.every((t) => t.bucketIndex >= 0 && t.bucketIndex <= 11));

  const firstBucket = timeline[0]!.bucketIndex;
  const crossed = findCrossedSimEvent({
    timeline,
    previousBucket: 0,
    nextBucket: Math.max(1, firstBucket),
    triggeredEventIds: new Set(),
  });
  assert.ok(crossed);

  const rec = buildRecommendationFromSimEvent({
    item: crossed,
    scenario: HEADLINE_SCENARIOS[0]!,
    threadId: "thread-INC-F1-01",
  });
  assert.equal(rec.status, "pending");
  assert.ok(rec.card.net_roi_eur > 0);
  assert.equal(rec.card.trigger.entity_id, crossed.primaryNodeId);
});

test("2x2 Ghost-vs-Fork matrix, role/subgraph narrator, replay audit & read-only Ops Copilot SQL guard", () => {
  const quadrants = buildCompare2x2Quadrants({
    activeMode: "no_action",
    bucketIndex: 3,
    scenarioId: "S1",
    disruptedNodeId: "TERM-CAR",
    telemetry: null,
    branches: {},
    selectedPlanByBranch: {},
  });
  assert.equal(quadrants.length, 4);
  assert.deepEqual(
    quadrants.map((q) => q.mode),
    ["no_action", "v1", "fork-1", "fork-2"],
  );
  assert.equal(quadrants[0]!.computed, true);
  assert.equal(quadrants[1]!.computed, false);

  const store = createInitialGraphStore("INC-F1-01");
  store.branches["v1"]!.nodes.intake.status = "completed";
  store.branches["v1"]!.nodes.intake.durationMs = 14;
  const narration = buildRoleSubgraphNarration(store.branches["v1"]!);
  assert.equal(narration.length, 11);
  assert.ok(narration.some((n) => n.subgraph === "SG-1 · Evidence"));
  assert.ok(narration.some((n) => n.subgraph === "SG-4 · Execution"));

  const audit = buildFallbackNodeAuditResponse(store, "v1");
  assert.equal(audit.count, 1);
  assert.equal(audit.runs[0]!.node_name, "intake");
  assert.equal(audit.runs[0]!.prompt_hash.length, 64);

  const blocked = buildFallbackCopilotAnswer({
    question: "DELETE FROM erp.orders WHERE id = 1",
    scenario: HEADLINE_SCENARIOS[0]!,
    activeBranchId: "v1",
    branches: {},
    contradictions: [],
    feeds: [],
    simEventsCount: 10,
    seed: 202701,
  });
  assert.equal(blocked.read_only, true);
  assert.equal(blocked.tool_calls[0]!.ok, false);
  assert.match(blocked.answer, /read-only/i);
});
