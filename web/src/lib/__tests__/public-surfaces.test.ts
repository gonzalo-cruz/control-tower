import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import {
  ROI_PRESETS,
  buildRoiCsvExport,
  computeRoiProjection,
} from "../roi-model";
import {
  computeAblationDelta,
  summarizeGoldenIncidents,
  type StaticEvalsBundle,
} from "../public-evals";
import {
  PRESENTER_SCRIPTS,
  buildReplayPermalinkQuery,
  parseReplayPermalink,
} from "../presenter";
import {
  buildScenarioNetworkTelemetry,
  buildStaticBranchSnapshots,
  type StaticReplaysBundle,
} from "../replay-bundle";

test("ROI model matches docs/fde/04-roi-model.csv presets and zero-waiver floor", () => {
  const conservative = computeRoiProjection(ROI_PRESETS.Conservative);
  assert.equal(conservative.yr1NetBenefitEur, 109_680);
  assert.equal(conservative.yr1RoiPct, 123.2);
  assert.equal(conservative.paybackMonths, 5.38);
  assert.equal(conservative.zeroWaiverNetBenefitEur, 59_680);

  const base = computeRoiProjection(ROI_PRESETS.Base);
  assert.equal(base.grossAnnualBenefitEur, 677_040);
  assert.equal(base.yr1NetBenefitEur, 588_040);
  assert.equal(base.yr1RoiPct, 660.7);
  assert.equal(base.paybackMonths, 1.58);

  const upside = computeRoiProjection(ROI_PRESETS.Upside);
  assert.equal(upside.yr1NetBenefitEur, 1_414_840);
  assert.equal(upside.yr1RoiPct, 1589.7);
  assert.equal(upside.paybackMonths, 0.71);

  const csv = buildRoiCsvExport("Base", ROI_PRESETS.Base, base);
  assert.ok(csv.includes("SIMULATED_ILLUSTRATIVE_0_PCT_PROPRIETARY"));
  assert.ok(csv.includes("677040,588040,660.7,1.58"));
});

test("static public/evals.json is sanitized, MLflow-free and computes ablation speedups", () => {
  const evalsPath = path.join(process.cwd(), "public", "evals.json");
  const raw = fs.readFileSync(evalsPath, "utf8");
  assert.equal(raw.includes("localhost:5000"), false);
  assert.equal(raw.includes("/home/"), false);

  const bundle = JSON.parse(raw) as StaticEvalsBundle;
  assert.equal(bundle.provenance.mlflow_publicly_exposed, false);
  assert.equal(bundle.provenance.golden_split_isolated, true);
  assert.equal(bundle.v1_golden_incidents.length, 15);
  assert.equal(bundle.v2_events_dev.golden_incidents_used, 0);
  assert.equal(bundle.chaos.passed, 6);

  const goldenSummary = summarizeGoldenIncidents(bundle.v1_golden_incidents);
  assert.equal(goldenSummary.validCitations, 390);
  assert.equal(goldenSummary.totalCriticalFn, 0);

  const preFix = bundle.ablation_runs.find((r) => r.id === "dev_pre_fix_raw_schema");
  assert.ok(preFix);
  const delta = computeAblationDelta(preFix);
  assert.ok(delta);
  assert.ok(delta.p95Speedup >= 70);
  assert.ok(delta.deepseekFallbackPct > 60);
  assert.equal(delta.jevFallbackPct, 0);
});

test("Replay permalink codec round-trips presenter + choreography state and builds static forks", () => {
  const query = buildReplayPermalinkQuery({
    scenarioId: "S4",
    bucketIndex: 7,
    branch: "fork-2",
    lens: "pareto",
    presenter: true,
    scriptId: "fde-6min",
    beatIndex: 5,
    captions: true,
    cleanFeed: true,
  });
  const parsed = parseReplayPermalink(new URLSearchParams(query));
  assert.equal(parsed.scenarioId, "S4");
  assert.equal(parsed.bucketIndex, 7);
  assert.equal(parsed.branch, "fork-2");
  assert.equal(parsed.lens, "pareto");
  assert.equal(parsed.presenter, true);
  assert.equal(parsed.scriptId, "fde-6min");
  assert.equal(parsed.beatIndex, 5);
  assert.equal(parsed.cleanFeed, true);

  assert.equal(PRESENTER_SCRIPTS["90s"].beats.length, 6);
  assert.equal(PRESENTER_SCRIPTS["fde-6min"].beats.length, 6);

  const replaysPath = path.join(process.cwd(), "public", "replays-bundle.json");
  const replays = JSON.parse(
    fs.readFileSync(replaysPath, "utf8"),
  ) as StaticReplaysBundle;
  assert.equal(replays.backend_required, false);
  assert.equal(replays.scenarios.length, 5);

  const s1 = replays.scenarios.find((s) => s.scenario_code === "S1");
  assert.ok(s1);
  const branches = buildStaticBranchSnapshots(s1);
  assert.equal(branches["fork-1"]?.recomputedEvidenceCalls, 0);
  assert.equal(branches["fork-2"]?.recomputedEvidenceCalls, 0);
  assert.ok(
    (branches["fork-2"]?.exposureEur ?? 999999) <
      (branches["v1"]?.exposureEur ?? 0),
  );

  // Finding 2: recorded per-scenario telemetry overlays storm observations onto marine_weather
  const s1Telemetry = buildScenarioNetworkTelemetry(replays.network_telemetry, s1);
  const s1Val = s1Telemetry.marine_weather.find((w) => w.node_id === "HUB-VAL");
  assert.equal(s1Val?.wave_height_m, 3.8);
  assert.equal(s1Val?.storm_alert, true);

  const s5 = replays.scenarios.find((s) => s.scenario_code === "S5");
  assert.ok(s5);
  const s5Telemetry = buildScenarioNetworkTelemetry(replays.network_telemetry, s5);
  const s5Bil = s5Telemetry.marine_weather.find((w) => w.node_id === "TERM-BIL");
  assert.equal(s5Bil?.wave_height_m, 3.02);
  assert.equal(s5Bil?.storm_alert, false);

  // Finding 3: scenarios with 0 recorded unlock moves (S2, S3, S5) must NOT fabricate fork-2
  for (const code of ["S2", "S3", "S5"] as const) {
    const sc = replays.scenarios.find((s) => s.scenario_code === code);
    assert.ok(sc);
    assert.equal(sc.unlock_moves.length, 0);
    const scBranches = buildStaticBranchSnapshots(sc);
    assert.equal(scBranches["fork-2"], undefined);
  }
  const s4 = replays.scenarios.find((s) => s.scenario_code === "S4");
  assert.ok(s4);
  assert.ok(s4.unlock_moves.length > 0);
  assert.ok(buildStaticBranchSnapshots(s4)["fork-2"]);
});
