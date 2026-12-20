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
const REPLAY_S1_PATH = path.join(REPO_ROOT, "data", "replays", "s1.jsonl");
const require = createRequire(import.meta.url);

/**
 * Lightweight in-memory TypeScript module loader using the repo's installed `typescript`
 * compiler so contract tests execute the real `src/` modules on Node 20+ with zero build step.
 */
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
const layoutMod = loadTsModule("src/lib/graph-layout.ts");

function makeEvent(overrides) {
  return sseMod.decodeControlTowerEvent({
    eventName: overrides.event,
    id: overrides.stream_id && overrides.seq ? `${overrides.stream_id}:${overrides.seq}` : null,
    retryMs: null,
    data: JSON.stringify({
      incident_id: "INC-F1-01",
      thread_id: "thread-s1-test",
      branch_id: "v1",
      timestamp: "2026-12-20T12:00:00Z",
      ...overrides,
    }),
  });
}

test("1:1 sync with real data/replays/s1.jsonl SSE stream + stream_id:seq dedup", () => {
  const lines = fs
    .readFileSync(REPLAY_S1_PATH, "utf8")
    .trim()
    .split(/\r?\n/)
    .map((line) => JSON.parse(line));

  let store = stateMod.createInitialGraphStore("INC-F1-01");
  let replayedEvents = 0;

  for (const row of lines) {
    if (row.kind !== "sse_event") {
      continue;
    }
    replayedEvents += 1;
    const decoded = sseMod.decodeControlTowerEvent({
      eventName: row.event,
      id: row.data.stream_id && row.data.seq ? `${row.data.stream_id}:${row.data.seq}` : null,
      retryMs: null,
      data: JSON.stringify(row.data),
    });
    assert.ok(decoded, `Failed to decode SSE event: ${row.event}`);
    store = stateMod.applySseEventToGraphStore(store, decoded);
    // Replay the exact same event again to verify idempotent stream_id:seq deduplication.
    if (decoded.stream_id && typeof decoded.seq === "number") {
      store = stateMod.applySseEventToGraphStore(store, decoded);
    }
  }

  assert.equal(store.totalEventCount, replayedEvents);
  assert.equal(store.activeBranchId, "v1");

  const v1 = stateMod.getActiveBranch(store);
  assert.equal(v1.status, "interrupted");
  assert.equal(v1.nodes.intake.status, "completed");
  assert.equal(v1.nodes.impact_sql_agent.status, "completed");
  assert.equal(v1.nodes.contracts_rag_agent.status, "completed");
  assert.equal(v1.nodes.evidence_join.status, "completed");
  assert.equal(v1.nodes.constraint_parser.status, "completed");
  assert.equal(v1.nodes.optimizer.status, "completed");
  assert.equal(v1.nodes.waiver_arbitrage.status, "completed");
  assert.equal(v1.nodes.verifier_guardrail.status, "completed");
  assert.equal(v1.nodes.dry_run_diff.status, "completed");
  assert.equal(v1.nodes.hitl_approval.status, "interrupted");
  assert.equal(v1.nodes.erp_executor.status, "pending");

  assert.ok(v1.nodes.impact_sql_agent.durationMs > 0);
  assert.ok(v1.nodes.contracts_rag_agent.durationMs > 0);
  assert.ok(v1.nodes.optimizer.outputKeys.includes("pareto_frontier"));
  assert.ok(v1.contradictions.length > 0);
  assert.ok(v1.paretoPoints.length > 0);
  assert.ok(v1.unlockMoves.length > 0);
  assert.ok(v1.hitlReceipt, "Expected HITL interrupt receipt");
});

