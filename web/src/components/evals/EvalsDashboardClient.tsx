"use client";

import { useMemo, useState } from "react";
import Link from "next/link";
import {
  computeAblationDelta,
  formatEvalMetricValue,
  formatFamilyLabel,
  formatMetricLabel,
  summarizeGoldenIncidents,
  type AblationRunEntry,
  type StaticEvalSplit,
  type StaticEvalsBundle,
} from "@/lib/public-evals";

export interface EvalsDashboardClientProps {
  bundle: StaticEvalsBundle;
}

type SplitTabId = "v1_golden" | "v2_events_dev" | "v1_dev";

function AblationLatencyChart({ run }: { run: AblationRunEntry }) {
  const jev = run.engines.find((e) => e.engine === "jev");
  const deepseek = run.engines.find((e) => e.engine === "deepseek");
  if (!jev || !deepseek) {
    return null;
  }

  const maxMs = Math.max(
    deepseek.gate_latency_p95_ms,
    jev.gate_latency_p95_ms,
    1000,
  );
  const bars = [
    {
      label: "System 1 (Jev) · p50",
      ms: jev.gate_latency_p50_ms,
      fill: "var(--color-success)",
      tone: "text-success",
    },
    {
      label: "System 1 (Jev) · p95",
      ms: jev.gate_latency_p95_ms,
      fill: "var(--color-accent-2)",
      tone: "text-accent-2",
    },
    {
      label: "System 2 (DeepSeek) · p50",
      ms: deepseek.gate_latency_p50_ms,
      fill: "var(--color-warn)",
      tone: "text-warn",
    },
    {
      label: "System 2 (DeepSeek) · p95",
      ms: deepseek.gate_latency_p95_ms,
      fill: "var(--color-error)",
      tone: "text-error",
    },
  ];

  const slaX = 240 + Math.min(1, 300 / maxMs) * 520;

  return (
    <div className="border border-rule bg-paper-3 p-md overflow-x-auto">
      <div className="flex flex-wrap items-center justify-between gap-xs mb-sm">
        <span className="ct-measure text-xs text-ink">
          GATE LATENCY COMPARISON (LINEAR SCALE · MS)
        </span>
        <span className="ct-measure text-[11px] text-success">
          300 ms interactive SLA threshold marked
        </span>
      </div>

      <svg
        viewBox="0 0 860 176"
        role="img"
        aria-label={`Gate latency comparison for ${run.label}`}
        className="w-full min-w-[620px] h-auto"
      >
        {/* 300 ms SLA vertical reference line */}
        <line
          x1={slaX}
          y1="10"
          x2={slaX}
          y2="152"
          stroke="var(--color-success)"
          strokeWidth="1"
          strokeDasharray="3 3"
        />
        <text
          x={slaX + 4}
          y="18"
          fill="var(--color-success)"
          fontSize="10"
          fontFamily="var(--font-outlier)"
        >
          300 ms SLA
        </text>

        {bars.map((bar, idx) => {
          const y = 30 + idx * 32;
          const width = Math.max(4, (bar.ms / maxMs) * 520);
          return (
            <g key={bar.label}>
              <text
                x="4"
                y={y + 14}
                fill="var(--color-ink-2)"
                fontSize="11"
                fontFamily="var(--font-outlier)"
              >
                {bar.label}
              </text>
              <rect
                x="240"
                y={y}
                width="520"
                height="20"
                fill="var(--color-paper-2)"
                stroke="var(--color-rule)"
                strokeWidth="1"
              />
              <rect x="240" y={y} width={width} height="20" fill={bar.fill} />
              <text
                x="772"
                y={y + 14}
                fill="var(--color-ink)"
                fontSize="11"
                fontFamily="var(--font-outlier)"
              >
                {bar.ms.toFixed(1)} ms
              </text>
            </g>
          );
        })}
      </svg>
    </div>
  );
}

