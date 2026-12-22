"use client";

import { useEffect } from "react";
import type { CascadeCompareMode } from "@/types/control-tower";
import { CASCADE_BUCKET_COUNT, CASCADE_STEP_HOURS } from "@/lib/cascade-model";
import type { Compare2x2Quadrant } from "@/lib/v21-theatre";
import { CtButton } from "@/components/ui/Primitives";

const EUR_FMT = new Intl.NumberFormat("en-IE", {
  style: "currency",
  currency: "EUR",
  maximumFractionDigits: 0,
});

function formatSigned(val: number): string {
  const abs = EUR_FMT.format(Math.abs(Math.round(val)));
  if (val < -0.5) {
    return `-${abs}`;
  }
  if (val > 0.5) {
    return `+${abs}`;
  }
  return "€0";
}

export interface Compare2x2ModalProps {
  open: boolean;
  onClose: () => void;
  quadrants: readonly Compare2x2Quadrant[];
  bucketIndex: number;
  scenarioTitle: string;
  seed: number;
  hasV1Baseline: boolean;
  hasUnlockMove: boolean;
  onActivateMode: (mode: CascadeCompareMode) => void;
}

function QuadrantSparkline({
  quadrant,
  bucketIndex,
}: {
  quadrant: Compare2x2Quadrant;
  bucketIndex: number;
}) {
  const w = 220;
  const h = 44;
  const pad = 4;
  const maxVal = Math.max(1, ...quadrant.noActionCurve, ...quadrant.bleedCurve);
  const xFor = (i: number) => pad + (i / Math.max(1, CASCADE_BUCKET_COUNT - 1)) * (w - pad * 2);
  const yFor = (v: number) => pad + (h - pad * 2) - (Math.max(0, v) / maxVal) * (h - pad * 2);

  const ghostPts = quadrant.noActionCurve
    .map((v, i) => `${xFor(i).toFixed(1)},${yFor(v).toFixed(1)}`)
    .join(" ");
  const livePts = quadrant.bleedCurve
    .map((v, i) => `${xFor(i).toFixed(1)},${yFor(v).toFixed(1)}`)
    .join(" ");

  const strokeColor =
    quadrant.mode === "no_action"
      ? "var(--color-error)"
      : quadrant.mode === "v1"
        ? "var(--color-accent-2)"
        : quadrant.status === "INFEASIBLE"
          ? "var(--color-warn)"
          : "var(--color-success)";

  const cx = xFor(bucketIndex);
  const cy = yFor(quadrant.currentBleedEur);

  return (
    <svg
      viewBox={`0 0 ${w} ${h}`}
      className="w-full h-[44px] overflow-visible"
      role="img"
      aria-label={`${quadrant.title} 72-hour cumulative exposure curve`}
    >
      <line
        x1={pad}
        y1={h - pad}
        x2={w - pad}
        y2={h - pad}
        stroke="var(--color-rule-2)"
        strokeWidth="0.75"
      />
      {quadrant.mode !== "no_action" ? (
        <polyline
          fill="none"
          stroke="var(--color-error)"
          strokeWidth="1.1"
          strokeDasharray="3 3"
          opacity="0.5"
          points={ghostPts}
        />
      ) : null}
      <polyline
        fill="none"
        stroke={strokeColor}
        strokeWidth="1.9"
        points={livePts}
      />
      <line
        x1={cx}
        y1={0}
        x2={cx}
        y2={h}
        stroke="var(--color-ink)"
        strokeWidth="0.9"
        opacity="0.45"
      />
      <rect
        x={cx - 2.5}
        y={cy - 2.5}
        width="5"
        height="5"
        fill={strokeColor}
      />
    </svg>
  );
}

/**
 * Technical-Brutalist 2x2 Ghost-vs-Fork Counterfactual Comparison overlay.
 * Renders Sin Acción, v1 Baseline, fork-1 Constraint, and fork-2 Unlock side by
 * side at the active T+XXh bucket with 1-click branch activation.
 */
