"use client";

import { useMemo } from "react";
import type {
  AblationResponse,
  AblationRowApi,
  DataRegionState,
} from "@/types/control-tower";
import { CtStateFrame } from "@/components/ui/Primitives";
import {
  formatEurPrecise,
  formatMs,
  formatPct,
  formatUtcTimestamp,
  humanizeIdentifier,
} from "@/components/workbench/format";

export interface AblationChartsPanelProps {
  data: AblationResponse | null;
  state: DataRegionState;
  errorMessage: string | null;
  split: "dev" | "golden";
  onSplitChange: (next: "dev" | "golden") => void;
  onRetry: () => void;
}

function LatencySvgChart({ rows }: { rows: AblationRowApi[] }) {
  const maxLatency = useMemo(
    () =>
      Math.max(
        1,
        ...rows.flatMap((row) => [
          row.gate_latency_p50_ms,
          row.gate_latency_p95_ms,
        ]),
      ),
    [rows],
  );

  const minP95 = useMemo(
    () =>
      rows.length > 0
        ? Math.min(...rows.map((row) => row.gate_latency_p95_ms))
        : 0,
    [rows],
  );

  const rowHeight = 64;
  const chartHeight = rows.length * rowHeight + 28;
  const labelW = 156;
  const barAreaW = 280;
  const valueW = 92;
  const viewW = labelW + barAreaW + valueW;

  return (
    <svg
      viewBox={`0 0 ${viewW} ${chartHeight}`}
      className="w-full h-auto"
      role="img"
      aria-label="Decision gate p50 and p95 latency comparison chart"
    >
      {/* Vertical grid rules */}
      {[0, 0.25, 0.5, 0.75, 1].map((tick) => {
        const x = labelW + tick * barAreaW;
        return (
          <g key={tick}>
            <line
              x1={x}
              y1={0}
              x2={x}
              y2={rows.length * rowHeight}
              stroke="var(--color-rule)"
              strokeWidth={1}
            />
            <text
              x={x}
              y={chartHeight - 6}
              fill="var(--color-muted)"
              fontSize={9}
              fontFamily="var(--font-outlier)"
              textAnchor={tick === 0 ? "start" : tick === 1 ? "end" : "middle"}
            >
              {formatMs(maxLatency * tick)}
            </text>
          </g>
        );
      })}

      {rows.map((row, idx) => {
        const y0 = idx * rowHeight + 10;
        const p50W = Math.max(2, (row.gate_latency_p50_ms / maxLatency) * barAreaW);
        const p95W = Math.max(2, (row.gate_latency_p95_ms / maxLatency) * barAreaW);
        const isFast = row.gate_latency_p95_ms <= minP95;
        return (
          <g key={row.engine}>
            <text
              x={0}
              y={y0 + 14}
              fill="var(--color-ink)"
              fontSize={11}
              fontFamily="var(--font-body)"
              fontWeight={500}
            >
              {row.display_name}
            </text>
            <text
              x={0}
              y={y0 + 30}
              fill="var(--color-muted)"
              fontSize={9}
              fontFamily="var(--font-outlier)"
            >
              {row.decisions} gates · {row.fallback_decisions} fallback
            </text>

            {/* p50 bar */}
            <rect
              x={labelW}
              y={y0 + 2}
              width={p50W}
              height={14}
              fill={isFast ? "var(--color-success)" : "var(--color-accent-2)"}
            />
            <text
              x={labelW + barAreaW + 8}
              y={y0 + 13}
              fill="var(--color-ink-2)"
              fontSize={10}
              fontFamily="var(--font-outlier)"
            >
              p50 {formatMs(row.gate_latency_p50_ms)}
            </text>

            {/* p95 bar */}
            <rect
              x={labelW}
              y={y0 + 22}
              width={p95W}
              height={14}
              fill={isFast ? "var(--color-success)" : "var(--color-warn)"}
              fillOpacity={0.55}
              stroke={isFast ? "var(--color-success)" : "var(--color-warn)"}
              strokeWidth={1}
            />
            <text
              x={labelW + barAreaW + 8}
              y={y0 + 33}
              fill="var(--color-muted)"
              fontSize={10}
              fontFamily="var(--font-outlier)"
            >
              p95 {formatMs(row.gate_latency_p95_ms)}
            </text>
          </g>
        );
      })}
    </svg>
  );
}

