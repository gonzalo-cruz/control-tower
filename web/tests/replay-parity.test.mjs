import assert from "node:assert/strict";
import fs from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import vm from "node:vm";
import ts from "typescript";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const WEB_ROOT = path.resolve(__dirname, "..");
const REPO_ROOT = path.resolve(WEB_ROOT, "..");
const REPLAY_DIR = path.join(REPO_ROOT, "data", "replays");
const require = createRequire(import.meta.url);

function loadTsModule(relPath, cache = new Map()) {
  const absPath = path.resolve(WEB_ROOT, relPath);
  if (cache.has(absPath)) {
    return cache.get(absPath).exports;
  }
  const source = fs.readFileSync(absPath, "utf8");
  const { outputText } = ts.transpileModule(source, {
    fileName: absPath,
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
      esModuleInterop: true,
      strict: true,
    },
  });
  const mod = { exports: {} };
  cache.set(absPath, mod);

  const localRequire = (specifier) => {
    if (specifier.startsWith("@/")) {
      const mapped = path.join("src", `${specifier.slice(2)}.ts`);
      return loadTsModule(mapped, cache);
    }
    if (specifier.startsWith(".")) {
      const base = path.resolve(path.dirname(absPath), specifier);
      return loadTsModule(path.relative(WEB_ROOT, `${base}.ts`), cache);
    }
    return require(specifier);
  };

  const fn = vm.runInThisContext(
    `(function(exports, require, module, __filename, __dirname) { ${outputText}\n})`,
    { filename: absPath },
  );
  fn(mod.exports, localRequire, mod, absPath, path.dirname(absPath));
  return mod.exports;
}

const sseMod = loadTsModule("src/lib/sse.ts");
const stateMod = loadTsModule("src/lib/graph-state.ts");
const cascadeMod = loadTsModule("src/lib/cascade-model.ts");
const deckMod = loadTsModule("src/lib/deck-scene.ts");
const paretoMod = loadTsModule("src/lib/pareto-chart.ts");
const forensicsMod = loadTsModule("src/lib/forensics.ts");

const TRACE_CASES = [
  { code: "S1", file: "s1.jsonl", incidentId: "INC-F1-01", disruptedNodeId: "TERM-CAR", planStatus: "OPTIMAL", minMoves: 1 },
  { code: "S2", file: "s2.jsonl", incidentId: "INC-F2-01", disruptedNodeId: "TERM-TAR", planStatus: "OPTIMAL", minMoves: 0 },
  { code: "S3", file: "s3.jsonl", incidentId: "INC-F4-01", disruptedNodeId: "HUB-MAD", planStatus: "OPTIMAL", minMoves: 0 },
  { code: "S4", file: "s4.jsonl", incidentId: "INC-F5-01", disruptedNodeId: "TERM-HUE", planStatus: "INFEASIBLE", minMoves: 2 },
  { code: "S5", file: "s5.jsonl", incidentId: "INC-F3-01", disruptedNodeId: "TERM-BIL", planStatus: "OPTIMAL", minMoves: 0 },
];

function assertNormalizedBbox(bbox, context) {
  assert.ok(Array.isArray(bbox) && bbox.length === 4, `${context}: invalid bbox`);
  const [x0, y0, x1, y1] = bbox;
  assert.ok([x0, y0, x1, y1].every((v) => Number.isFinite(v)), `${context}: non-finite bbox`);
  assert.ok(x0 >= 0 && x0 < x1 && x1 <= 1, `${context}: x bbox out of order`);
  assert.ok(y0 >= 0 && y0 < y1 && y1 <= 1, `${context}: y bbox out of order`);
}

function loadTrace(file) {
  const lines = fs
    .readFileSync(path.join(REPLAY_DIR, file), "utf8")
    .trim()
    .split(/\r?\n/)
    .map((line) => JSON.parse(line));
  return { meta: lines[0], rows: lines.slice(1) };
}

function decodeRow(row) {
  return sseMod.decodeControlTowerEvent({
    eventName: row.event,
    id: row.data.stream_id && row.data.seq ? `${row.data.stream_id}:${row.data.seq}` : null,
    retryMs: null,
    data: JSON.stringify(row.data),
  });
}

