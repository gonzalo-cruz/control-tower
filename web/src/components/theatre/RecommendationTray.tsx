"use client";

import { useState } from "react";
import type { WatchdogRecommendationRecord } from "@/types/control-tower";
import { formatCompactEur, formatSignedEur } from "@/lib/pareto-chart";
import { CtButton } from "@/components/ui/Primitives";

export interface RecommendationTrayProps {
  recommendations: readonly WatchdogRecommendationRecord[];
  source: "live" | "replay_preview";
  open: boolean;
  onToggleOpen: () => void;
  scanning: boolean;
  onScan: () => void;
  hoveredId: string | null;
  onHoverChange: (record: WatchdogRecommendationRecord | null) => void;
  approvingId: string | null;
  rejectingId: string | null;
  onApproveAndFork: (record: WatchdogRecommendationRecord) => void;
  onReject: (record: WatchdogRecommendationRecord, reason: string) => void;
  errorMessage: string | null;
  /** Offset top clearance when SpatialDiffLegend is also rendered in the right perimeter stack. */
  hasSpatialDiffAbove?: boolean;
}

/**
 * Proactive Watchdog Recommendation Cards tray anchored cleanly to the right
 * perimeter of the 2.5D Iberian Theatre (D23, Technical-Brutalist Obsidian).
 *
 * - Hovering or focusing a card drives live Impact Preview on the Iberian map.
 * - `Approve & Fork` invokes POST /watchdog/recommendations/{id}/approve (or
 *   deterministic Replay unlock fork with 0 SQL/RAG recompute).
 * - `Reject` captures a required traceable operator reason for events_dev.
 */