function CalibrationCostSvgChart({ rows }: { rows: AblationRowApi[] }) {
  const maxEce = useMemo(
    () => Math.max(0.01, ...rows.map((r) => Math.max(r.ece, r.brier_score))),
    [rows],
  );
  const maxCost = useMemo(
    () => Math.max(0.001, ...rows.map((r) => r.cost_eur_per_100_incidents)),
    [rows],
  );

  const rowHeight = 64;
  const chartHeight = rows.length * rowHeight + 28;
  const labelW = 148;
  const barAreaW = 240;
  const valueW = 132;
  const viewW = labelW + barAreaW + valueW;

  return (
    <svg
      viewBox={`0 0 ${viewW} ${chartHeight}`}
      className="w-full h-auto"
      role="img"
      aria-label="Calibration ECE, Brier score, and cost per 100 incidents chart"
    >
      {[0, 0.5, 1].map((tick) => {
        const x = labelW + tick * barAreaW;
        return (
          <g key={tick}>
            <line
              x1={x}
              y1={0}
              x2={x}
              y2={rows.length * rowHeight}
              stroke="var(--color-rule)"
              strokeWidth={1}
            />
            <text
              x={x}
              y={chartHeight - 6}
              fill="var(--color-muted)"
              fontSize={9}
              fontFamily="var(--font-outlier)"
              textAnchor={tick === 0 ? "start" : tick === 1 ? "end" : "middle"}
            >
              ECE {(maxEce * tick).toFixed(3)}
            </text>
          </g>
        );
      })}

      {rows.map((row, idx) => {
        const y0 = idx * rowHeight + 10;
        const eceW = Math.max(2, (row.ece / maxEce) * barAreaW);
        const costW = Math.max(
          row.cost_eur_per_100_incidents > 0 ? 4 : 2,
          (row.cost_eur_per_100_incidents / maxCost) * barAreaW,
        );
        return (
          <g key={row.engine}>
            <text
              x={0}
              y={y0 + 14}
              fill="var(--color-ink)"
              fontSize={11}
              fontFamily="var(--font-body)"
              fontWeight={500}
            >
              {row.display_name}
            </text>
            <text
              x={0}
              y={y0 + 30}
              fill="var(--color-muted)"
              fontSize={9}
              fontFamily="var(--font-outlier)"
            >
              Brier {row.brier_score.toFixed(4)}
            </text>

            {/* ECE bar */}
            <rect
              x={labelW}
              y={y0 + 2}
              width={eceW}
              height={14}
              fill="var(--color-accent-2)"
            />
            <text
              x={labelW + barAreaW + 8}
              y={y0 + 13}
              fill="var(--color-ink-2)"
              fontSize={10}
              fontFamily="var(--font-outlier)"
            >
              ECE {row.ece.toFixed(4)}
            </text>

            {/* Cost bar */}
            <rect
              x={labelW}
              y={y0 + 22}
              width={costW}
              height={14}
              fill="var(--color-warn)"
              fillOpacity={row.cost_eur_per_100_incidents > 0 ? 0.85 : 0.25}
            />
            <text
              x={labelW + barAreaW + 8}
              y={y0 + 33}
              fill="var(--color-muted)"
              fontSize={10}
              fontFamily="var(--font-outlier)"
            >
              {formatEurPrecise(row.cost_eur_per_100_incidents)}/100
            </text>
          </g>
        );
      })}
    </svg>
  );
}

