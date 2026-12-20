"use client";

import type { CascadeTelemetrySummary } from "@/lib/cascade-model";
import { CASCADE_BUCKET_COUNT, CASCADE_STEP_HOURS } from "@/lib/cascade-model";

const EUR_FORMATTER = new Intl.NumberFormat("en-IE", {
  style: "currency",
  currency: "EUR",
  maximumFractionDigits: 0,
});

function formatSignedEur(delta: number): string {
  const abs = EUR_FORMATTER.format(Math.abs(Math.round(delta)));
  if (delta < -0.5) {
    return `-${abs}`;
  }
  if (delta > 0.5) {
    return `+${abs}`;
  }
  return "€0";
}

export interface BleedHudProps {
  telemetry: CascadeTelemetrySummary;
  scenarioCode: string;
  scenarioCorridor: string;
  /** Optional click handler to jump the CascadeScrubber directly to a cliff bucket. */
  onJumpToBucket?: (bucketIndex: number) => void;
}

/**
 * Technical-Brutalist oversized Financial Bleed HUD anchored top-left over the
 * 2.5D Iberian WebGL theatre (D18 + frontend-design-taste).
 *
 * Uses deliberate typographic scale jump (10px monospace metadata stacked above
 * a 44-52px tabular-nums EUR hero figure), an inline 12-step cumulative bleed
 * sparkline (Sin Acción vs active branch), and a 3-column hairline footer.
 */