export function RecommendationTray({
  recommendations,
  source,
  open,
  onToggleOpen,
  scanning,
  onScan,
  hoveredId,
  onHoverChange,
  approvingId,
  rejectingId,
  onApproveAndFork,
  onReject,
  errorMessage,
  hasSpatialDiffAbove = false,
}: RecommendationTrayProps) {
  const [rejectDraftId, setRejectDraftId] = useState<string | null>(null);
  const [rejectReason, setRejectReason] = useState("");
  const [rejectValidationError, setRejectValidationError] = useState<string | null>(
    null,
  );

  const pendingCount = recommendations.filter(
    (item) => item.status === "pending",
  ).length;

  const topOffsetClass = hasSpatialDiffAbove ? "top-[128px]" : "top-[54px]";

  const submitReject = (record: WatchdogRecommendationRecord) => {
    const trimmed = rejectReason.trim();
    if (!trimmed) {
      setRejectValidationError("Provide a short rejection reason for audit trace.");
      return;
    }
    setRejectValidationError(null);
    onReject(record, trimmed);
    setRejectDraftId(null);
    setRejectReason("");
  };

  return (
    <section
      id="watchdog-recommendations-tray"
      aria-label="Proactive Watchdog Recommendation Cards"
      className={`ct-ticks absolute ${topOffsetClass} right-sm z-[30] flex flex-col bg-paper border border-rule-2 transition-[width] duration-micro ease-ct-out ${
        open
          ? "w-[332px] xl:w-[356px] max-h-[calc(100%-224px)]"
          : "w-auto"
      }`}
    >
      {/* Tray Header Bar */}
      <div className="flex items-center justify-between gap-sm px-sm py-xs bg-paper-3 border-b border-rule">
        <button
          type="button"
          data-testid="watchdog-tray-toggle"
          aria-expanded={open}
          onClick={onToggleOpen}
          className="flex items-center gap-xs text-left cursor-pointer min-w-0"
        >
          <span
            aria-hidden="true"
            className={`w-[6px] h-[6px] shrink-0 ${
              pendingCount > 0 ? "bg-warn" : "bg-success"
            }`}
          />
          <span className="ct-measure text-[11px] font-medium uppercase tracking-[0.06em] text-ink whitespace-nowrap">
            Watchdog
          </span>
          <span
            data-testid="watchdog-pending-count"
            className={`ct-measure text-[10px] px-[5px] py-[1px] border whitespace-nowrap ${
              pendingCount > 0
                ? "border-warn bg-warn-soft text-warn"
                : "border-rule-2 bg-paper-2 text-muted"
            }`}
          >
            {pendingCount} pending
          </span>
        </button>

        <div className="flex items-center gap-2xs shrink-0">
          <button
            type="button"
            data-testid="watchdog-scan-btn"
            disabled={scanning}
            onClick={onScan}
            className="ct-measure text-[10px] px-xs py-[2px] border border-rule-2 bg-paper text-ink-2 hover:text-ink hover:border-muted disabled:opacity-50 cursor-pointer transition-colors duration-micro ease-ct-out"
          >
            {scanning ? "Scanning…" : "Scan"}
          </button>
          <button
            type="button"
            onClick={onToggleOpen}
            aria-label={open ? "Collapse recommendation tray" : "Expand recommendation tray"}
            className="ct-measure text-[10px] px-[6px] py-[2px] border border-rule bg-paper-2 text-muted hover:text-ink cursor-pointer"
          >
            {open ? "Hide" : "Open"}
          </button>
        </div>
      </div>

      {/* Expanded Recommendation Cards List */}
      {open ? (
        <div className="flex-1 min-h-0 overflow-y-auto flex flex-col">
          {/* Source provenance micro-strip */}
          <div className="px-sm py-[4px] border-b border-rule bg-paper-2 flex items-center justify-between gap-xs text-[10px] ct-measure">
            <span className="text-muted">
              {source === "live"
                ? "LIVE WATCHDOG QUEUE"
                : "REPLAY DETERMINISTIC PREVIEW"}
            </span>
            <span className="text-accent-2">hover card: map impact</span>
          </div>

          {errorMessage ? (
            <div
              role="alert"
              className="px-sm py-xs border-b border-error bg-error-soft text-[11px] text-ink"
            >
              {errorMessage}
            </div>
          ) : null}

          {recommendations.length === 0 ? (
            <div className="p-md flex flex-col gap-xs">
              <p className="text-xs font-medium text-ink">No proactive alerts queued</p>
              <p className="text-xs text-muted">
                Run a deterministic Watchdog scan over the 5 Iberian feeds and erp.*
                to surface solver-proven recommendations.
              </p>
            </div>
          ) : (
            <div className="divide-y divide-rule">
              {recommendations.map((record) => {
                const { card } = record;
                const isHovered = hoveredId === record.recommendation_id;
                const isApproving = approvingId === record.recommendation_id;
                const isRejecting = rejectingId === record.recommendation_id;
                const isRejectDraft = rejectDraftId === record.recommendation_id;
                const isPending = record.status === "pending";
                const severityBorder =
                  record.status === "approved"
                    ? "border-l-success"
                    : record.status === "rejected"
                      ? "border-l-muted-2"
                      : card.trigger.severity === "critical"
                        ? "border-l-error"
                        : "border-l-warn";

                return (
                  <article
                    key={record.recommendation_id}
                    data-testid={`recommendation-card-${record.recommendation_id}`}
                    onMouseEnter={() => onHoverChange(record)}
                    onMouseLeave={() =>
                      onHoverChange(
                        hoveredId === record.recommendation_id ? null : record,
                      )
                    }
                    onFocus={() => onHoverChange(record)}
                    onBlur={(event) => {
                      if (!event.currentTarget.contains(event.relatedTarget as Node | null)) {
                        onHoverChange(null);
                      }
                    }}
                    className={`px-sm py-sm border-l-[3px] transition-colors duration-micro ease-ct-out ${severityBorder} ${
                      isHovered ? "bg-paper-2" : "bg-paper"
                    }`}
                  >
                    {/* Meta row: source + entity + status */}
                    <div className="flex items-center justify-between gap-xs">
                      <div className="flex items-center gap-2xs min-w-0">
                        <span className="ct-measure text-[10px] font-medium uppercase text-error shrink-0">
                          {card.trigger.entity_id}
                        </span>
                        <span className="ct-measure text-[10px] text-muted truncate">
                          {card.trigger.source} · {card.trigger.value}
                          {card.trigger.unit}
                        </span>
                      </div>
                      <span
                        className={`ct-measure text-[10px] uppercase px-[4px] py-[1px] border shrink-0 ${
                          record.status === "approved"
                            ? "border-success bg-success-soft text-success"
                            : record.status === "rejected"
                              ? "border-rule-2 bg-paper-3 text-muted"
                              : "border-warn bg-warn-soft text-warn"
                        }`}
                      >
                        {record.status === "approved"
                          ? record.branch_id ?? "FORKED"
                          : record.status}
                      </span>
                    </div>

                    {/* Title + Scale-Jump Net ROI */}
                    <p className="mt-2xs text-xs font-medium text-ink leading-snug">
                      {card.title}
                    </p>

                    <div className="mt-2xs grid grid-cols-3 divide-x divide-rule border border-rule bg-paper-3">
                      <div className="px-xs py-[4px]">
                        <span className="block ct-measure text-[9px] uppercase text-muted-2">
                          Net ROI
                        </span>
                        <span className="ct-measure text-sm font-medium text-success">
                          {formatSignedEur(-Math.abs(card.net_roi_eur))}
                        </span>
                      </div>
                      <div className="px-xs py-[4px]">
                        <span className="block ct-measure text-[9px] uppercase text-muted-2">
                          Shadow Price
                        </span>
                        <span className="ct-measure text-xs font-medium text-warn">
                          €{card.shadow_price.shadow_price_eur_per_unit.toFixed(0)}/
                          {card.shadow_price.unit === "tonne" ? "t" : card.shadow_price.unit}
                        </span>
                      </div>
                      <div className="px-xs py-[4px]">
                        <span className="block ct-measure text-[9px] uppercase text-muted-2">
                          Expected
                        </span>
                        <span className="ct-measure text-xs font-medium text-ink">
                          {formatCompactEur(card.expected_impact.expected_cost_eur)}
                        </span>
                      </div>
                    </div>

                    {/* Citation + SHA-256 proof strip */}
                    <div className="mt-2xs flex items-center justify-between gap-xs text-[10px] ct-measure text-muted">
                      <span className="truncate">
                        {card.citation.pdf_id} p.{card.citation.page_number} · Cl.{" "}
                        {card.citation.clause_id}
                      </span>
                      <span className="text-accent-2 shrink-0">
                        sha:{card.evidence_hashes.evidence_sha256.slice(0, 8)}
                      </span>
                    </div>

                    {/* Approve & Fork / Reject actions */}
                    {isPending ? (
                      isRejectDraft ? (
                        <div className="mt-xs pt-xs border-t border-rule flex flex-col gap-2xs">
                          <label
                            htmlFor={`reject-reason-${record.recommendation_id}`}
                            className="text-[10px] ct-measure text-muted"
                          >
                            Rejection reason (recorded for events_dev)
                          </label>
                          <input
                            id={`reject-reason-${record.recommendation_id}`}
                            type="text"
                            value={rejectReason}
                            onChange={(e) => {
                              setRejectReason(e.target.value);
                              if (rejectValidationError) {
                                setRejectValidationError(null);
                              }
                            }}
                            placeholder="e.g. Awaiting carrier confirmation"
                            className="ct-input !min-h-[28px] !text-xs"
                          />
                          {rejectValidationError ? (
                            <p className="text-[10px] text-error">
                              {rejectValidationError}
                            </p>
                          ) : null}
                          <div className="flex items-center justify-end gap-2xs">
                            <CtButton
                              variant="ghost"
                              onClick={() => {
                                setRejectDraftId(null);
                                setRejectReason("");
                                setRejectValidationError(null);
                              }}
                              className="!min-h-[26px] !text-xs !px-xs"
                            >
                              Cancel
                            </CtButton>
                            <CtButton
                              variant="danger"
                              loading={isRejecting}
                              onClick={() => submitReject(record)}
                              className="!min-h-[26px] !text-xs !px-xs"
                            >
                              Confirm reject
                            </CtButton>
                          </div>
                        </div>
                      ) : (
                        <div className="mt-xs pt-xs border-t border-rule flex items-center justify-between gap-xs">
                          <span className="ct-measure text-[10px] text-muted-2">
                            0 SQL/RAG · &lt;300 ms
                          </span>
                          <div className="flex items-center gap-2xs shrink-0">
                            <CtButton
                              variant="danger"
                              disabled={isApproving || isRejecting}
                              onClick={() => {
                                setRejectDraftId(record.recommendation_id);
                                setRejectReason("");
                                setRejectValidationError(null);
                              }}
                              className="!min-h-[26px] !text-xs !px-xs"
                            >
                              Reject
                            </CtButton>
                            <CtButton
                              variant="primary"
                              loading={isApproving}
                              disabled={isRejecting}
                              onClick={() => onApproveAndFork(record)}
                              className="!min-h-[26px] !text-xs !px-xs"
                            >
                              Approve & Fork
                            </CtButton>
                          </div>
                        </div>
                      )
                    ) : (
                      <div className="mt-xs pt-2xs border-t border-rule text-[10px] ct-measure text-muted">
                        {record.status === "approved"
                          ? `Approved by ${record.actor ?? "operator"} -> ${
                              record.branch_id ?? "fork"
                            }`
                          : `Rejected by ${record.actor ?? "operator"}: ${
                              record.reason ?? "logged"
                            }`}
                      </div>
                    )}
                  </article>
                );
              })}
            </div>
          )}
        </div>
      ) : null}
    </section>
  );
}