export function EvalsDashboardClient({ bundle }: EvalsDashboardClientProps) {
  const [activeSplit, setActiveSplit] = useState<SplitTabId>("v1_golden");
  const [familyFilter, setFamilyFilter] = useState<string>("ALL");
  const [activeAblationId, setActiveAblationId] = useState<string>(
    bundle.ablation_runs[0]?.id ?? "dev_pre_fix_raw_schema",
  );

  const splitMap: Record<SplitTabId, StaticEvalSplit> = {
    v1_golden: bundle.v1_golden,
    v2_events_dev: bundle.v2_events_dev,
    v1_dev: bundle.v1_dev,
  };
  const currentSplit = splitMap[activeSplit];

  const goldenFamilies = useMemo(() => {
    const unique = new Set(bundle.v1_golden_incidents.map((row) => row.family));
    return ["ALL", ...Array.from(unique)];
  }, [bundle.v1_golden_incidents]);

  const filteredGoldenRows = useMemo(
    () =>
      familyFilter === "ALL"
        ? bundle.v1_golden_incidents
        : bundle.v1_golden_incidents.filter((r) => r.family === familyFilter),
    [bundle.v1_golden_incidents, familyFilter],
  );

  const goldenSummary = useMemo(
    () => summarizeGoldenIncidents(bundle.v1_golden_incidents),
    [bundle.v1_golden_incidents],
  );

  const currentAblation =
    bundle.ablation_runs.find((r) => r.id === activeAblationId) ??
    bundle.ablation_runs[0] ??
    null;

  const ablationDelta = useMemo(
    () => (currentAblation ? computeAblationDelta(currentAblation) : null),
    [currentAblation],
  );

  const v2ForkMetric = bundle.v2_events_dev.metrics.find(
    (m) => m.name === "fork_p95_latency_ms",
  );

  return (
    <main className="flex-1 w-full max-w-[1440px] mx-auto border-x border-rule">
      {/* HEADER & PROVENANCE STAMP */}
      <section className="border-b border-rule ct-grid-bg">
        <div className="p-lg md:p-xl bg-paper/92 grid grid-cols-1 lg:grid-cols-12 gap-lg items-end">
          <div className="lg:col-span-8 flex flex-col gap-sm">
            <div className="flex flex-wrap items-center gap-xs">
              <span className="ct-measure text-xs px-xs py-[2px] bg-paper-2 border border-rule-2 text-ink">
                EMPIRICAL EVALUATION DOSSIER // STATIC JSON
              </span>
              <span className="ct-measure text-xs px-xs py-[2px] border border-success bg-success-soft text-success">
                MLFLOW PRIVATE · SANITIZED SNAPSHOT
              </span>
              <span className="ct-measure text-xs px-xs py-[2px] border border-rule-2 bg-paper-3 text-muted">
                SEED {bundle.provenance.seed} · GOLDEN ISOLATED
              </span>
            </div>

            <h1
              className="font-display font-medium text-ink leading-[1.05] tracking-[-0.03em]"
              style={{ fontSize: "clamp(2rem, 4vw, 3.35rem)" }}
            >
              Deterministic Benchmarks, System 1 vs. System 2 Ablations &amp; Chaos Proof.
            </h1>

            <p className="text-sm text-ink-2 leading-relaxed max-w-[68ch]">
              Rendered statically from{" "}
              <a
                href="/evals.json"
                className="ct-measure text-accent-2 hover:text-ink underline"
              >
                /evals.json
              </a>{" "}
              with zero live MLflow tracking exposure, zero local paths, and zero
              proprietary data ({bundle.provenance.disclaimer}).
            </p>
          </div>

          <div className="lg:col-span-4 flex flex-wrap lg:justify-end gap-xs">
            <a
              href="/evals.json"
              download="control-tower-evals.json"
              data-testid="download-evals-json"
              className="ct-btn min-h-[36px] text-xs ct-measure no-underline"
            >
              Download Raw evals.json
            </a>
            <Link
              href="/replay?s=S1&t=36&branch=fork-2"
              className="ct-btn ct-btn--primary min-h-[36px] text-xs no-underline"
            >
              Launch Replay →
            </Link>
          </div>
        </div>

        {/* 4-column Scale-Jump Summary Strip */}
        <div className="grid grid-cols-2 lg:grid-cols-4 border-t border-rule divide-y sm:divide-y-0 sm:divide-x divide-rule bg-paper-2">
          <div className="p-md">
            <span className="ct-measure text-[11px] text-muted block">
              v1 FROZEN GOLDEN
            </span>
            <p
              data-testid="evals-kpi-golden"
              className="ct-measure text-hud-sub text-success mt-2xs"
            >
              {bundle.v1_golden.incidents_evaluated}/{bundle.v1_golden.incidents_total} PASS
            </p>
            <p className="text-xs text-muted mt-3xs">
              10/10 thresholds · 0 critical FN · 0.00% gap
            </p>
          </div>
          <div className="p-md">
            <span className="ct-measure text-[11px] text-muted block">
              v2 EVENTS_DEV (ISOLATED)
            </span>
            <p
              data-testid="evals-kpi-events-dev"
              className="ct-measure text-hud-sub text-success mt-2xs"
            >
              {bundle.v2_events_dev.incidents_evaluated}/{bundle.v2_events_dev.incidents_total} PASS
            </p>
            <p className="text-xs text-muted mt-3xs">
              Fork p95 {v2ForkMetric ? `${v2ForkMetric.value.toFixed(1)} ms` : "<300 ms"} · golden used: {bundle.v2_events_dev.golden_incidents_used}
            </p>
          </div>
          <div className="p-md">
            <span className="ct-measure text-[11px] text-muted block">
              SYSTEM 1 JEV VS DEEPSEEK
            </span>
            <p
              data-testid="evals-kpi-ablation"
              className="ct-measure text-hud-sub text-accent-2 mt-2xs"
            >
              21–72× faster
            </p>
            <p className="text-xs text-muted mt-3xs">
              0% fallbacks vs 61.5% raw DeepSeek · €0.00/100
            </p>
          </div>
          <div className="p-md">
            <span className="ct-measure text-[11px] text-muted block">
              CHAOS RESILIENCE SUITE
            </span>
            <p
              data-testid="evals-kpi-chaos"
              className="ct-measure text-hud-sub text-success mt-2xs"
            >
              {bundle.chaos.passed}/{bundle.chaos.total} PASS
            </p>
            <p className="text-xs text-muted mt-3xs">
              HTTP 500 · Cliff · Drift · SQL · Idemp · IIS
            </p>
          </div>
        </div>
      </section>

      {/* SECTION 01: BENCHMARK SPLITS (v1 GOLDEN + v2 EVENTS_DEV + v1 DEV) */}
      <section
        id="splits"
        aria-labelledby="splits-heading"
        className="p-lg border-b border-rule flex flex-col gap-md"
      >
        <div className="flex flex-wrap items-end justify-between gap-md">
          <div>
            <span className="ct-measure text-xs text-accent-2 block mb-2xs">
              01 // DETERMINISTIC EVAL SPLITS
            </span>
            <h2 id="splits-heading" className="text-2xl font-medium text-ink">
              Frozen v1 Golden, v2 Isolated Events Dev &amp; v1 Dev
            </h2>
          </div>

          <div
            role="tablist"
            aria-label="Evaluation split selector"
            className="inline-flex flex-wrap border border-rule-2 bg-paper-3 p-[2px]"
          >
            {(
              [
                { id: "v1_golden", label: "v1 Golden (15)" },
                { id: "v2_events_dev", label: "v2 events_dev (30)" },
                { id: "v1_dev", label: "v1 Dev (30)" },
              ] as const
            ).map((tab) => (
              <button
                key={tab.id}
                type="button"
                role="tab"
                data-testid={`split-tab-${tab.id}`}
                aria-selected={activeSplit === tab.id}
                onClick={() => setActiveSplit(tab.id)}
                className={`px-sm py-[5px] text-xs ct-measure cursor-pointer transition-colors duration-micro ${
                  activeSplit === tab.id
                    ? "bg-accent text-accent-ink font-medium"
                    : "text-muted hover:text-ink"
                }`}
              >
                {tab.label}
              </button>
            ))}
          </div>
        </div>

        {/* Active split metadata & metrics table */}
        <div
          data-testid="active-split-panel"
          className="border border-rule-2 bg-paper-2 ct-ticks"
        >
          <div className="border-b border-rule px-md py-sm bg-paper-3 flex flex-wrap items-center justify-between gap-sm text-xs">
            <div className="flex flex-wrap items-center gap-sm">
              <span className="font-medium text-ink">{currentSplit.label}</span>
              <span className="ct-measure text-success border border-success bg-success-soft px-xs py-[1px]">
                {currentSplit.all_passed ? "ALL THRESHOLDS PASS" : "CHECK FAILURES"}
              </span>
            </div>
            <div className="flex flex-wrap items-center gap-md ct-measure text-[11px] text-muted">
              <span>elapsed: {currentSplit.elapsed_seconds.toFixed(1)} s</span>
              <span>golden used: {currentSplit.golden_incidents_used}</span>
              {currentSplit.mlflow_run_id ? (
                <span>run: {currentSplit.mlflow_run_id.slice(0, 12)}</span>
              ) : (
                <span>offline deterministic run</span>
              )}
            </div>
          </div>

          <div className="overflow-x-auto">
            <table className="w-full text-left border-collapse text-xs">
              <thead>
                <tr className="border-b border-rule bg-paper text-muted ct-measure text-[11px] uppercase">
                  <th className="py-xs px-md font-medium">Metric</th>
                  <th className="py-xs px-md font-medium">Measured</th>
                  <th className="py-xs px-md font-medium">Gate Threshold</th>
                  <th className="py-xs px-md font-medium">Evidence Note</th>
                  <th className="py-xs px-md font-medium text-right">Status</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-rule">
                {currentSplit.metrics.map((metric) => (
                  <tr key={metric.name} className="hover:bg-paper-3/60">
                    <td className="py-sm px-md">
                      <span className="text-ink font-medium block">
                        {formatMetricLabel(metric.name)}
                      </span>
                      <span className="ct-measure text-[11px] text-muted">
                        {metric.name}
                      </span>
                    </td>
                    <td className="py-sm px-md ct-measure text-sm font-medium text-ink whitespace-nowrap">
                      {formatEvalMetricValue(metric)}
                    </td>
                    <td className="py-sm px-md ct-measure text-ink-2 whitespace-nowrap">
                      {metric.threshold}
                    </td>
                    <td className="py-sm px-md text-ink-2">{metric.note}</td>
                    <td className="py-sm px-md text-right">
                      <span
                        className={`ct-measure text-[11px] px-xs py-[2px] border ${
                          metric.passed
                            ? "border-success bg-success-soft text-success"
                            : "border-error bg-error-soft text-error"
                        }`}
                      >
                        {metric.passed ? "PASS" : "FAIL"}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          {/* Explicit Honest Caveats */}
          {currentSplit.caveats.length > 0 ? (
            <div className="border-t border-rule bg-paper-3 px-md py-sm flex flex-col gap-2xs">
              <span className="ct-measure text-[11px] uppercase text-warn">
                Methodology &amp; Coverage Caveats (Full Disclosure)
              </span>
              {currentSplit.caveats.map((caveat, i) => (
                <p key={i} className="text-xs text-ink-2 leading-relaxed">
                  · {caveat}
                </p>
              ))}
            </div>
          ) : null}
        </div>

        {/* 15-Incident Frozen Golden Ledger */}
        <div className="border border-rule bg-paper-2">
          <div className="border-b border-rule px-md py-sm bg-paper-3 flex flex-wrap items-center justify-between gap-sm">
            <div>
              <span className="ct-measure text-xs font-medium text-ink">
                FROZEN GOLDEN INCIDENT LEDGER ({filteredGoldenRows.length}/
                {goldenSummary.total})
              </span>
              <span className="ct-measure text-[11px] text-muted ml-sm">
                {goldenSummary.optimalCount} OPTIMAL · {goldenSummary.infeasibleCount} honest INFEASIBLE ·{" "}
                {goldenSummary.validCitations}/{goldenSummary.totalCitations} bbox citations ·{" "}
                {goldenSummary.totalCriticalFn}/{goldenSummary.totalCriticalGt} critical FN · mean{" "}
                {goldenSummary.meanE2eMs} ms
              </span>
            </div>

            <div className="flex flex-wrap items-center gap-2xs">
              {goldenFamilies.map((fam) => (
                <button
                  key={fam}
                  type="button"
                  onClick={() => setFamilyFilter(fam)}
                  className={`px-xs py-[3px] text-[11px] ct-measure border cursor-pointer ${
                    familyFilter === fam
                      ? "bg-accent text-accent-ink border-accent font-medium"
                      : "bg-paper text-muted border-rule hover:text-ink"
                  }`}
                >
                  {fam === "ALL" ? "All 15" : formatFamilyLabel(fam)}
                </button>
              ))}
            </div>
          </div>

          <div className="overflow-x-auto">
            <table className="w-full text-left border-collapse text-xs">
              <thead>
                <tr className="border-b border-rule bg-paper text-muted ct-measure text-[11px] uppercase">
                  <th className="py-xs px-md font-medium">Incident</th>
                  <th className="py-xs px-md font-medium">Family</th>
                  <th className="py-xs px-md font-medium">MILP Status</th>
                  <th className="py-xs px-md font-medium">BBox Citations</th>
                  <th className="py-xs px-md font-medium">Contradictions</th>
                  <th className="py-xs px-md font-medium">Critical FN</th>
                  <th className="py-xs px-md font-medium">0-Recompute</th>
                  <th className="py-xs px-md font-medium text-right">E2E ms</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-rule">
                {filteredGoldenRows.map((row) => (
                  <tr key={row.incident_id} className="hover:bg-paper-3/60">
                    <td className="py-xs px-md ct-measure font-medium text-ink">
                      {row.incident_id}
                    </td>
                    <td className="py-xs px-md text-ink-2">
                      {formatFamilyLabel(row.family)}
                    </td>
                    <td className="py-xs px-md">
                      <span
                        className={`ct-measure text-[11px] px-xs py-[1px] border ${
                          row.plan_status === "OPTIMAL"
                            ? "border-success bg-success-soft text-success"
                            : "border-warn bg-warn-soft text-warn"
                        }`}
                      >
                        {row.plan_status}
                      </span>
                    </td>
                    <td className="py-xs px-md ct-measure text-ink">
                      {row.citations_valid}/{row.citations_total}
                    </td>
                    <td className="py-xs px-md ct-measure text-ink">
                      {row.contradictions_predicted}/{row.contradictions_expected}
                    </td>
                    <td className="py-xs px-md ct-measure text-success">
                      {row.critical_fn}/{row.critical_gt}
                    </td>
                    <td className="py-xs px-md ct-measure text-success">
                      {row.zero_recompute ? "PASS" : "FAIL"}
                    </td>
                    <td className="py-xs px-md ct-measure text-right text-ink-2">
                      {row.e2e_ms.toFixed(0)} ms
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      </section>

      {/* SECTION 02: SYSTEM 1 (JEV) VS SYSTEM 2 (DEEPSEEK) ABLATION */}
      <section
        id="ablation"
        aria-labelledby="ablation-heading"
        className="p-lg border-b border-rule flex flex-col gap-md"
      >
        <div className="flex flex-wrap items-end justify-between gap-md">
          <div>
            <span className="ct-measure text-xs text-accent-2 block mb-2xs">
              02 // WHY NOT JUST AN LLM? · SYSTEM 1 VS SYSTEM 2 ABLATION
            </span>
            <h2 id="ablation-heading" className="text-2xl font-medium text-ink">
              TypeSafe Jev (System 1) vs. DeepSeek (System 2) on Identical Gates
            </h2>
          </div>

          <div
            role="tablist"
            aria-label="Ablation run selector"
            className="inline-flex flex-wrap border border-rule-2 bg-paper-3 p-[2px]"
          >
            {bundle.ablation_runs.map((run) => (
              <button
                key={run.id}
                type="button"
                role="tab"
                data-testid={`ablation-tab-${run.id}`}
                aria-selected={activeAblationId === run.id}
                onClick={() => setActiveAblationId(run.id)}
                className={`px-sm py-[5px] text-xs ct-measure cursor-pointer transition-colors duration-micro ${
                  activeAblationId === run.id
                    ? "bg-accent text-accent-ink font-medium"
                    : "text-muted hover:text-ink"
                }`}
              >
                {run.label}
              </button>
            ))}
          </div>
        </div>

        {currentAblation ? (
          <div
            data-testid="ablation-active-panel"
            className="border border-rule-2 bg-paper-2 ct-ticks flex flex-col gap-md p-md"
          >
            <div className="grid grid-cols-1 lg:grid-cols-12 gap-md items-center border-b border-rule pb-md">
              <div className="lg:col-span-8">
                <span className="ct-measure text-[11px] text-muted">
                  RUN {currentAblation.mlflow_run_id.slice(0, 12)} · SPLIT{" "}
                  {currentAblation.split.toUpperCase()}
                </span>
                <p className="text-sm text-ink mt-2xs leading-relaxed">
                  {currentAblation.summary}
                </p>
              </div>
              {ablationDelta ? (
                <div className="lg:col-span-4 grid grid-cols-2 gap-sm lg:border-l lg:border-rule lg:pl-md">
                  <div>
                    <span className="ct-measure text-[10px] uppercase text-muted block">
                      p95 Speedup (Jev)
                    </span>
                    <span className="ct-measure text-hud-sub text-success">
                      {ablationDelta.p95Speedup}×
                    </span>
                  </div>
                  <div>
                    <span className="ct-measure text-[10px] uppercase text-muted block">
                      DeepSeek Fallbacks
                    </span>
                    <span
                      className={`ct-measure text-hud-sub ${
                        ablationDelta.deepseekFallbackPct > 0
                          ? "text-error"
                          : "text-ink"
                      }`}
                    >
                      {ablationDelta.deepseekFallbackPct.toFixed(1)}%
                    </span>
                  </div>
                </div>
              ) : null}
            </div>

            <AblationLatencyChart run={currentAblation} />

            <div className="overflow-x-auto border border-rule">
              <table className="w-full text-left border-collapse text-xs">
                <thead>
                  <tr className="border-b border-rule bg-paper text-muted ct-measure text-[11px] uppercase">
                    <th className="py-xs px-md font-medium">Engine</th>
                    <th className="py-xs px-md font-medium">Fallbacks</th>
                    <th className="py-xs px-md font-medium">Gate p50</th>
                    <th className="py-xs px-md font-medium">Gate p95</th>
                    <th className="py-xs px-md font-medium">EUR / 100 inc.</th>
                    <th className="py-xs px-md font-medium">Contrad. F1</th>
                    <th className="py-xs px-md font-medium">Brier / ECE</th>
                    <th className="py-xs px-md font-medium">Parser / Tier</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-rule">
                  {currentAblation.engines.map((engine) => (
                    <tr key={engine.engine} className="hover:bg-paper-3/60">
                      <td className="py-sm px-md">
                        <span className="font-medium text-ink block">
                          {engine.display_name}
                        </span>
                        <span className="ct-measure text-[11px] text-muted">
                          effective: {engine.effective_engines.join(", ")}
                        </span>
                      </td>
                      <td
                        className={`py-sm px-md ct-measure font-medium ${
                          engine.fallback_decisions > 0
                            ? "text-error"
                            : "text-success"
                        }`}
                      >
                        {engine.fallback_decisions}/{engine.decisions} (
                        {engine.fallback_rate_pct.toFixed(1)}%)
                      </td>
                      <td className="py-sm px-md ct-measure text-ink">
                        {engine.gate_latency_p50_ms.toFixed(1)} ms
                      </td>
                      <td
                        className={`py-sm px-md ct-measure font-medium ${
                          engine.gate_latency_p95_ms > 300
                            ? "text-warn"
                            : "text-success"
                        }`}
                      >
                        {engine.gate_latency_p95_ms.toFixed(1)} ms
                      </td>
                      <td className="py-sm px-md ct-measure text-ink">
                        €{engine.cost_eur_per_100_incidents.toFixed(4)}
                      </td>
                      <td className="py-sm px-md ct-measure text-success">
                        {engine.contradiction_f1.toFixed(4)}
                      </td>
                      <td className="py-sm px-md ct-measure text-ink-2">
                        {engine.brier_score.toFixed(4)} / {engine.ece.toFixed(4)}
                      </td>
                      <td className="py-sm px-md ct-measure text-ink-2">
                        {(engine.constraint_parser_accuracy * 100).toFixed(0)}% /{" "}
                        {(engine.escalation_tier_accuracy * 100).toFixed(0)}%
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        ) : null}
      </section>

      {/* SECTION 03: 6/6 CHAOS RESILIENCE MATRIX */}
      <section
        id="chaos"
        aria-labelledby="chaos-heading"
        className="p-lg flex flex-col gap-md"
      >
        <div className="flex flex-wrap items-end justify-between gap-md">
          <div>
            <span className="ct-measure text-xs text-accent-2 block mb-2xs">
              03 // CHAOS HARNESS ({bundle.chaos.passed}/{bundle.chaos.total} PASS)
            </span>
            <h2 id="chaos-heading" className="text-2xl font-medium text-ink">
              Proven-Red Fault Injection &amp; Graceful Degradation Matrix
            </h2>
          </div>
          <span className="ct-measure text-xs text-muted">
            seed {bundle.chaos.seed} · suite elapsed{" "}
            {(bundle.chaos.duration_ms / 1000).toFixed(2)} s
          </span>
        </div>

        <div
          data-testid="chaos-matrix"
          className="border border-rule divide-y divide-rule bg-paper-2"
        >
          {bundle.chaos.scenarios.map((scenario) => (
            <div
              key={scenario.scenario_id}
              className="grid grid-cols-1 lg:grid-cols-12 gap-sm px-md py-md items-start hover:bg-paper-3/60"
            >
              <div className="lg:col-span-3 flex flex-col gap-2xs">
                <div className="flex items-center gap-xs">
                  <span className="ct-measure text-xs font-medium text-accent-2">
                    {scenario.scenario_id}
                  </span>
                  <span
                    className={`ct-measure text-[10px] px-xs py-[1px] border ${
                      scenario.passed
                        ? "border-success bg-success-soft text-success"
                        : "border-error bg-error-soft text-error"
                    }`}
                  >
                    {scenario.status}
                  </span>
                  <span className="ct-measure text-[11px] text-muted">
                    {scenario.duration_ms.toFixed(1)} ms
                  </span>
                </div>
                <p className="text-sm font-medium text-ink">{scenario.title}</p>
              </div>

              <div className="lg:col-span-4 text-xs flex flex-col gap-2xs">
                <span className="ct-measure text-[10px] uppercase text-warn">
                  Fault Injected
                </span>
                <p className="text-ink-2 leading-relaxed">
                  {scenario.fault_injected}
                </p>
              </div>

              <div className="lg:col-span-5 lg:border-l lg:border-rule lg:pl-md text-xs flex flex-col gap-2xs">
                <span className="ct-measure text-[10px] uppercase text-success">
                  Verified Outcome
                </span>
                <p className="text-ink leading-relaxed">{scenario.summary}</p>
                <p className="text-muted">Acceptance: {scenario.acceptance}</p>
              </div>
            </div>
          ))}
        </div>
      </section>
    </main>
  );
}