export function Compare2x2Modal({
  open,
  onClose,
  quadrants,
  bucketIndex,
  scenarioTitle,
  seed,
  hasV1Baseline,
  hasUnlockMove,
  onActivateMode,
}: Compare2x2ModalProps) {
  useEffect(() => {
    if (!open) {
      return;
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.stopPropagation();
        onClose();
      }
    };
    window.addEventListener("keydown", onKeyDown, true);
    return () => window.removeEventListener("keydown", onKeyDown, true);
  }, [open, onClose]);

  if (!open) {
    return null;
  }

  const hours = bucketIndex * CASCADE_STEP_HOURS;

  return (
    <div
      data-testid="compare-2x2-modal"
      role="dialog"
      aria-modal="true"
      aria-label="2x2 Ghost-vs-Fork counterfactual comparison"
      className="fixed inset-0 z-[410] bg-paper-3/88 backdrop-blur-sm p-md flex items-center justify-center"
    >
      <div className="ct-ticks w-full max-w-[1160px] max-h-[90vh] bg-paper border border-rule-2 flex flex-col overflow-hidden">
        {/* Header */}
        <div className="px-md py-sm border-b border-rule bg-paper-2 flex flex-wrap items-center justify-between gap-sm shrink-0">
          <div className="min-w-0">
            <div className="flex items-center gap-xs flex-wrap">
              <h2 className="text-sm font-medium text-ink">
                2×2 Ghost-vs-Fork Counterfactual Matrix
              </h2>
              <span className="ct-measure text-[10px] px-[5px] py-[1px] border border-accent-2 bg-accent-2-soft text-accent-2">
                T+{hours}h / 72h
              </span>
              <span className="ct-measure text-[10px] text-muted">
                seed:{seed}
              </span>
            </div>
            <p className="text-xs text-muted mt-[2px] truncate">
              {scenarioTitle} · Dashed red = Sin Acción Ghost · Solid = active branch
            </p>
          </div>

          <CtButton variant="default" onClick={onClose}>
            Close (Esc)
          </CtButton>
        </div>

        {/* 2x2 Hairline Grid */}
        <div className="flex-1 min-h-0 overflow-y-auto grid grid-cols-1 md:grid-cols-2 divide-y md:divide-y-0 bg-paper">
          {quadrants.map((q, idx) => {
            const borderClasses = `${idx % 2 === 1 ? "md:border-l border-rule" : ""} ${
              idx >= 2 ? "md:border-t border-rule" : ""
            }`;
            const canTrigger =
              q.mode === "no_action" ||
              q.mode === "v1" ||
              (q.mode === "fork-1" && hasV1Baseline) ||
              (q.mode === "fork-2" && (q.computed || (hasV1Baseline && hasUnlockMove)));

            const toneClass =
              q.mode === "no_action"
                ? "text-error"
                : q.status === "INFEASIBLE"
                  ? "text-warn"
                  : q.mode === "v1"
                    ? "text-accent-2"
                    : q.computed
                      ? "text-success"
                      : "text-muted";

            return (
              <section
                key={q.mode}
                data-testid={`compare-2x2-quadrant-${q.mode}`}
                className={`p-md flex flex-col gap-sm ${borderClasses} ${
                  q.isActive ? "bg-paper-2" : "bg-paper"
                }`}
              >
                <div className="flex items-start justify-between gap-sm">
                  <div className="min-w-0">
                    <div className="flex items-center gap-xs flex-wrap">
                      <span className={`ct-measure text-xs font-medium ${toneClass}`}>
                        {q.title}
                      </span>
                      {q.isActive ? (
                        <span className="ct-measure text-[9px] uppercase px-[4px] py-[1px] border border-accent bg-accent text-accent-ink">
                          ACTIVE
                        </span>
                      ) : null}
                    </div>
                    <p className="text-[11px] text-muted mt-[2px]">
                      {q.subtitle}
                    </p>
                  </div>
                  <span
                    className={`ct-measure text-[10px] uppercase px-[5px] py-[1px] border shrink-0 ${
                      !q.computed
                        ? "border-rule-2 text-muted"
                        : q.status === "INFEASIBLE"
                          ? "border-warn bg-warn-soft text-warn"
                          : q.mode === "no_action"
                            ? "border-error bg-error-soft text-error"
                            : "border-success bg-success-soft text-success"
                    }`}
                  >
                    {q.status}
                  </span>
                </div>

                {/* Scale-jump exposure hero + delta */}
                <div className="flex items-baseline justify-between gap-sm">
                  <div>
                    <span className="block ct-measure text-[9.5px] uppercase text-muted">
                      72h Horizon Exposure
                    </span>
                    <span
                      className={`ct-measure text-2xl font-medium tracking-tight ${toneClass}`}
                    >
                      {q.computed ? EUR_FMT.format(q.horizonTotalEur) : "Not forked"}
                    </span>
                  </div>
                  <div className="text-right">
                    <span className="block ct-measure text-[9.5px] uppercase text-muted">
                      @ T+{hours}h
                    </span>
                    <span className="ct-measure text-sm font-medium text-ink-2">
                      {q.computed ? EUR_FMT.format(q.currentBleedEur) : "—"}
                    </span>
                    {q.computed && q.deltaVsV1Eur !== null ? (
                      <span
                        className={`block ct-measure text-[11px] font-medium ${
                          q.deltaVsV1Eur < 0 ? "text-success" : "text-warn"
                        }`}
                      >
                        {formatSigned(q.deltaVsV1Eur)} vs v1
                      </span>
                    ) : q.computed && q.mode !== "no_action" ? (
                      <span className="block ct-measure text-[11px] text-success">
                        {formatSigned(q.deltaVsNoActionEur)} vs Base
                      </span>
                    ) : null}
                  </div>
                </div>

                {/* Bleed sparkline */}
                <div className="border border-rule bg-paper-3 px-xs py-xs">
                  <QuadrantSparkline quadrant={q} bucketIndex={bucketIndex} />
                </div>

                {/* 4-column compact telemetry ledger */}
                <dl className="grid grid-cols-4 divide-x divide-rule border border-rule bg-paper-3 text-[11px]">
                  <div className="px-xs py-[5px]">
                    <dt className="ct-measure text-[9px] uppercase text-muted-2">
                      {q.watchHubId}
                    </dt>
                    <dd
                      className={`ct-measure font-medium ${
                        q.watchHubBanned
                          ? "text-warn"
                          : q.watchHubDepleted
                            ? "text-error"
                            : "text-ink"
                      }`}
                    >
                      {q.watchHubBanned
                        ? "BYPASS"
                        : q.watchHubDepleted
                          ? "0t CLIFF"
                          : `${q.watchHubTonnes.toFixed(0)}t`}
                    </dd>
                  </div>
                  <div className="px-xs py-[5px]">
                    <dt className="ct-measure text-[9px] uppercase text-muted-2">
                      Delay
                    </dt>
                    <dd className="ct-measure font-medium text-ink">
                      {q.computed ? `${q.delayHours.toFixed(1)}h` : "—"}
                    </dd>
                  </div>
                  <div className="px-xs py-[5px]">
                    <dt className="ct-measure text-[9px] uppercase text-muted-2">
                      Scope 3
                    </dt>
                    <dd className="ct-measure font-medium text-ink">
                      {q.computed ? `${q.scope3Tco2e.toFixed(1)}t` : "—"}
                    </dd>
                  </div>
                  <div className="px-xs py-[5px]">
                    <dt className="ct-measure text-[9px] uppercase text-muted-2">
                      Fork SLA
                    </dt>
                    <dd className="ct-measure font-medium text-accent-2">
                      {q.zeroRecompute
                        ? q.latencyMs !== null
                          ? `${Math.round(q.latencyMs)}ms`
                          : "0 SQL/RAG"
                        : "Baseline"}
                    </dd>
                  </div>
                </dl>

                {/* Action footer */}
                <div className="flex items-center justify-between gap-xs pt-2xs border-t border-rule mt-auto">
                  <span className="ct-measure text-[10px] text-muted truncate">
                    {q.bannedNodeIds.length > 0
                      ? `Ghost diff: BAN ${q.bannedNodeIds.join(", ")}`
                      : q.cliffsTriggered > 0
                        ? `${q.cliffsTriggered} VIP cliff triggered`
                        : "Zero VIP stoppage cliffs"}
                  </span>
                  <CtButton
                    variant={q.isActive ? "default" : "primary"}
                    disabled={!canTrigger}
                    onClick={() => {
                      onActivateMode(q.mode);
                      onClose();
                    }}
                    className="!min-h-[26px] !text-xs !px-sm"
                  >
                    {q.isActive
                      ? "Inspecting"
                      : q.computed
                        ? `Switch to ${q.mode === "no_action" ? "Sin Acción" : q.mode}`
                        : `Compute ${q.mode}`}
                  </CtButton>
                </div>
              </section>
            );
          })}
        </div>
      </div>
    </div>
  );
}
