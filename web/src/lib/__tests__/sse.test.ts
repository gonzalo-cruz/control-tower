import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";

import { decodeControlTowerEvent, parseSseFrame } from "@/lib/sse";
import type { ControlTowerSseEvent } from "@/types/control-tower";

const S1_REPLAY_PATH = path.resolve(
  process.cwd(),
  "..",
  "data",
  "replays",
  "s1.jsonl",
);

test("parseSseFrame decodes standard SSE frames with id, event and multi-line data", () => {
  const frame = parseSseFrame(
    [
      ": keepalive",
      "id: stream-1:4",
      "event: node_started",
      'data: {"incident_id":"INC-F1-01",',
      'data: "branch_id":"v1","node":"optimizer"}',
    ].join("\n"),
  );
  assert.ok(frame);
  assert.equal(frame.id, "stream-1:4");
  assert.equal(frame.eventName, "node_started");

  const decoded = decodeControlTowerEvent(frame);
  assert.ok(decoded);
  assert.equal(decoded.event, "node_started");
  if (decoded.event === "node_started") {
    assert.equal(decoded.node, "optimizer_node");
  }
});

test("decodeControlTowerEvent decodes every recorded S1 backend SSE frame without contract drift", () => {
  const lines = fs
    .readFileSync(S1_REPLAY_PATH, "utf-8")
    .split(/\r?\n/)
    .filter((line) => line.trim().length > 0);

  const decodedEvents: ControlTowerSseEvent[] = [];
  for (const line of lines) {
    const parsed = JSON.parse(line) as {
      kind?: string;
      event?: string;
      data?: Record<string, unknown>;
    };
    if (parsed.kind !== "sse_event" || !parsed.event || !parsed.data) {
      continue;
    }
    const rawFrame = `event: ${parsed.event}\ndata: ${JSON.stringify(parsed.data)}`;
    const frame = parseSseFrame(rawFrame);
    assert.ok(frame, `expected valid SSE frame for ${parsed.event}`);
    const ev = decodeControlTowerEvent(frame);
    assert.ok(ev, `expected decoded event for ${parsed.event}`);
    decodedEvents.push(ev);
  }

  assert.ok(decodedEvents.length >= 30);

  const completedNodes = new Set(
    decodedEvents
      .filter((ev) => ev.event === "node_completed")
      .map((ev) => ev.node),
  );
  assert.ok(completedNodes.has("intake_node"));
  assert.ok(completedNodes.has("optimizer_node"));
  assert.ok(completedNodes.has("waiver_arbitrage_node"));
  assert.ok(completedNodes.has("hitl_approval"));

  const pareto = decodedEvents.find((ev) => ev.event === "pareto_ready");
  assert.ok(pareto && pareto.event === "pareto_ready");
  assert.equal(pareto.points.length, 5);
  assert.ok(Array.isArray(pareto.points[0]!.vip_cliffs_triggered));
  assert.ok(typeof pareto.points[0]!.weighted_transit_hours === "number");
  assert.ok(typeof pareto.points[0]!.rail_share_pct === "number");
  assert.ok((pareto.sensitivity?.binding_bottlenecks.length ?? 0) > 0);
  assert.ok((pareto.points[0]!.flows?.length ?? 0) > 100);
  assert.ok((pareto.points[0]!.inventory_trajectory?.length ?? 0) > 100);
  assert.ok(typeof pareto.exposure_at_risk_eur === "number" && pareto.exposure_at_risk_eur > 0);

  const contradiction = decodedEvents.find(
    (ev) => ev.event === "contradiction_detected",
  );
  assert.ok(contradiction && contradiction.event === "contradiction_detected");
  assert.equal(contradiction.contradiction.citation.bbox.length, 4);
  assert.ok(contradiction.contradiction.citation.pdf_id.length > 0);

  const unlocks = decodedEvents.find((ev) => ev.event === "unlock_moves_ready");
  assert.ok(unlocks && unlocks.event === "unlock_moves_ready");
  assert.equal(unlocks.unlock_moves.length, 1);
  assert.equal(unlocks.unlock_moves[0]!.move_type, "INVOKE_FORCE_MAJEURE");
  assert.ok(unlocks.unlock_moves[0]!.net_roi_eur > 0);
  assert.ok(unlocks.unlock_moves[0]!.citation?.pdf_id.length);

  const hitl = decodedEvents.find((ev) => ev.event === "interrupt_waiting");
  assert.ok(hitl && hitl.event === "interrupt_waiting");
  assert.ok(hitl.idempotency_key.length > 0);
});

test("decodeControlTowerEvent preserves non-empty vip_cliffs_triggered string arrays and handles malformed JSON", () => {
  const paretoPayload = {
    incident_id: "INC-F1-01",
    branch_id: "fork-1",
    timestamp: "2026-12-20T12:00:00Z",
    selected_plan_id: "p1",
    pareto_frontier: {
      status: "OPTIMAL",
      plans: [
        {
          plan_id: "p1",
          anchor: "MIN_COST",
          status: "OPTIMAL",
          metrics: {
            total_cost_eur: 217000,
            total_delay_hours: 30,
            scope3_tco2e: 41.2,
            vip_cliffs_triggered: ["CUST-IBERPLAST", "CUST-TECNOPACK"],
          },
          flows: [],
          inventory_trajectory: [],
        },
      ],
    },
  };

  const decoded = decodeControlTowerEvent({
    eventName: "pareto_ready",
    id: null,
    retryMs: null,
    data: JSON.stringify(paretoPayload),
  });
  assert.ok(decoded && decoded.event === "pareto_ready");
  assert.deepEqual(decoded.points[0]!.vip_cliffs_triggered, [
    "CUST-IBERPLAST",
    "CUST-TECNOPACK",
  ]);

  const broken = decodeControlTowerEvent({
    eventName: "pareto_ready",
    id: null,
    retryMs: null,
    data: "{not-json",
  });
  assert.ok(broken && broken.event === "error");
  assert.equal(broken.code, "SSE_MALFORMED_JSON");
  assert.equal(broken.recoverable, true);
});