test("multi-branch Git forks (v1 -> fork-1 -> fork-2) freeze SQL/RAG at 0 ms and isolate branch state", () => {
  let store = stateMod.createInitialGraphStore("INC-F1-01");

  const v1Events = [
    makeEvent({ event: "run_started", stream_id: "s-v1", seq: 1, mode: "run" }),
    makeEvent({ event: "node_completed", stream_id: "s-v1", seq: 2, node: "intake_node", duration_ms: 8 }),
    makeEvent({ event: "node_completed", stream_id: "s-v1", seq: 3, node: "impact_sql_agent", duration_ms: 143.5, output_keys: ["sql_impact"] }),
    makeEvent({ event: "node_completed", stream_id: "s-v1", seq: 4, node: "contracts_rag_agent", duration_ms: 185.2, payload: { usage: { prompt_tokens: 820, completion_tokens: 240 } } }),
    makeEvent({ event: "node_completed", stream_id: "s-v1", seq: 5, node: "evidence_join", duration_ms: 21 }),
    makeEvent({ event: "node_completed", stream_id: "s-v1", seq: 6, node: "optimizer_node", duration_ms: 210 }),
    makeEvent({
      event: "pareto_ready",
      stream_id: "s-v1",
      seq: 7,
      plan_status: "OPTIMAL",
      selected_plan_id: "plan-v1",
      pareto_frontier: {
        status: "OPTIMAL",
        plans: [
          {
            plan_id: "plan-v1",
            anchor: "PROTECT_VIP",
            metrics: { total_cost_eur: 140000, total_delay_hours: 4.5, total_co2_t: 12.1 },
          },
        ],
      },
    }),
    makeEvent({
      event: "fork_created",
      stream_id: "s-f1",
      seq: 1,
      branch_id: "fork-1",
      parent_branch_id: "v1",
      branch_kind: "nl_constraint",
      fork_reason: "Exclude HUB-VAL",
      source_checkpoint_id: "chk-ej-001",
      fork_checkpoint_id: "chk-f1-002",
      zero_recompute: true,
      sql_executions: 1,
      rag_executions: 1,
    }),
    makeEvent({ event: "node_completed", stream_id: "s-f1", seq: 2, branch_id: "fork-1", node: "constraint_parser", duration_ms: 19, total_tokens: 310 }),
    makeEvent({ event: "node_completed", stream_id: "s-f1", seq: 3, branch_id: "fork-1", node: "optimizer", duration_ms: 122 }),
    makeEvent({
      event: "pareto_ready",
      stream_id: "s-f1",
      seq: 4,
      branch_id: "fork-1",
      plan_status: "OPTIMAL",
      selected_plan_id: "plan-f1",
      pareto_frontier: {
        status: "OPTIMAL",
        plans: [
          {
            plan_id: "plan-f1",
            anchor: "MIN_COST",
            metrics: { total_cost_eur: 152500, total_delay_hours: 6.0, total_co2_t: 14.0 },
          },
        ],
      },
    }),
    makeEvent({
      event: "fork_created",
      stream_id: "s-f2",
      seq: 1,
      branch_id: "fork-2",
      parent_branch_id: "fork-1",
      branch_kind: "unlock_move",
      fork_reason: "APPLY_WAIVER W-4.1",
      source_checkpoint_id: "chk-ej-001",
      fork_checkpoint_id: "chk-f2-003",
      zero_recompute: true,
      sql_executions: 1,
      rag_executions: 1,
    }),
    makeEvent({ event: "node_completed", stream_id: "s-f2", seq: 2, branch_id: "fork-2", node: "waiver_arbitrage_node", duration_ms: 95 }),
    makeEvent({
      event: "pareto_ready",
      stream_id: "s-f2",
      seq: 3,
      branch_id: "fork-2",
      plan_status: "OPTIMAL",
      selected_plan_id: "plan-f2",
      pareto_frontier: {
        status: "OPTIMAL",
        plans: [
          {
            plan_id: "plan-f2",
            anchor: "PROTECT_VIP",
            metrics: { total_cost_eur: 98000, total_delay_hours: 2.0, total_co2_t: 9.8 },
          },
        ],
      },
    }),
  ];

  for (const ev of v1Events) {
    assert.ok(ev);
    store = stateMod.applySseEventToGraphStore(store, ev);
  }

  assert.deepEqual(store.branchOrder, ["v1", "fork-1", "fork-2"]);
  assert.equal(store.activeBranchId, "fork-2");

  // Token extraction checks (real reported tokens only, zero fabrication)
  assert.equal(store.branches.v1.nodes.contracts_rag_agent.totalTokens, 1060);
  assert.equal(store.branches.v1.nodes.optimizer.totalTokens, null);
  assert.equal(store.branches["fork-1"].nodes.constraint_parser.totalTokens, 310);

  // Frozen 0 ms checkpoint invariants on forks without mutating v1
  assert.equal(store.branches.v1.nodes.impact_sql_agent.status, "completed");
  assert.equal(store.branches.v1.nodes.impact_sql_agent.durationMs, 143.5);
  assert.equal(store.branches["fork-1"].nodes.impact_sql_agent.status, "cached");
  assert.equal(store.branches["fork-1"].nodes.impact_sql_agent.durationMs, 0);
  assert.equal(store.branches["fork-1"].nodes.impact_sql_agent.originalDurationMs, 143.5);
  assert.equal(
    store.branches["fork-1"].nodes.contracts_rag_agent.cachedLabel,
    "0 ms · CACHED CHECKPOINT",
  );
  assert.equal(store.branches["fork-2"].nodes.impact_sql_agent.cached, true);
  assert.equal(store.branches["fork-2"].nodes.impact_sql_agent.originalDurationMs, 143.5);
  assert.equal(store.branches["fork-2"].nodes.contracts_rag_agent.cached, true);
  assert.equal(store.branches["fork-2"].nodes.contracts_rag_agent.originalDurationMs, 185.2);

  // Branch switching isolation
  store = stateMod.selectBranch(store, "v1");
  assert.equal(stateMod.getActiveBranch(store).totalCostEur, 140000);
  const v1Layout = layoutMod.buildGitBranchFlowLayout(store, null);
  const v1Headers = v1Layout.nodes.filter((n) => n.type === "branchHeaderNode");
  assert.equal(v1Headers.length, 3);
  assert.equal(new Set(v1Headers.map((n) => n.position.x)).size, 3);
  assert.equal(
    v1Layout.nodes.find((n) => n.id === "shared:impact_sql_agent").data.cachedCheckpointBanner,
    null,
  );
  assert.ok(v1Layout.edges.some((e) => e.id === "e:fork-2:roi-loop"));

  // Switch to fork-1 -> frosted banner appears on SQL & RAG nodes
  store = stateMod.selectBranch(store, "fork-1");
  assert.equal(stateMod.getActiveBranch(store).totalCostEur, 152500);
  const f1Layout = layoutMod.buildGitBranchFlowLayout(store, {
    branchId: "fork-1",
    nodeId: "impact_sql_agent",
  });
  const sqlNode = f1Layout.nodes.find((n) => n.id === "shared:impact_sql_agent");
  const ragNode = f1Layout.nodes.find((n) => n.id === "shared:contracts_rag_agent");
  assert.equal(sqlNode.data.cachedCheckpointBanner, "0 ms · CACHED CHECKPOINT");
  assert.equal(ragNode.data.cachedCheckpointBanner, "0 ms · CACHED CHECKPOINT");
  assert.equal(sqlNode.data.isSelected, true);

  // Unknown branch switch is a no-op
  const unchanged = stateMod.selectBranch(store, "does-not-exist");
  assert.equal(unchanged.activeBranchId, "fork-1");
});

