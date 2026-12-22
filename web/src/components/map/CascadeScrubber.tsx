"use client";

import { useCallback, useEffect, useRef } from "react";
import type {
  BranchSnapshot,
  CascadeCompareMode,
  ScrubberSpeed,
  StreamConnectionState,
} from "@/types/control-tower";
import {
  CASCADE_BUCKETS,
  CASCADE_BUCKET_COUNT,
  CASCADE_STEP_HOURS,
  clampBucketIndex,
  type CascadeTelemetrySummary,
} from "@/lib/cascade-model";
import type { TimelineSimEvent } from "@/lib/v21-theatre";
import { CtButton } from "@/components/ui/Primitives";

export interface CascadeScrubberProps {
  bucketIndex: number;
  onBucketChange: (nextBucket: number) => void;
  isPlaying: boolean;
  onTogglePlay: () => void;
  speedMultiplier?: ScrubberSpeed;
  onSpeedChange?: (speed: ScrubberSpeed) => void;
  autoPauseOnEvent?: boolean;
  onToggleAutoPause?: () => void;
  simTimelineEvents?: readonly TimelineSimEvent[];
  activeSimEventId?: string | null;
  onSelectSimEvent?: (item: TimelineSimEvent) => void;
  cascadeMode: CascadeCompareMode;
  onSelectMode: (mode: CascadeCompareMode) => void;
  telemetry: CascadeTelemetrySummary;
  branches: Readonly<Record<string, BranchSnapshot>>;
  hasV1Baseline: boolean;
  hasUnlockMove: boolean;
  streamState: StreamConnectionState;
  selectedScenarioShortTitle: string;
  disruptionsOpen: boolean;
  onToggleDisruptions: () => void;
  onInjectDisruption: () => void;
}

const MODE_TABS: readonly {
  id: CascadeCompareMode;
  label: string;
  shortLabel: string;
}[] = [
  { id: "no_action", label: "Sin Acción", shortLabel: "Sin Acción" },
  { id: "v1", label: "v1", shortLabel: "v1" },
  { id: "fork-1", label: "fork-1", shortLabel: "fork-1" },
  { id: "fork-2", label: "fork-2", shortLabel: "fork-2" },
] as const;

/**
 * Interactive 12-step T+0..T+72 h Cascade Scrubber docked along the bottom
 * perimeter of the 2.5D Iberian WebGL Theatre (D18).
 *
 * Features:
 * - Play / Pause / +/-6 h step / continuous 60 fps pointer drag scrubbing
 * - Integrated 12-bucket watch-hub inventory depletion bars with explicit
 *   HUB-VAL @ T+18h cliff marker
 * - Counterfactual mode switcher (`Sin Acción` | `v1` | `fork-1` | `fork-2`)
 *   with instant switching on cached branches and 1-click backend fork triggers
 */