export function AblationChartsPanel({
  data,
  state,
  errorMessage,
  split,
  onSplitChange,
  onRetry,
}: AblationChartsPanelProps) {
  const speedupRatio = useMemo(() => {
    if (!data || data.rows.length < 2) return null;
    const sorted = [...data.rows].sort(
      (a, b) => a.gate_latency_p95_ms - b.gate_latency_p95_ms,
    );
    const fastest = sorted[0]!;
    const slowest = sorted[sorted.length - 1]!;
    if (fastest.gate_latency_p95_ms <= 0) return null;
    return slowest.gate_latency_p95_ms / fastest.gate_latency_p95_ms;
  }, [data]);

  return (
    <section
      id="wb-ablation"
      aria-label="MLflow 3 System 1 vs System 2 ablation"
      className="scroll-mt-[144px] border-b border-rule bg-paper"
    >
      <div className="flex flex-wrap items-center justify-between gap-sm px-md py-sm border-b border-rule bg-paper-2">
        <div className="flex flex-wrap items-baseline gap-sm">
          <h2 className="text-sm font-medium text-ink">
            MLflow 3 ablation — System 1 (Jev) vs System 2 (DeepSeek)
          </h2>
          <span className="ct-measure text-xs text-muted">
            GET /ablation?split={split}
          </span>
        </div>

        <div className="flex items-center gap-xs">
          {(["dev", "golden"] as const).map((candidate) => (
            <button
              key={candidate}
              type="button"
              aria-pressed={split === candidate}
              onClick={() => onSplitChange(candidate)}
              className={`px-sm py-2xs border text-xs ct-measure uppercase cursor-pointer transition-colors duration-micro ease-ct-out ${
                split === candidate
                  ? "border-accent bg-accent text-accent-ink font-medium"
                  : "border-rule-2 bg-paper text-ink-2 hover:text-ink"
              }`}
            >
              {candidate}
            </button>
          ))}
        </div>
      </div>

      <CtStateFrame
        state={state}
        emptyTitle={`No ${split} ablation artifact persisted`}
        emptyDescription={`Run uv run eval --split ${split} --ablation decision-engine to persist MLflow 3 comparison rows.`}
        errorMessage={errorMessage}
        onRetry={onRetry}
        loadingRows={4}
      >
        {data && data.available && data.rows.length > 0 ? (
          <div className="flex flex-col">
            {/* Top summary bar */}
            <div className="grid grid-cols-2 lg:grid-cols-4 divide-y lg:divide-y-0 lg:divide-x divide-rule border-b border-rule bg-paper-3">
              <div className="p-sm flex flex-col gap-3xs">
                <span className="text-xs text-muted">p95 speedup ratio</span>
                <span className="ct-measure text-hud-sub font-medium text-success">
                  {speedupRatio !== null ? `${speedupRatio.toFixed(1)}x` : "—"}
                </span>
              </div>
              <div className="p-sm flex flex-col gap-3xs">
                <span className="text-xs text-muted">Eval gate status</span>
                <span
                  className={`ct-measure text-hud-sub font-medium ${
                    data.all_passed === true
                      ? "text-success"
                      : data.all_passed === false
                        ? "text-error"
                        : "text-muted"
                  }`}
                >
                  {data.all_passed === true
                    ? "PASS"
                    : data.all_passed === false
                      ? "FAIL"
                      : "PENDING"}
                </span>
              </div>
              <div className="p-sm flex flex-col gap-3xs">
                <span className="text-xs text-muted">Split metrics</span>
                <span className="ct-measure text-hud-sub font-medium text-ink">
                  {data.metrics.filter((m) => m.passed).length} /{" "}
                  {data.metrics.length}
                </span>
              </div>
              <div className="p-sm flex flex-col gap-3xs">
                <span className="text-xs text-muted">Generated (UTC)</span>
                <span className="ct-measure text-xs text-ink-2 mt-xs">
                  {formatUtcTimestamp(data.generated_at)}
                </span>
              </div>
            </div>

            {/* Dual SVG Charts */}
            <div className="grid grid-cols-1 xl:grid-cols-2 divide-y xl:divide-y-0 xl:divide-x divide-rule border-b border-rule">
              <div className="p-md flex flex-col gap-sm">
                <div className="flex items-center justify-between">
                  <h3 className="text-xs font-medium text-ink">
                    Gate latency (p50 / p95)
                  </h3>
                  <span className="ct-measure text-xs text-muted">
                    lower is better
                  </span>
                </div>
                <LatencySvgChart rows={data.rows} />
              </div>

              <div className="p-md flex flex-col gap-sm">
                <div className="flex items-center justify-between">
                  <h3 className="text-xs font-medium text-ink">
                    Calibration (ECE / Brier) &amp; cost per 100 incidents
                  </h3>
                  <span className="ct-measure text-xs text-muted">
                    lower is better
                  </span>
                </div>
                <CalibrationCostSvgChart rows={data.rows} />
              </div>
            </div>

            {/* Detailed engine comparison table */}
            <div className="overflow-x-auto border-b border-rule">
              <table className="w-full border-collapse text-left">
                <thead>
                  <tr className="border-b border-rule text-xs text-muted bg-paper-2">
                    <th className="py-xs px-md font-medium">Engine</th>
                    <th className="py-xs px-xs font-medium">Effective</th>
                    <th className="py-xs px-xs font-medium text-right">
                      p50 / p95
                    </th>
                    <th className="py-xs px-xs font-medium text-right">
                      EUR / 100
                    </th>
                    <th className="py-xs px-xs font-medium text-right">F1</th>
                    <th className="py-xs px-xs font-medium text-right">
                      Tier acc
                    </th>
                    <th className="py-xs px-xs font-medium text-right">
                      Parse acc
                    </th>
                    <th className="py-xs px-xs font-medium text-right">
                      Brier
                    </th>
                    <th className="py-xs px-xs font-medium text-right">ECE</th>
                    <th className="py-xs px-md font-medium text-right">
                      Fallbacks
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {data.rows.map((row) => (
                    <tr
                      key={row.engine}
                      className="border-b border-rule-2 last:border-b-0"
                    >
                      <td className="py-xs px-md text-sm font-medium text-ink">
                        {row.display_name}
                      </td>
                      <td className="py-xs px-xs ct-measure text-xs text-accent-2">
                        {row.effective_engines.join(", ") || "—"}
                      </td>
                      <td className="py-xs px-xs ct-measure text-xs text-ink-2 text-right">
                        {formatMs(row.gate_latency_p50_ms)} /{" "}
                        {formatMs(row.gate_latency_p95_ms)}
                      </td>
                      <td className="py-xs px-xs ct-measure text-xs text-ink text-right">
                        {formatEurPrecise(row.cost_eur_per_100_incidents)}
                      </td>
                      <td className="py-xs px-xs ct-measure text-xs text-success text-right">
                        {row.contradiction_f1.toFixed(3)}
                      </td>
                      <td className="py-xs px-xs ct-measure text-xs text-ink-2 text-right">
                        {formatPct(row.escalation_tier_accuracy)}
                      </td>
                      <td className="py-xs px-xs ct-measure text-xs text-ink-2 text-right">
                        {formatPct(row.constraint_parser_accuracy)}
                      </td>
                      <td className="py-xs px-xs ct-measure text-xs text-ink-2 text-right">
                        {row.brier_score.toFixed(4)}
                      </td>
                      <td className="py-xs px-xs ct-measure text-xs text-ink-2 text-right">
                        {row.ece.toFixed(4)}
                      </td>
                      <td className="py-sm px-md ct-measure text-xs text-right">
                        <span
                          className={
                            row.fallback_decisions > 0
                              ? "text-warn"
                              : "text-muted"
                          }
                        >
                          {row.fallback_decisions} / {row.decisions}
                        </span>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            {/* Eval Gate 10-Metric Ledger */}
            {data.metrics.length > 0 ? (
              <div className="p-md bg-paper-3">
                <div className="flex items-center justify-between mb-xs">
                  <h3 className="text-xs font-medium text-ink">
                    Persisted {split} evaluation gate metrics
                  </h3>
                  <span className="ct-measure text-xs text-muted truncate max-w-[48ch]">
                    {data.source_path}
                  </span>
                </div>
                <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-5 border-t border-l border-rule">
                  {data.metrics.map((metric) => (
                    <div
                      key={metric.name}
                      className="p-sm border-r border-b border-rule bg-paper flex flex-col gap-3xs"
                    >
                      <div className="flex items-center justify-between gap-xs">
                        <span className="text-xs text-muted truncate">
                          {humanizeIdentifier(metric.name)}
                        </span>
                        <span
                          className={`ct-measure text-xs ${
                            metric.passed ? "text-success" : "text-error"
                          }`}
                        >
                          {metric.passed ? "PASS" : "FAIL"}
                        </span>
                      </div>
                      <span className="ct-measure text-md font-medium text-ink">
                        {Number.isInteger(metric.value)
                          ? metric.value
                          : metric.value.toFixed(2)}{" "}
                        <span className="text-xs text-muted-2 font-normal">
                          {metric.unit}
                        </span>
                      </span>
                      <span className="ct-measure text-xs text-muted-2 truncate">
                        target {metric.threshold}
                      </span>
                    </div>
                  ))}
                </div>
              </div>
            ) : null}
          </div>
        ) : null}
      </CtStateFrame>
    </section>
  );
}