test("wire contracts: erp_committed already_executed, frame.id dedup fallback, and child-first mergeBackendBranches", () => {
  let store = stateMod.createInitialGraphStore("INC-F1-01");

  // Seed v1 prefix telemetry so child branches can inherit it
  const seedSql = makeEvent({
    event: "node_completed",
    stream_id: "s-v1",
    seq: 1,
    node: "impact_sql_agent",
    duration_ms: 128.4,
    output_keys: ["sql_impact"],
  });
  store = stateMod.applySseEventToGraphStore(store, seedSql);

  // Real ErpExecutionResult wire shape uses already_executed (not duplicate_prevented)
  const freshCommit = makeEvent({
    event: "erp_committed",
    stream_id: "s-v1",
    seq: 2,
    receipt: {
      idempotency_key: "idem-001",
      applied: true,
      already_executed: false,
      rows_affected: 4,
      diff_sha256: "a".repeat(64),
      legal_notice_sha256: "b".repeat(64),
      selected_plan: "plan-v1",
      executed_by: "operator",
      executed_at: "2026-12-20T12:01:00Z",
    },
  });
  store = stateMod.applySseEventToGraphStore(store, freshCommit);
  assert.equal(store.branches.v1.hitlReceipt.duplicatePrevented, false);
  assert.equal(store.branches.v1.hitlReceipt.rowsAffected, 4);

  const dupCommit = makeEvent({
    event: "erp_committed",
    stream_id: "s-v1",
    seq: 3,
    receipt: {
      idempotency_key: "idem-001",
      applied: false,
      already_executed: true,
      rows_affected: 0,
      diff_sha256: "a".repeat(64),
      legal_notice_sha256: "b".repeat(64),
      selected_plan: "plan-v1",
      executed_by: "operator",
      executed_at: "2026-12-20T12:02:00Z",
    },
  });
  store = stateMod.applySseEventToGraphStore(store, dupCommit);
  assert.equal(store.branches.v1.hitlReceipt.duplicatePrevented, true);
  assert.equal(store.branches.v1.hitlReceipt.rowsAffected, 0);

  // Frame id fallback backfills stream_id & seq when omitted/empty in JSON payload
  const fromFrameId = sseMod.decodeControlTowerEvent({
    eventName: "node_started",
    id: "s-hdr:7",
    retryMs: null,
    data: JSON.stringify({
      incident_id: "INC-F1-01",
      thread_id: "thread-s1-test",
      branch_id: "v1",
      stream_id: "",
      seq: null,
      node: "optimizer",
    }),
  });
  assert.equal(fromFrameId.stream_id, "s-hdr");
  assert.equal(fromFrameId.seq, 7);
  const countBefore = store.totalEventCount;
  store = stateMod.applySseEventToGraphStore(store, fromFrameId);
  store = stateMod.applySseEventToGraphStore(store, fromFrameId);
  assert.equal(store.totalEventCount, countBefore + 1);

  // Child-before-parent records from backend still inherit v1 frozen prefix telemetry
  const merged = stateMod.mergeBackendBranches(store, [
    {
      thread_id: "thread-s1-test",
      branch_id: "fork-2",
      parent_branch_id: "fork-1",
      branch_kind: "unlock_move",
      checkpoint_id: "chk-f2",
      parent_checkpoint_id: "chk-ej",
      next_nodes: [],
      fork_reason: "Waiver W-4.1",
      status: "OPTIMAL",
      total_cost_eur: 98000,
      total_delay_hours: 2.0,
      total_co2_t: 9.8,
      sql_executions: 1,
      rag_executions: 1,
    },
    {
      thread_id: "thread-s1-test",
      branch_id: "fork-1",
      parent_branch_id: "v1",
      branch_kind: "nl_constraint",
      checkpoint_id: "chk-f1",
      parent_checkpoint_id: "chk-ej",
      next_nodes: [],
      fork_reason: "Exclude HUB-VAL",
      status: "OPTIMAL",
      total_cost_eur: 152500,
      total_delay_hours: 6.0,
      total_co2_t: 14.0,
      sql_executions: 1,
      rag_executions: 1,
    },
    {
      thread_id: "thread-s1-test",
      branch_id: "v1",
      parent_branch_id: null,
      branch_kind: "baseline",
      checkpoint_id: "chk-v1",
      parent_checkpoint_id: null,
      next_nodes: [],
      fork_reason: null,
      status: "OPTIMAL",
      total_cost_eur: 140000,
      total_delay_hours: 4.5,
      total_co2_t: 12.1,
      sql_executions: 1,
      rag_executions: 1,
    },
  ]);

  assert.equal(merged.branches["fork-1"].nodes.impact_sql_agent.originalDurationMs, 128.4);
  assert.deepEqual(merged.branches["fork-1"].nodes.impact_sql_agent.outputKeys, ["sql_impact"]);
  assert.equal(merged.branches["fork-2"].nodes.impact_sql_agent.originalDurationMs, 128.4);
  assert.deepEqual(merged.branches["fork-2"].nodes.impact_sql_agent.outputKeys, ["sql_impact"]);
});