export function BleedHud({
  telemetry,
  scenarioCode,
  scenarioCorridor,
  onJumpToBucket,
}: BleedHudProps) {
  const {
    mode,
    modeShortLabel,
    bucketIndex,
    bucketHours,
    watchHubId,
    watchHubCurrent,
    depletionCliffBucketIndex,
    vipCliffBucketIndex,
    noActionBleedCurve,
    activeBleedCurve,
    currentBleedEur,
    horizonTotalEur,
    deltaVsNoActionEur,
    deltaVsV1Eur,
    totalDelayHours,
    totalScope3Tco2e,
    cliffsTriggeredCount,
    status,
    latencyMs,
    recomputedEvidenceCalls,
    alerts,
  } = telemetry;

  const isNoAction = mode === "no_action";
  const isForked = mode === "fork-1" || mode === "fork-2";
  const isInfeasible = status === "INFEASIBLE";

  const heroToneClass =
    isNoAction || isInfeasible
      ? "text-error"
      : deltaVsV1Eur !== null && deltaVsV1Eur < -1000
        ? "text-success"
        : isForked
          ? "text-success"
          : "text-ink";

  const modeBadgeClass =
    isNoAction
      ? "text-error border-error bg-error-soft"
      : isInfeasible
        ? "text-warn border-warn bg-warn-soft"
        : isForked
          ? "text-success border-success bg-success-soft"
          : "text-accent-2 border-accent-2 bg-accent-2-soft";

  // Build razor-sharp SVG cumulative bleed sparkline coordinates (240 x 42 viewBox)
  const svgW = 240;
  const svgH = 42;
  const padX = 4;
  const padTop = 5;
  const padBottom = 5;
  const plotW = svgW - padX * 2;
  const plotH = svgH - padTop - padBottom;

  const maxY = Math.max(
    1,
    ...noActionBleedCurve,
    ...activeBleedCurve,
  );
  const xFor = (idx: number) =>
    padX + (idx / Math.max(1, CASCADE_BUCKET_COUNT - 1)) * plotW;
  const yFor = (val: number) =>
    padTop + plotH - (Math.max(0, val) / maxY) * plotH;

  const noActionPoints = noActionBleedCurve
    .map((val, idx) => `${xFor(idx).toFixed(1)},${yFor(val).toFixed(1)}`)
    .join(" ");
  const activePoints = activeBleedCurve
    .map((val, idx) => `${xFor(idx).toFixed(1)},${yFor(val).toFixed(1)}`)
    .join(" ");

  const cursorX = xFor(bucketIndex);
  const cursorY = yFor(currentBleedEur);
  const activeStrokeColor = isNoAction
    ? "var(--color-error)"
    : isInfeasible
      ? "var(--color-warn)"
      : isForked
        ? "var(--color-success)"
        : "var(--color-accent-2)";

  const primaryDelta =
    deltaVsV1Eur !== null && Math.abs(deltaVsV1Eur) >= 1
      ? { label: "vs v1", value: deltaVsV1Eur }
      : !isNoAction && Math.abs(deltaVsNoActionEur) >= 1
        ? { label: "vs Sin Acción", value: deltaVsNoActionEur }
        : null;

  return (
    <section
      id="bleed-hud-slot"
      aria-label="Live financial bleed telemetry HUD"
      className="ct-ticks absolute top-md left-md z-[30] w-[284px] xl:w-[312px] bg-paper border border-rule-2 select-none"
    >
      {/* Top Utilitarian Micro-Meta Rail */}
      <div className="flex items-center justify-between gap-xs px-sm py-2xs border-b border-rule bg-paper-3">
        <div className="flex items-center gap-xs min-w-0">
          <span
            className={`ct-measure text-[10px] font-medium px-2xs py-[1px] border uppercase tracking-[0.06em] shrink-0 ${modeBadgeClass}`}
          >
            {modeShortLabel}
          </span>
          <span className="ct-measure text-[11px] text-ink shrink-0">
            T+{bucketHours}h
          </span>
        </div>

        <div className="flex items-center gap-xs shrink-0">
          {latencyMs !== null && isForked ? (
            <span
              data-testid="bleed-hud-fork-latency"
              className={`ct-measure text-[10px] ${
                latencyMs <= 300 ? "text-success" : "text-warn"
              }`}
              title={`Checkpoint fork latency (${recomputedEvidenceCalls ?? 0} SQL/RAG recalls)`}
            >
              {Math.round(latencyMs)} ms · {recomputedEvidenceCalls ?? 0} SQL/RAG
            </span>
          ) : (
            <span className="ct-measure text-[10px] text-error">
              {scenarioCode}
            </span>
          )}
        </div>
      </div>

      {/* Heroic Scale-Jump Financial Bleed Readout */}
      <div className="px-sm pt-sm pb-xs">
        <div className="flex items-baseline justify-between gap-xs">
          <span className="ct-measure text-[10px] uppercase tracking-[0.08em] text-ink-2">
            Cumulative bleed @ T+{bucketHours}h
          </span>
          <span className="ct-measure text-[10px] text-ink-2">
            72h {EUR_FORMATTER.format(horizonTotalEur)}
          </span>
        </div>

        <div className="mt-2xs flex items-baseline justify-between gap-xs">
          <output
            data-testid="bleed-hud-hero-value"
            aria-live="polite"
            className={`ct-measure text-[2.625rem] xl:text-[3rem] font-medium leading-[0.92] tracking-[-0.04em] transition-colors duration-micro ease-ct-out ${heroToneClass}`}
          >
            {EUR_FORMATTER.format(currentBleedEur)}
          </output>
        </div>

        {/* Counterfactual Delta Line */}
        <div className="mt-xs flex items-center justify-between gap-xs min-h-[16px]">
          <span className="text-[11px] text-muted truncate">
            {scenarioCorridor}
          </span>
          {primaryDelta ? (
            <span
              data-testid="bleed-hud-delta"
              className={`ct-measure text-[11px] font-medium shrink-0 ${
                primaryDelta.value < 0 ? "text-success" : "text-error"
              }`}
            >
              {formatSignedEur(primaryDelta.value)} {primaryDelta.label}
            </span>
          ) : (
            <span className="ct-measure text-[10px] text-error shrink-0">
              UNMITIGATED
            </span>
          )}
        </div>

        {/* 12-Step Cumulative Bleed Sparkline (Sin Acción dashed vs active branch solid) */}
        <div className="mt-xs pt-xs border-t border-rule">
          <svg
            viewBox={`0 0 ${svgW} ${svgH}`}
            className="w-full h-[42px] overflow-visible"
            role="img"
            aria-label={`Cumulative bleed curve from T+0h to T+72h comparing Sin Acción against ${modeShortLabel}`}
          >
            {/* Subtle horizontal mid/top hairlines */}
            <line
              x1={padX}
              y1={padTop}
              x2={svgW - padX}
              y2={padTop}
              stroke="var(--color-rule)"
              strokeWidth="0.75"
            />
            <line
              x1={padX}
              y1={padTop + plotH}
              x2={svgW - padX}
              y2={padTop + plotH}
              stroke="var(--color-rule-2)"
              strokeWidth="0.75"
            />

            {/* T+18h HUB-VAL cliff reference tick */}
            {depletionCliffBucketIndex !== null ? (
              <line
                x1={xFor(depletionCliffBucketIndex)}
                y1={padTop}
                x2={xFor(depletionCliffBucketIndex)}
                y2={padTop + plotH}
                stroke="var(--color-error)"
                strokeWidth="0.85"
                strokeDasharray="2 2"
                opacity="0.65"
              />
            ) : null}

            {/* T+36h VIP stoppage cliff reference tick */}
            {vipCliffBucketIndex !== null ? (
              <line
                x1={xFor(vipCliffBucketIndex)}
                y1={padTop}
                x2={xFor(vipCliffBucketIndex)}
                y2={padTop + plotH}
                stroke="var(--color-warn)"
                strokeWidth="0.85"
                strokeDasharray="2 2"
                opacity="0.55"
              />
            ) : null}

            {/* Dashed Sin Acción baseline reference curve */}
            {!isNoAction ? (
              <polyline
                fill="none"
                stroke="var(--color-error)"
                strokeWidth="1.2"
                strokeDasharray="3 3"
                opacity="0.55"
                points={noActionPoints}
              />
            ) : null}

            {/* Solid active-mode cumulative bleed curve */}
            <polyline
              fill="none"
              stroke={activeStrokeColor}
              strokeWidth="2"
              points={activePoints}
            />

            {/* Active scrubber vertical crosshair + vertex */}
            <line
              x1={cursorX}
              y1={0}
              x2={cursorX}
              y2={svgH}
              stroke="var(--color-ink)"
              strokeWidth="1"
              opacity="0.5"
            />
            <rect
              x={cursorX - 3}
              y={cursorY - 3}
              width="6"
              height="6"
              fill={activeStrokeColor}
              stroke="var(--color-paper)"
              strokeWidth="1"
            />
          </svg>
        </div>
      </div>

      {/* Active Cliff / Bypass Alert Strip (renders only when triggered) */}
      {alerts.length > 0 ? (
        <div className="border-t border-rule divide-y divide-rule bg-paper-3">
          {alerts.slice(0, 2).map((alert) => {
            const borderTone =
              alert.tone === "error"
                ? "border-l-error text-error"
                : alert.tone === "warn"
                  ? "border-l-warn text-warn"
                  : alert.tone === "success"
                    ? "border-l-success text-success"
                    : "border-l-accent-2 text-accent-2";
            const interactive = Boolean(onJumpToBucket);
            return interactive ? (
              <button
                key={alert.id}
                type="button"
                onClick={() => onJumpToBucket?.(alert.bucketIndex)}
                className={`w-full text-left px-sm py-2xs border-l-2 ct-measure text-[10px] tracking-[0.02em] truncate hover:bg-paper-2 transition-colors duration-micro ease-ct-out cursor-pointer ${borderTone}`}
                title={`Jump to T+${alert.bucketIndex * CASCADE_STEP_HOURS}h`}
              >
                {alert.label}
              </button>
            ) : (
              <div
                key={alert.id}
                className={`px-sm py-2xs border-l-2 ct-measure text-[10px] tracking-[0.02em] truncate ${borderTone}`}
              >
                {alert.label}
              </div>
            );
          })}
        </div>
      ) : null}

      {/* 3-Column Hairline Telemetry Footer */}
      <div className="grid grid-cols-3 divide-x divide-rule border-t border-rule bg-paper">
        <div className="px-xs py-2xs">
          <p className="ct-measure text-[9px] uppercase tracking-[0.06em] text-muted">
            {watchHubId}
          </p>
          <p
            data-testid="bleed-hud-watch-hub"
            className={`ct-measure text-xs font-medium mt-[1px] ${
              watchHubCurrent.isBanned
                ? "text-warn"
                : watchHubCurrent.isDepleted
                  ? "text-error"
                  : watchHubCurrent.fillRatio < 0.44
                    ? "text-warn"
                    : isForked
                      ? "text-success"
                      : "text-accent-2"
            }`}
          >
            {watchHubCurrent.isBanned
              ? "BANNED"
              : watchHubCurrent.isDepleted
                ? "0 t CLIFF"
                : `${watchHubCurrent.tonnes.toFixed(0)} t`}
          </p>
        </div>

        <div className="px-xs py-2xs">
          <p className="ct-measure text-[9px] uppercase tracking-[0.06em] text-muted">
            Delay / Cliff
          </p>
          <p
            className={`ct-measure text-xs font-medium mt-[1px] ${
              isInfeasible
                ? "text-warn"
                : cliffsTriggeredCount > 0
                  ? "text-error"
                  : totalDelayHours > 0
                    ? "text-warn"
                    : "text-ink-2"
            }`}
          >
            {isInfeasible
              ? "IIS"
              : cliffsTriggeredCount > 0
                ? `${cliffsTriggeredCount} CLIFF`
                : `${totalDelayHours.toFixed(1)} h`}
          </p>
        </div>

        <div className="px-xs py-2xs">
          <p className="ct-measure text-[9px] uppercase tracking-[0.06em] text-muted">
            Scope 3
          </p>
          <p className="ct-measure text-xs font-medium text-ink-2 mt-[1px]">
            {isInfeasible ? "—" : `${totalScope3Tco2e.toFixed(1)} t`}
          </p>
        </div>
      </div>
    </section>
  );
}
