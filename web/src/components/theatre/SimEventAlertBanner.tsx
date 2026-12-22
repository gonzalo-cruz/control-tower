"use client";

import type { TimelineSimEvent } from "@/lib/v21-theatre";

export interface SimEventAlertBannerProps {
  activeItem: TimelineSimEvent;
  autoPaused: boolean;
  onResumeCascade: () => void;
  onDismiss: () => void;
  onInspectRecommendation: () => void;
}

/**
 * Live alert toast triggered when the 72 h Cascade Scrubber crosses a
 * deterministic `POST /sim/events` timestamp. Spotlights the affected Iberian
 * hub/corridor and invites the operator to Approve & Fork or Reject.
 */
export function SimEventAlertBanner({
  activeItem,
  autoPaused,
  onResumeCascade,
  onDismiss,
  onInspectRecommendation,
}: SimEventAlertBannerProps) {
  const { event, offsetHours, primaryNodeId, shortLabel } = activeItem;
  const isCritical = event.severity === "critical";

  return (
    <div
      data-testid="sim-event-live-alert"
      role="alert"
      aria-live="assertive"
      className={`ct-ticks absolute top-[54px] left-[316px] xl:left-[344px] z-[35] w-[320px] xl:w-[356px] bg-paper border ${
        isCritical ? "border-error" : "border-warn"
      }`}
    >
      <div
        className={`px-sm py-[5px] border-b flex items-center justify-between gap-xs ${
          isCritical
            ? "border-error bg-error-soft text-error"
            : "border-warn bg-warn-soft text-warn"
        }`}
      >
        <div className="flex items-center gap-xs min-w-0">
          <span className="ct-measure text-[10px] font-medium uppercase tracking-[0.06em] truncate">
            EVENT #{event.sequence} · T+{offsetHours.toFixed(1)}h · {shortLabel}
          </span>
        </div>
        <span className="ct-measure text-[10px] uppercase shrink-0">
          {event.severity} ({Math.round(event.severity_score)}%)
        </span>
      </div>

      <div className="px-sm py-xs flex flex-col gap-2xs">
        <div className="flex items-center justify-between gap-xs">
          <span className="text-xs font-medium text-ink">
            {primaryNodeId} · {event.affected_modes.join("/")}
          </span>
          <span className="ct-measure text-[10px] text-accent-2">
            Cl. {event.legal_trigger.clause_id} · {event.duration_hours}h
          </span>
        </div>

        <p className="text-[11px] text-ink-2 leading-snug">
          {event.legal_trigger.title} · proof{" "}
          <span className="ct-measure text-muted">
            sha:{event.telemetry_proof_sha256.slice(0, 8)}
          </span>
        </p>

        <div className="mt-2xs pt-2xs border-t border-rule flex items-center justify-between gap-xs">
          <span className="ct-measure text-[10px] text-warn">
            {autoPaused ? "AUTO-PAUSED · DECIDE CARD" : "LIVE STREAMING"}
          </span>
          <div className="flex items-center gap-2xs">
            <button
              type="button"
              onClick={onInspectRecommendation}
              className="ct-measure text-[10px] px-xs py-[2px] border border-accent-2 bg-accent-2-soft text-accent-2 hover:opacity-90 cursor-pointer"
            >
              Card
            </button>
            {autoPaused ? (
              <button
                type="button"
                data-testid="sim-event-resume-btn"
                onClick={onResumeCascade}
                className="ct-measure text-[10px] px-xs py-[2px] border border-rule-2 bg-paper-2 text-ink hover:bg-paper-3 cursor-pointer"
              >
                Resume
              </button>
            ) : null}
            <button
              type="button"
              onClick={onDismiss}
              aria-label="Dismiss live event alert"
              className="ct-measure text-[10px] px-[5px] py-[2px] border border-rule text-muted hover:text-ink cursor-pointer"
            >
              ×
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