export function CascadeScrubber({
  bucketIndex,
  onBucketChange,
  isPlaying,
  onTogglePlay,
  speedMultiplier = 1,
  onSpeedChange,
  autoPauseOnEvent = true,
  onToggleAutoPause,
  simTimelineEvents = [],
  activeSimEventId = null,
  onSelectSimEvent,
  cascadeMode,
  onSelectMode,
  telemetry,
  branches,
  hasV1Baseline,
  hasUnlockMove,
  streamState,
  selectedScenarioShortTitle,
  disruptionsOpen,
  onToggleDisruptions,
  onInjectDisruption,
}: CascadeScrubberProps) {
  const trackRef = useRef<HTMLDivElement | null>(null);
  const draggingRef = useRef(false);
  const bucketRef = useRef(bucketIndex);
  bucketRef.current = bucketIndex;

  // Drift-free rAF playback clock across strict 72 h horizon: 0.5x (1360 ms) / 1x (680 ms) / 2x (340 ms)
  useEffect(() => {
    if (!isPlaying) {
      return;
    }
    const stepIntervalMs =
      speedMultiplier === 0.5 ? 1360 : speedMultiplier === 2 ? 340 : 680;
    let rafId = 0;
    let lastAdvanceTs = performance.now();

    const tick = (now: number) => {
      if (!document.hidden && now - lastAdvanceTs >= stepIntervalMs) {
        lastAdvanceTs = now;
        const next = (bucketRef.current + 1) % CASCADE_BUCKET_COUNT;
        onBucketChange(next);
      }
      rafId = window.requestAnimationFrame(tick);
    };

    rafId = window.requestAnimationFrame(tick);
    return () => {
      window.cancelAnimationFrame(rafId);
    };
  }, [isPlaying, speedMultiplier, onBucketChange]);

  const bucketFromClientX = useCallback((clientX: number): number => {
    const el = trackRef.current;
    if (!el) {
      return bucketRef.current;
    }
    const rect = el.getBoundingClientRect();
    if (rect.width <= 0) {
      return bucketRef.current;
    }
    const ratio = Math.max(0, Math.min(1, (clientX - rect.left) / rect.width));
    return clampBucketIndex(Math.round(ratio * (CASCADE_BUCKET_COUNT - 1)));
  }, []);

  const handlePointerDown = (event: React.PointerEvent<HTMLDivElement>) => {
    draggingRef.current = true;
    event.currentTarget.setPointerCapture(event.pointerId);
    const next = bucketFromClientX(event.clientX);
    if (next !== bucketRef.current) {
      onBucketChange(next);
    }
  };

  const handlePointerMove = (event: React.PointerEvent<HTMLDivElement>) => {
    if (!draggingRef.current) {
      return;
    }
    const next = bucketFromClientX(event.clientX);
    if (next !== bucketRef.current) {
      onBucketChange(next);
    }
  };

  const handlePointerUp = (event: React.PointerEvent<HTMLDivElement>) => {
    if (!draggingRef.current) {
      return;
    }
    draggingRef.current = false;
    try {
      event.currentTarget.releasePointerCapture(event.pointerId);
    } catch {
      // Ignore if pointer capture already ended
    }
  };

  const cliffBucket = telemetry.depletionCliffBucketIndex;
  const isAtOrPastCliff =
    cliffBucket !== null && bucketIndex >= cliffBucket && cascadeMode === "no_action";
  const progressPct = (bucketIndex / (CASCADE_BUCKET_COUNT - 1)) * 100;
  const isBusy = streamState === "connecting";

  return (
    <div
      id="cascade-scrubber-slot"
      role="region"
      aria-label="72-hour cascade timeline scrubber and counterfactual branch switcher"
      className="absolute bottom-0 inset-x-0 z-[30] bg-paper border-t border-rule select-none"
    >
      {/* ROW 1: 12-Step Interactive Timeline Track + HUB-VAL Inventory Drain Profile */}
      <div className="px-md pt-xs pb-2xs border-b border-rule">
        <div className="flex items-center gap-sm">
          <span className="ct-measure text-[10px] text-ink-2 shrink-0 flex items-center gap-xs">
            <span className="text-muted hidden sm:inline">
              {telemetry.watchHubId}
            </span>
            <span>T+0h</span>
          </span>

          {/* Pointer-draggable 12-bucket scrubber track */}
          <div
            ref={trackRef}
            onPointerDown={handlePointerDown}
            onPointerMove={handlePointerMove}
            onPointerUp={handlePointerUp}
            onPointerCancel={handlePointerUp}
            className="relative flex-1 h-[24px] flex items-end cursor-ew-resize touch-none"
          >
            {/* Base hairline ruler */}
            <div
              aria-hidden="true"
              className="absolute inset-x-0 bottom-0 h-px bg-rule-2"
            />
            {/* Active progress hairline */}
            <div
              aria-hidden="true"
              className={`absolute left-0 bottom-0 h-[2px] transition-[width] duration-micro ease-ct-out ${
                isAtOrPastCliff
                  ? "bg-error"
                  : cascadeMode === "fork-1" || cascadeMode === "fork-2"
                    ? "bg-success"
                    : "bg-accent-2"
              }`}
              style={{ width: `${progressPct}%` }}
            />

            {/* 12 clickable vertical watch-hub fill bars + tick markers */}
            <div className="relative z-[1] w-full h-full grid grid-cols-12 items-end gap-[3px] pb-[3px]">
              {CASCADE_BUCKETS.map((b) => {
                const metric = telemetry.watchHubSeries[b]!;
                const isSelected = b === bucketIndex;
                const isCliffTick = cliffBucket !== null && b === cliffBucket;
                const barHeightPct = metric.isBanned
                  ? 16
                  : metric.isDepleted
                    ? 12
                    : Math.max(18, Math.round(metric.fillRatio * 100));

                const barColor = metric.isBanned
                  ? "bg-warn/65"
                  : metric.isDepleted
                    ? "bg-error"
                    : metric.fillRatio < 0.44
                      ? "bg-warn"
                      : cascadeMode === "fork-1" || cascadeMode === "fork-2"
                        ? "bg-success/85"
                        : "bg-accent-2/80";

                return (
                  <div
                    key={b}
                    className="relative h-full flex flex-col justify-end items-center"
                  >
                    {/* Explicit T+18h HUB-VAL cliff annotation notch */}
                    {isCliffTick ? (
                      <button
                        type="button"
                        data-testid="scrubber-cliff-marker"
                        onClick={(e) => {
                          e.stopPropagation();
                          onBucketChange(b);
                        }}
                        className="absolute -top-[16px] left-1/2 -translate-x-1/2 px-[4px] py-[1px] bg-error text-paper ct-measure text-[9px] font-medium whitespace-nowrap z-[5] cursor-pointer hover:opacity-90"
                        title={`${telemetry.watchHubId} hits 0 t at T+${b * CASCADE_STEP_HOURS}h`}
                      >
                        {telemetry.watchHubId} 0t · T+{b * CASCADE_STEP_HOURS}h
                      </button>
                    ) : null}

                    {/* Individual bucket fill bar */}
                    <div
                      className={`w-full max-w-[16px] transition-[height,background-color] duration-micro ease-ct-out ${barColor} ${
                        isSelected
                          ? "ring-1 ring-ink opacity-100"
                          : "opacity-65 hover:opacity-95"
                      }`}
                      style={{ height: `${barHeightPct}%` }}
                      title={`${telemetry.watchHubId} @ T+${b * CASCADE_STEP_HOURS}h: ${
                        metric.isBanned
                          ? "BANNED"
                          : `${metric.tonnes.toFixed(1)} t (${Math.round(metric.fillRatio * 100)}%)`
                      }`}
                    />
                  </div>
                );
              })}
            </div>

            {/* ~10 POST /sim/events markers projected across T+0..T+72h */}
            {simTimelineEvents.length > 0 ? (
              <div
                aria-label="Crisis Mode stochastic event markers"
                className="pointer-events-none absolute inset-x-0 top-0 h-[14px] z-[6]"
              >
                {simTimelineEvents.map((item) => {
                  const isActiveEv = activeSimEventId === item.event.event_id;
                  const isPassed = item.bucketIndex <= bucketIndex;
                  const sevBg =
                    item.event.severity === "critical"
                      ? "bg-error border-paper"
                      : item.event.severity === "high"
                        ? "bg-warn border-paper"
                        : "bg-accent-2 border-paper";
                  return (
                    <button
                      key={item.event.event_id}
                      type="button"
                      data-testid={`sim-event-marker-${item.event.sequence}`}
                      onPointerDown={(e) => e.stopPropagation()}
                      onClick={(e) => {
                        e.stopPropagation();
                        onSelectSimEvent?.(item);
                      }}
                      style={{ left: `${item.trackPct}%` }}
                      title={`#${item.event.sequence} T+${item.offsetHours.toFixed(1)}h · ${item.shortLabel} (${item.primaryNodeId}, ${item.event.severity})`}
                      className={`pointer-events-auto absolute top-[-5px] -translate-x-1/2 w-[9px] h-[9px] border rotate-45 transition-transform duration-micro ease-ct-out cursor-pointer hover:scale-125 ${sevBg} ${
                        isActiveEv
                          ? "scale-125 ring-2 ring-ink"
                          : isPassed
                            ? "opacity-100"
                            : "opacity-80"
                      }`}
                    />
                  );
                })}
              </div>
            ) : null}

            {/* Crisp square scrubber playhead */}
            <div
              aria-hidden="true"
              className={`pointer-events-none absolute bottom-[-3px] w-[7px] h-[7px] -translate-x-1/2 border border-paper transition-[left] duration-micro ease-ct-out z-[4] ${
                isAtOrPastCliff
                  ? "bg-error"
                  : cascadeMode === "fork-1" || cascadeMode === "fork-2"
                    ? "bg-success"
                    : "bg-ink"
              }`}
              style={{ left: `${progressPct}%` }}
            />

            {/* Accessible native range input overlaid for keyboard/SR precision */}
            <input
              type="range"
              aria-label="Cascade horizon step (T+0h to T+66h across 72-hour window)"
              aria-valuetext={`T+${bucketIndex * CASCADE_STEP_HOURS} hours (${telemetry.watchHubId}: ${
                telemetry.watchHubCurrent.isBanned
                  ? "banned"
                  : `${telemetry.watchHubCurrent.tonnes.toFixed(0)} tonnes`
              })`}
              min={0}
              max={CASCADE_BUCKET_COUNT - 1}
              step={1}
              value={bucketIndex}
              onChange={(e) => onBucketChange(Number(e.target.value))}
              className="ct-visually-hidden"
            />
          </div>

          <span className="ct-measure text-[10px] text-muted shrink-0 w-[34px] text-right">
            T+72h
          </span>
        </div>
      </div>

      {/* ROW 2: Transport Controls + Counterfactual Switcher + Scenario Trigger */}
      <div className="px-md h-[42px] flex items-center justify-between gap-sm overflow-x-auto">
        {/* Left: Play/Pause + Step Nudges + Active Time Readout */}
        <div className="flex items-center gap-xs shrink-0">
          <button
            type="button"
            onClick={onTogglePlay}
            aria-label={isPlaying ? "Pause 72-hour cascade playback" : "Play 72-hour cascade playback"}
            aria-pressed={isPlaying}
            className="h-[28px] px-xs border border-rule-2 bg-paper-2 hover:bg-paper-3 text-ink text-xs flex items-center gap-2xs cursor-pointer transition-colors duration-micro ease-ct-out"
          >
            {isPlaying ? (
              <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true">
                <rect x="1.5" y="1" width="2.5" height="8" fill="currentColor" />
                <rect x="6" y="1" width="2.5" height="8" fill="currentColor" />
              </svg>
            ) : (
              <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true">
                <polygon points="2,1 9,5 2,9" fill="currentColor" />
              </svg>
            )}
            <span className="ct-measure text-[11px]">
              {isPlaying ? "Pause" : "Play"}
            </span>
          </button>

          <div className="hidden sm:flex items-stretch h-[28px] border border-rule">
            <button
              type="button"
              onClick={() => onBucketChange(Math.max(0, bucketIndex - 1))}
              disabled={bucketIndex <= 0}
              aria-label="Step back 6 hours"
              className="px-[6px] ct-measure text-[11px] text-ink-2 hover:bg-paper-2 disabled:opacity-40 cursor-pointer disabled:cursor-not-allowed"
            >
              -6h
            </button>
            <button
              type="button"
              onClick={() =>
                onBucketChange(Math.min(CASCADE_BUCKET_COUNT - 1, bucketIndex + 1))
              }
              disabled={bucketIndex >= CASCADE_BUCKET_COUNT - 1}
              aria-label="Step forward 6 hours"
              className="px-[6px] border-l border-rule ct-measure text-[11px] text-ink-2 hover:bg-paper-2 disabled:opacity-40 cursor-pointer disabled:cursor-not-allowed"
            >
              +6h
            </button>
          </div>

          {/* Speed selector: 0.5x / 1x / 2x for comfortable 72 h cascade inspection */}
          <div
            role="group"
            aria-label="Cascade playback speed"
            className="inline-flex items-stretch h-[28px] border border-rule"
          >
            {([0.5, 1, 2] as const).map((sp, idx) => {
              const active = speedMultiplier === sp;
              return (
                <button
                  key={sp}
                  type="button"
                  data-testid={`scrubber-speed-${sp}`}
                  aria-pressed={active}
                  onClick={() => onSpeedChange?.(sp)}
                  className={`px-[6px] ct-measure text-[10px] transition-colors duration-micro ease-ct-out cursor-pointer ${
                    idx > 0 ? "border-l border-rule" : ""
                  } ${
                    active
                      ? "bg-paper-2 text-ink font-medium"
                      : "bg-paper-3 text-muted hover:text-ink"
                  }`}
                >
                  {sp}x
                </button>
              );
            })}
          </div>

          {simTimelineEvents.length > 0 && onToggleAutoPause ? (
            <button
              type="button"
              data-testid="scrubber-autopause-toggle"
              aria-pressed={autoPauseOnEvent}
              onClick={onToggleAutoPause}
              title="Auto-pause scrubber when crossing a crisis event until you Approve & Fork or Reject"
              className={`h-[28px] px-[6px] border ct-measure text-[10px] whitespace-nowrap cursor-pointer transition-colors duration-micro ease-ct-out ${
                autoPauseOnEvent
                  ? "border-warn bg-warn-soft text-warn"
                  : "border-rule bg-paper-3 text-muted hover:text-ink"
              }`}
            >
              Auto-pause {autoPauseOnEvent ? "ON" : "OFF"}
            </button>
          ) : null}

          <span
            data-testid="scrubber-time-readout"
            className={`ct-measure text-xs font-medium min-w-[46px] ${
              isAtOrPastCliff
                ? "text-error"
                : cascadeMode === "fork-1" || cascadeMode === "fork-2"
                  ? "text-success"
                  : "text-ink"
            }`}
          >
            T+{bucketIndex * CASCADE_STEP_HOURS}h
          </span>
        </div>

        {/* Center: Counterfactual Mode Switcher (Sin Acción | v1 | fork-1 | fork-2) */}
        <div
          role="group"
          aria-label="Counterfactual branch comparison"
          className="flex items-stretch h-[28px] border border-rule-2 bg-paper-3 shrink-0"
        >
          {MODE_TABS.map((tab, idx) => {
            const isActive = cascadeMode === tab.id;
            const branchSnap = tab.id === "no_action" ? null : branches[tab.id];
            const isComputed = tab.id === "no_action" || Boolean(branchSnap);

            const canTrigger =
              tab.id === "no_action" ||
              tab.id === "v1" ||
              (tab.id === "fork-1" && hasV1Baseline) ||
              (tab.id === "fork-2" && (Boolean(branchSnap) || (hasV1Baseline && hasUnlockMove)));

            const activeClasses =
              tab.id === "no_action"
                ? "bg-error-soft text-error border-b-2 border-b-error"
                : tab.id === "v1"
                  ? "bg-accent-2-soft text-accent-2 border-b-2 border-b-accent-2"
                  : "bg-success-soft text-success border-b-2 border-b-success";

            const tooltip =
              tab.id === "no_action"
                ? "Unmitigated 72 h cascade (shows HUB-VAL cliff at T+18h)"
                : tab.id === "v1"
                  ? isComputed
                    ? "Switch to v1 baseline MILP"
                    : "Run v1 baseline MILP"
                  : tab.id === "fork-1"
                    ? isComputed
                      ? "Switch to fork-1 with Ghost v1 spatial diff"
                      : hasV1Baseline
                        ? "Fork v1 at evidence_join: ban HUB-VAL (<300 ms)"
                        : "Run v1 first to enable fork-1"
                    : isComputed
                      ? "Switch to fork-2 Unlock Move branch"
                      : hasV1Baseline && hasUnlockMove
                        ? "Fork v1 at evidence_join: apply top Unlock Move (<300 ms)"
                        : "Run v1 first to unlock fork-2";

            return (
              <button
                key={tab.id}
                type="button"
                data-testid={`cascade-mode-${tab.id}`}
                aria-pressed={isActive}
                disabled={!canTrigger || isBusy}
                onClick={() => onSelectMode(tab.id)}
                title={tooltip}
                className={`px-xs ct-measure text-[11px] font-medium flex items-center gap-[5px] transition-colors duration-micro ease-ct-out cursor-pointer disabled:opacity-40 disabled:cursor-not-allowed ${
                  idx > 0 ? "border-l border-rule" : ""
                } ${
                  isActive
                    ? activeClasses
                    : isComputed
                      ? "bg-transparent text-ink-2 hover:bg-paper-2 hover:text-ink"
                      : "bg-transparent text-muted hover:bg-paper-2 hover:text-ink-2"
                }`}
              >
                <span
                  aria-hidden="true"
                  className={`w-[5px] h-[5px] ${
                    tab.id === "no_action"
                      ? "bg-error"
                      : isComputed
                        ? tab.id === "v1"
                          ? "bg-accent-2"
                          : "bg-success"
                        : "bg-rule-2"
                  }`}
                />
                <span>{tab.shortLabel}</span>
              </button>
            );
          })}
        </div>

        {/* Right: Disruptions Drawer + Inject Action */}
        <div className="flex items-center gap-xs shrink-0">
          <CtButton
            onClick={onToggleDisruptions}
            aria-expanded={disruptionsOpen}
            className="!min-h-[28px] !py-0 !px-xs !text-xs"
          >
            Disruptions: {selectedScenarioShortTitle}
          </CtButton>
          {!disruptionsOpen ? (
            <CtButton
              variant="primary"
              onClick={onInjectDisruption}
              loading={streamState === "connecting"}
              className="!min-h-[28px] !py-0 !px-sm !text-xs"
            >
              Inject
            </CtButton>
          ) : null}
        </div>
      </div>
    </div>
  );
}