for (const scenario of TRACE_CASES) {
  test(`${scenario.code} Replay trace hydrates Teatro 2.5D, Pareto and Forensics parity`, () => {
    const { meta, rows } = loadTrace(scenario.file);
    assert.equal(meta.kind, "trace_meta");
    assert.equal(meta.scenario_code, scenario.code);
    assert.equal(meta.incident_id, scenario.incidentId);
    const citations = meta.state.citation_checks ?? [];
    assert.ok(citations.length > 0, `${scenario.code}: missing citation_checks`);
    for (const check of citations) {
      const citation = check.citation ?? check;
      assertNormalizedBbox(citation.bbox_json, `${scenario.code}: citation ${citation.pdf_id}:${citation.clause_id}`);
      assert.ok(citation.verbatim_quote?.trim(), `${scenario.code}: empty quote`);
      assert.ok(citation.page_number >= 1, `${scenario.code}: invalid page`);
    }

    let store = stateMod.createInitialGraphStore(scenario.incidentId);
    let paretoEvent = null;
    let unlockEvent = null;
    let contradictionEvent = null;
    let errorSeen = false;

    for (const row of rows) {
      const decoded = decodeRow(row);
      assert.ok(decoded, `${scenario.code}: failed to decode ${row.event}`);
      if (decoded.event === "error") {
        errorSeen = true;
      }
      if (decoded.event === "pareto_ready") {
        paretoEvent = decoded;
      } else if (decoded.event === "unlock_moves_ready") {
        unlockEvent = decoded;
      } else if (decoded.event === "contradiction_detected" && !contradictionEvent) {
        contradictionEvent = decoded;
      }
      store = stateMod.applySseEventToGraphStore(store, decoded);
    }

    assert.equal(errorSeen, false, `${scenario.code}: trace contains error events`);
    assert.ok(paretoEvent, `${scenario.code}: missing pareto_ready`);
    assert.ok(unlockEvent, `${scenario.code}: missing unlock_moves_ready`);
    assert.ok(contradictionEvent, `${scenario.code}: missing contradiction_detected`);

    const branch = stateMod.getActiveBranch(store);
    assert.equal(branch.branchId, "v1");
    assert.equal(branch.status, "interrupted");
    assert.equal(branch.planStatus, scenario.planStatus);
    assert.equal(branch.nodes.impact_sql_agent.status, "completed");
    assert.equal(branch.nodes.contracts_rag_agent.status, "completed");
    assert.equal(branch.nodes.optimizer.status, "completed");
    assert.equal(branch.nodes.waiver_arbitrage.status, "completed");
    assert.equal(branch.nodes.verifier_guardrail.status, "completed");
    assert.equal(branch.nodes.dry_run_diff.status, "completed");
    assert.equal(branch.nodes.hitl_approval.status, "interrupted");
    assert.equal(branch.nodes.erp_executor.status, "pending");
    assert.ok(branch.contradictions.length > 0);
    assert.ok(branch.hitlReceipt, `${scenario.code}: missing HITL receipt`);
    assert.ok(branch.hitlReceipt.idempotencyKey.includes(scenario.incidentId));
    assert.match(branch.hitlReceipt.diffSha256 ?? "", /^[0-9a-f]{64}$/);

    for (const contradiction of branch.contradictions) {
      assertNormalizedBbox(contradiction.citation.bbox, `${scenario.code}: contradiction bbox`);
      assert.ok(contradiction.citation.clause_id);
    }
    const normalizedContradiction = forensicsMod.normalizeContradiction(
      contradictionEvent.contradiction,
    );
    assert.ok(normalizedContradiction);
    assertNormalizedBbox(normalizedContradiction.bbox, `${scenario.code}: forensics bbox`);

    assert.ok(
      branch.unlockMoves.length >= scenario.minMoves,
      `${scenario.code}: expected >= ${scenario.minMoves} unlock moves, got ${branch.unlockMoves.length}`,
    );
    for (const move of branch.unlockMoves) {
      assert.ok(move.citation, `${scenario.code}: unlock move missing citation`);
      assertNormalizedBbox(move.citation.bbox, `${scenario.code}: unlock move bbox`);
      assert.ok(move.citation.verbatim_quote?.trim());
      assert.ok(move.net_roi_eur > 0);
      assert.equal(move.verified, true);
      assert.equal(move.roi_verified, scenario.code === "S1");
    }
    if (scenario.code === "S1") {
      const fm = forensicsMod.extractForceMajeureFromUnlockMoves(branch.unlockMoves);
      assert.ok(fm, "S1 Force Majeure certificate must hydrate in forensics panel");
      assert.equal(fm.clauseId, "11.3");
      assert.equal(fm.eligible, true);
      assert.match(fm.telemetrySha256 ?? "", /^[0-9a-f]{64}$/);
    }

    if (scenario.planStatus === "INFEASIBLE") {
      assert.equal(branch.paretoPoints.length, 0);
      assert.ok(paretoEvent.sensitivity?.iis, `${scenario.code}: missing IIS`);
      assert.ok(paretoEvent.sensitivity.iis.constraint_ids.length > 0);
    } else {
      assert.ok(branch.paretoPoints.length > 0);
      assert.ok(branch.selectedPlanId);
      for (const projection of ["2d_z", "iso_3d"]) {
        const plot = paretoMod.buildParetoPlotModel({
          points: branch.paretoPoints,
          activeBranchId: "v1",
          selectedPlanId: branch.selectedPlanId,
          projection,
        });
        assert.equal(plot.activeNodes.length, branch.paretoPoints.length);
        for (const node of plot.activeNodes) {
          assert.ok(Number.isFinite(node.x) && Number.isFinite(node.y));
          assert.ok(Number.isFinite(node.effectiveCostEur));
        }
      }
    }

    const activePlan = branch.paretoPoints[0] ?? null;
    const branchSnapshot = {
      branchId: "v1",
      parentBranchId: null,
      label: "v1 · Baseline MILP",
      branchKind: "baseline",
      status: scenario.planStatus,
      paretoPoints: branch.paretoPoints,
      selectedPlanId: branch.selectedPlanId,
      exposureEur: null,
      appliedWaiverSavingsEur: 0,
      appliedConstraintIds: paretoEvent.applied_constraint_ids ?? [],
      appliedWaiverIds: paretoEvent.applied_waiver_ids ?? [],
      bannedNodeIds: [],
      infeasibleReason: paretoEvent.infeasible_reason ?? null,
      unlockMoves: branch.unlockMoves,
      latencyMs: null,
      recomputedEvidenceCalls: 0,
    };
    const cascade = cascadeMod.computeCascadeTelemetry({
      mode: "v1",
      bucketIndex: 6,
      scenarioId: scenario.code,
      disruptedNodeId: scenario.disruptedNodeId,
      telemetry: null,
      branches: { v1: branchSnapshot },
      selectedPlanByBranch: { v1: branch.selectedPlanId },
    });
    assert.equal(cascade.watchHubSeries.length, 12);
    assert.ok(Number.isFinite(cascade.currentBleedEur));
    assert.ok(Number.isFinite(cascade.horizonTotalEur));

    const scene = deckMod.prepareDeckScene({
      telemetry: null,
      selectedScenarioId: scenario.code,
      disruptedNodeId: scenario.disruptedNodeId,
      streamState: "interrupted",
      activeBranchId: "v1",
      activePlan,
      contradictions: branch.contradictions,
      activeBucketIndex: 6,
      cascadeMode: "v1",
      v1BaselinePlan: activePlan,
      bannedNodeIds: [],
    });
    assert.ok(Array.isArray(scene.columns));
    assert.ok(Array.isArray(scene.tracks));
    assert.ok(Array.isArray(scene.ghostTrails));
    if (scenario.planStatus !== "INFEASIBLE") {
      assert.ok(scene.columns.length > 0, `${scenario.code}: missing 3D inventory columns`);
    }
  });
}
