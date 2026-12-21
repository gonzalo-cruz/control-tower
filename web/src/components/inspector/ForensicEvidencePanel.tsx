"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  ApiClientError,
  fetchContractPageBlob,
  fetchContractPageMetadata,
  getContractPageImageUrl,
} from "@/lib/api";
import {
  bboxToPixelCoords,
  computeBboxOverlayStyle,
  computeForceMajeureCountdown,
  extractForceMajeureFromUnlockMoves,
  normalizeContradiction,
  resolveActiveClauseBox,
  truncateSha256,
  type ForceMajeureCertificateData,
  type NormalizedBbox,
  type NormalizedContradiction,
} from "@/lib/forensics";
import type {
  ContractClauseBoxApi,
  ContractPageMetadataApi,
  ContradictionInput,
  DataRegionState,
  ScenarioId,
  UnlockMoveInput,
} from "@/types/control-tower";
import { CtButton, CtStateFrame } from "@/components/ui/Primitives";

export interface ForensicEvidencePanelProps {
  contradictions: readonly ContradictionInput[];
  unlockMoves?: readonly UnlockMoveInput[];
  scenarioId?: ScenarioId;
  scenarioTitle?: string;
  dataState: DataRegionState;
  errorMessage?: string | null;
  onRetry?: () => void;
  adminApiKey?: string;
  selectedContradictionId?: string | null;
  onSelectContradiction?: (contradictionId: string) => void;
  /** Render permanently side-by-side (e.g. standalone split page or E2E harness). */
  layout?: "auto" | "split";
}

type PdfZoomLevel = 1 | 1.5 | 2;

const ZOOM_OPTIONS: readonly PdfZoomLevel[] = [1, 1.5, 2];

interface PageAssetState {
  key: string;
  status: "loading" | "ready" | "error";
  metadata: ContractPageMetadataApi | null;
  imageSrc: string | null;
  isBlobUrl: boolean;
  errorText: string | null;
}

function CopyHashButton({ value, label }: { value: string; label: string }) {
  const [copied, setCopied] = useState(false);

  const handleCopy = useCallback(async () => {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1400);
    } catch {
      setCopied(false);
    }
  }, [value]);

  return (
    <button
      type="button"
      onClick={() => void handleCopy()}
      aria-label={label}
      className="ct-measure text-xs text-muted hover:text-ink border border-rule-2 px-xs py-3xs bg-paper hover:bg-paper-2 transition-colors duration-micro ease-ct-out cursor-pointer shrink-0"
    >
      {copied ? "Copied" : "Copy"}
    </button>
  );
}

function ForceMajeureCertificateCard({
  certificate,
}: {
  certificate: ForceMajeureCertificateData;
}) {
  const [nowMs, setNowMs] = useState<number>(() => Date.now());

  useEffect(() => {
    if (!certificate.noticeDeadlineAt && !certificate.triggerStartedAt) {
      return;
    }
    const timer = window.setInterval(() => setNowMs(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [certificate.noticeDeadlineAt, certificate.triggerStartedAt]);

  const countdown = useMemo(
    () => computeForceMajeureCountdown(certificate, nowMs),
    [certificate, nowMs],
  );

  const eligibilityTone =
    certificate.eligible === true
      ? "text-success border-success"
      : certificate.eligible === false
        ? "text-warn border-warn"
        : "text-muted border-rule-2";

  const countdownTone =
    countdown.state === "expired"
      ? "text-error"
      : countdown.state === "urgent"
        ? "text-warn"
        : countdown.state === "active"
          ? "text-success"
          : "text-ink-2";

  return (
    <section
      aria-label="Force Majeure Telemetry Certificate"
      data-testid="fm-telemetry-certificate"
      className="ct-ticks border border-rule-2 bg-paper-3 p-sm flex flex-col gap-xs"
    >
      <div className="flex items-start justify-between gap-sm border-b border-rule pb-xs">
        <div className="min-w-0">
          <p className="text-xs font-medium text-ink">
            Force Majeure Telemetry Certificate
          </p>
          <p className="ct-measure text-xs text-muted mt-3xs">
            Clause {certificate.clauseId} / {certificate.feedLabel}
          </p>
        </div>
        <span
          className={`ct-measure text-xs border px-xs py-3xs shrink-0 ${eligibilityTone}`}
        >
          {certificate.eligible === true
            ? "VERIFIED"
            : certificate.eligible === false
              ? "INELIGIBLE"
              : "PENDING"}
        </span>
      </div>

      <div className="grid grid-cols-2 gap-sm">
        <div>
          <span className="text-xs text-muted block">Notice window</span>
          <span
            data-testid="fm-countdown"
            className={`ct-measure text-lg font-medium block mt-3xs ${countdownTone}`}
          >
            {countdown.formatted}
          </span>
          <span className="text-xs text-muted-2 block">
            {countdown.state === "unscheduled"
              ? `${countdown.windowHours} h statutory limit`
              : countdown.state === "expired"
                ? "Window expired"
                : "Remaining to file"}
          </span>
        </div>

        <div>
          <span className="text-xs text-muted block">Trigger proof</span>
          <span className="ct-measure text-xs text-ink block mt-3xs">
            {certificate.observedDisplay ?? "Threshold crossed"}
          </span>
          <span className="ct-measure text-xs text-muted-2 block">
            {certificate.thresholdDisplay
              ? `Limit: ${certificate.thresholdDisplay}`
              : certificate.nodeId ?? "DGT / Open-Meteo"}
          </span>
        </div>
      </div>

      <div className="border-t border-rule pt-xs flex items-center justify-between gap-xs">
        <div className="min-w-0">
          <span className="text-xs text-muted block">Telemetry SHA-256</span>
          <code
            data-testid="fm-telemetry-sha256"
            className="ct-measure text-xs text-accent-2 block truncate"
            title={certificate.telemetrySha256 ?? undefined}
          >
            {certificate.telemetrySha256
              ? truncateSha256(certificate.telemetrySha256, 12)
              : "Pending raw feed digest"}
          </code>
        </div>
        {certificate.telemetrySha256 ? (
          <CopyHashButton
            value={certificate.telemetrySha256}
            label="Copy Force Majeure telemetry SHA-256 digest"
          />
        ) : null}
      </div>
    </section>
  );
}

interface SplitViewerProps {
  active: NormalizedContradiction;
  activeView: {
    pdfId: string;
    pageNumber: number;
    clauseId: string;
    bbox: NormalizedBbox;
    verbatimQuote: string;
    showingSuperseded: boolean;
  };
  pageAsset: PageAssetState;
  zoom: PdfZoomLevel;
  onZoomChange: (zoom: PdfZoomLevel) => void;
  onReloadPage: () => void;
  onSelectPageClause: (clause: ContractClauseBoxApi) => void;
  onToggleSuperseded: () => void;
  selectedOverlayClauseId: string;
  forceMajeureCertificate: ForceMajeureCertificateData | null;
  wideSplit: boolean;
  onExpandSplit?: () => void;
}

function ForensicSplitViewer({
  active,
  activeView,
  pageAsset,
  zoom,
  onZoomChange,
  onReloadPage,
  onSelectPageClause,
  onToggleSuperseded,
  selectedOverlayClauseId,
  forceMajeureCertificate,
  wideSplit,
  onExpandSplit,
}: SplitViewerProps) {
  const activeBoxRef = useRef<HTMLDivElement | null>(null);
  const [imageLoaded, setImageLoaded] = useState(false);
  const [imageFailed, setImageFailed] = useState(false);

  useEffect(() => {
    setImageLoaded(false);
    setImageFailed(false);
  }, [pageAsset.imageSrc]);

  const effectiveMetadataClause = useMemo(() => {
    if (!pageAsset.metadata?.clauses) {
      return null;
    }
    return (
      pageAsset.metadata.clauses.find(
        (c) => c.clause_id === selectedOverlayClauseId,
      ) ?? null
    );
  }, [pageAsset.metadata?.clauses, selectedOverlayClauseId]);

  const effectiveBbox = useMemo(() => {
    if (effectiveMetadataClause) {
      return effectiveMetadataClause.bbox_json;
    }
    return resolveActiveClauseBox(
      { ...active, clauseId: activeView.clauseId, bbox: activeView.bbox },
      pageAsset.metadata?.clauses,
    );
  }, [
    active,
    activeView.bbox,
    activeView.clauseId,
    effectiveMetadataClause,
    pageAsset.metadata?.clauses,
  ]);

  const isInspectingSecondaryClause =
    effectiveMetadataClause !== null &&
    effectiveMetadataClause.clause_id !== activeView.clauseId;
  const displayedQuote = isInspectingSecondaryClause
    ? effectiveMetadataClause.verbatim_quote
    : activeView.verbatimQuote;

  const overlayStyle = useMemo(
    () => computeBboxOverlayStyle(effectiveBbox),
    [effectiveBbox],
  );

  const pixelCoords = useMemo(() => {
    if (!pageAsset.metadata) {
      return null;
    }
    return bboxToPixelCoords(
      effectiveBbox,
      pageAsset.metadata.width_px,
      pageAsset.metadata.height_px,
    );
  }, [effectiveBbox, pageAsset.metadata]);

  useEffect(() => {
    if (!imageLoaded && pageAsset.status !== "ready") {
      return;
    }
    const el = activeBoxRef.current;
    if (!el || typeof el.scrollIntoView !== "function") {
      return;
    }
    const reduced =
      typeof window !== "undefined" &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    el.scrollIntoView({
      block: "center",
      inline: "center",
      behavior: reduced ? "auto" : "smooth",
    });
  }, [effectiveBbox, imageLoaded, pageAsset.status, selectedOverlayClauseId]);

  const severityTone =
    active.severityTier === "critical"
      ? "text-error border-error bg-error-soft"
      : active.severityTier === "high"
        ? "text-warn border-warn bg-warn-soft"
        : "text-ink-2 border-rule-2 bg-paper-2";

  const showImg = Boolean(pageAsset.imageSrc) && !imageFailed;

  return (
    <div
      className={
        wideSplit
          ? "grid grid-cols-1 lg:grid-cols-[minmax(0,54fr)_auto_minmax(0,46fr)] min-h-0 flex-1 border-t border-rule"
          : "flex flex-col border-t border-rule"
      }
    >
      {/* LEFT PANE: Rendered PyMuPDF PNG + Exact [x0,y0,x1,y1] BBox Overlay */}
      <section
        aria-label={`Rendered contract PDF ${activeView.pdfId} page ${activeView.pageNumber}`}
        data-testid="forensic-pdf-pane"
        className="flex flex-col min-w-0 min-h-0 bg-paper-3"
      >
        <div className="flex flex-wrap items-center justify-between gap-xs px-sm py-xs border-b border-rule bg-paper-2 shrink-0">
          <div className="min-w-0">
            <div className="flex items-center gap-xs">
              <span className="ct-measure text-xs font-medium text-ink truncate">
                {activeView.pdfId}
              </span>
              <span className="ct-measure text-xs text-muted shrink-0">
                p.{activeView.pageNumber}
                {pageAsset.metadata?.page_count
                  ? `/${pageAsset.metadata.page_count}`
                  : ""}
              </span>
            </div>
            <p className="ct-measure text-xs text-muted">
              PyMuPDF PNG / bbox [{effectiveBbox.map((v) => v.toFixed(3)).join(", ")}]
            </p>
          </div>

          <div className="flex items-center gap-3xs shrink-0">
            {ZOOM_OPTIONS.map((level) => (
              <button
                key={level}
                type="button"
                onClick={() => onZoomChange(level)}
                aria-pressed={zoom === level}
                className={`ct-measure text-xs px-xs py-3xs border transition-colors duration-micro ease-ct-out cursor-pointer ${
                  zoom === level
                    ? "bg-accent text-accent-ink border-accent"
                    : "bg-paper text-muted border-rule-2 hover:text-ink"
                }`}
              >
                {Math.round(level * 100)}%
              </button>
            ))}
            {onExpandSplit ? (
              <button
                type="button"
                onClick={onExpandSplit}
                className="ct-measure text-xs px-xs py-3xs border border-rule-2 bg-paper text-ink-2 hover:text-ink hover:bg-paper-2 transition-colors duration-micro ease-ct-out cursor-pointer ml-2xs"
              >
                Split view
              </button>
            ) : null}
          </div>
        </div>

        {/* Scrollable PDF raster viewport (zero PDF.js) */}
        <div
          className={`overflow-auto p-sm bg-paper-3 flex-1 ${
            wideSplit ? "min-h-[420px]" : "max-h-[340px]"
          }`}
        >
          {pageAsset.status === "loading" && !showImg ? (
            <div
              className="flex flex-col gap-xs p-sm border border-rule bg-paper"
              role="status"
              aria-label="Rendering contract PDF page PNG"
            >
              <div className="ct-skeleton h-6 w-2/3" />
              <div className="ct-skeleton h-48 w-full" />
              <span className="ct-measure text-xs text-muted">
                GET /contracts/{activeView.pdfId}/page/{activeView.pageNumber}
              </span>
            </div>
          ) : null}

          {showImg ? (
            <div className="flex justify-center">
              <div
                className="relative inline-block border border-rule-2 bg-ink shadow-none align-top"
                style={{
                  width: zoom === 1 ? "100%" : `${Math.round(zoom * 100)}%`,
                  maxWidth: zoom === 1 ? "720px" : "none",
                }}
              >
                {/* eslint-disable-next-line @next/next/no-img-element -- Direct PyMuPDF raster PNG with exact percentage bbox overlay (no PDF.js) */}
                <img
                  src={pageAsset.imageSrc ?? undefined}
                  alt={`Contract ${activeView.pdfId} page ${activeView.pageNumber} highlighting clause ${selectedOverlayClauseId}`}
                  onLoad={() => setImageLoaded(true)}
                  onError={() => setImageFailed(true)}
                  className="block w-full h-auto select-none"
                  draggable={false}
                />

                {/* Secondary verified clause boxes on the same page */}
                {pageAsset.metadata?.clauses.map((clause) => {
                  if (clause.clause_id === selectedOverlayClauseId) {
                    return null;
                  }
                  const secStyle = computeBboxOverlayStyle(clause.bbox_json);
                  return (
                    <button
                      key={clause.clause_id}
                      type="button"
                      onClick={() => onSelectPageClause(clause)}
                      aria-label={`Inspect clause ${clause.clause_id}: ${clause.section_title}`}
                      style={secStyle}
                      className="absolute border border-muted/60 bg-accent-2/10 hover:bg-accent-2/25 hover:border-accent-2 transition-colors duration-micro cursor-pointer"
                      title={`Clause ${clause.clause_id} — ${clause.section_title}`}
                    />
                  );
                })}

                {/* Active exact PyMuPDF [x0,y0,x1,y1] highlight rectangle */}
                <div
                  ref={activeBoxRef}
                  data-testid="pdf-bbox-highlight"
                  data-clause-id={selectedOverlayClauseId}
                  data-bbox={effectiveBbox.join(",")}
                  style={overlayStyle}
                  aria-label={`Highlighted Clause ${selectedOverlayClauseId}`}
                  className="ct-ticks absolute pointer-events-none border-2 border-error bg-error/20 z-[15]"
                >
                  <span
                    className={`ct-measure absolute left-0 whitespace-nowrap text-[10px] font-medium px-1 py-px border leading-tight ${
                      effectiveBbox[1] < 0.06 ? "top-0" : "-top-[19px]"
                    } ${severityTone}`}
                  >
                    CL {selectedOverlayClauseId} · {active.severityLabel}
                  </span>
                </div>
              </div>
            </div>
          ) : null}

          {pageAsset.status === "error" || imageFailed ? (
            <div
              role="alert"
              className="border-l-2 border-error bg-error-soft p-sm flex flex-col gap-xs"
            >
              <div className="flex items-center justify-between gap-sm">
                <span className="text-xs font-medium text-ink">
                  Contract PNG unavailable
                </span>
                <CtButton variant="default" onClick={onReloadPage}>
                  Retry render
                </CtButton>
              </div>
              <p className="text-xs text-ink-2">
                {pageAsset.errorText ??
                  `Could not load PNG from /contracts/${activeView.pdfId}/page/${activeView.pageNumber}.`}
              </p>
              <p className="ct-measure text-xs text-muted">
                Verified bbox preserved: [{effectiveBbox.map((v) => v.toFixed(4)).join(", ")}]
              </p>
            </div>
          ) : null}
        </div>

        {/* Footer geometry & PDF SHA-256 verification strip */}
        <div className="flex flex-wrap items-center justify-between gap-xs px-sm py-xs border-t border-rule bg-paper shrink-0">
          <div className="flex flex-wrap items-center gap-sm ct-measure text-xs text-muted">
            <span>
              {pageAsset.metadata
                ? `${pageAsset.metadata.width_px}x${pageAsset.metadata.height_px}px @ ${pageAsset.metadata.dpi}dpi`
                : "150dpi PyMuPDF"}
            </span>
            {pixelCoords ? (
              <span>
                px [{pixelCoords.join(", ")}]
              </span>
            ) : null}
            {pageAsset.metadata?.pdf_sha256 ? (
              <span title={pageAsset.metadata.pdf_sha256}>
                SHA {truncateSha256(pageAsset.metadata.pdf_sha256, 6)}
              </span>
            ) : null}
          </div>

          {active.supersededCitation ? (
            <button
              type="button"
              onClick={onToggleSuperseded}
              className="ct-measure text-xs text-accent-2 hover:underline cursor-pointer"
            >
              {activeView.showingSuperseded
                ? `Back to active Clause ${active.clauseId}`
                : `Compare superseded ${active.supersededCitation.doc_type} ${active.supersededCitation.clause_id}`}
            </button>
          ) : null}
        </div>
      </section>

      {/* CENTER CONNECTOR: Crimson Delta Badge bridging PDF Clause <-> ERP SQL Row */}
      <div
        aria-label="Contradiction delta bridge"
        className={
          wideSplit
            ? "flex flex-col items-center justify-center border-x border-rule bg-paper px-xs py-sm gap-xs shrink-0"
            : "flex items-center justify-between gap-sm border-y border-rule bg-paper px-sm py-xs shrink-0"
        }
      >
        {wideSplit ? <span className="w-px flex-1 bg-error/50" aria-hidden="true" /> : null}
        <div
          data-testid="contradiction-delta-badge"
          className={`ct-measure text-xs font-medium border px-xs py-2xs text-center whitespace-nowrap ${severityTone}`}
        >
          {active.deltaBadgeLabel}
        </div>
        {wideSplit ? (
          <span className="w-px flex-1 bg-error/50" aria-hidden="true" />
        ) : (
          <span className="ct-measure text-xs text-muted truncate">
            {active.erpTable} · {active.erpRecordPk}
          </span>
        )}
      </div>

      {/* RIGHT PANE: Contradictory Live Postgres erp.* Row + Verbatim Quote + FM Certificate */}
      <section
        aria-label={`Contradictory Postgres row ${active.erpTable} ${active.erpRecordPk}`}
        data-testid="forensic-erp-pane"
        className={`flex flex-col min-w-0 bg-paper ${
          wideSplit ? "min-h-0 overflow-y-auto" : ""
        }`}
      >
        <div className="px-sm py-xs border-b border-rule bg-paper-2 flex items-center justify-between gap-sm shrink-0">
          <div className="min-w-0">
            <span className="ct-measure text-xs font-medium text-ink block truncate">
              {active.erpTable}
            </span>
            <span className="ct-measure text-xs text-muted block truncate">
              PK: {active.erpRecordPk} · {active.trapLabel}
            </span>
          </div>
          <span className="ct-measure text-xs text-error shrink-0">
            {active.severityLabel}
          </span>
        </div>

        <div className="p-sm flex flex-col gap-sm">
          {/* Side-by-side ERP vs Contract field comparison table */}
          <div className="overflow-x-auto border border-rule">
            <table className="w-full border-collapse text-left">
              <thead>
                <tr className="border-b border-rule bg-paper-2 text-xs text-muted">
                  <th className="py-2xs px-xs font-medium">Field</th>
                  <th className="py-2xs px-xs font-medium">Postgres erp.*</th>
                  <th className="py-2xs px-xs font-medium">
                    Clause {activeView.clauseId}
                  </th>
                  <th className="py-2xs px-xs font-medium text-right">Δ</th>
                </tr>
              </thead>
              <tbody>
                {active.factRows.map((row) => (
                  <tr
                    key={row.key}
                    className={`border-b border-rule-2 last:border-b-0 ${
                      row.mismatch ? "bg-error-soft/50" : "bg-paper"
                    }`}
                  >
                    <td className="py-xs px-xs text-xs text-ink-2">
                      {row.label}
                    </td>
                    <td
                      className={`py-xs px-xs ct-measure text-xs ${
                        row.mismatch ? "text-muted line-through" : "text-ink-2"
                      }`}
                    >
                      {row.erpDisplay}
                    </td>
                    <td
                      className={`py-xs px-xs ct-measure text-xs font-medium ${
                        row.mismatch ? "text-ink" : "text-ink-2"
                      }`}
                    >
                      {row.contractDisplay}
                    </td>
                    <td
                      className={`py-xs px-xs ct-measure text-xs text-right whitespace-nowrap ${
                        row.mismatch ? "text-error" : "text-muted-2"
                      }`}
                    >
                      {row.deltaDisplay ?? "—"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          {active.description ? (
            <p className="text-xs text-ink-2 leading-relaxed">
              {active.description}
            </p>
          ) : null}

          {/* Verbatim PyMuPDF grounded quote */}
          <blockquote className="border-l-2 border-error bg-paper-3 px-sm py-xs flex flex-col gap-2xs">
            <div className="flex items-center justify-between gap-sm">
              <span className="ct-measure text-xs text-muted">
                Verbatim quote · {activeView.pdfId} p.{activeView.pageNumber} §{" "}
                {selectedOverlayClauseId}
              </span>
              {isInspectingSecondaryClause ? (
                <button
                  type="button"
                  onClick={() =>
                    onSelectPageClause({
                      clause_id: activeView.clauseId,
                      section_title: active.sectionTitle ?? "",
                      bbox_json: [
                        activeView.bbox[0],
                        activeView.bbox[1],
                        activeView.bbox[2],
                        activeView.bbox[3],
                      ],
                      pixel_bbox: [0, 0, 0, 0],
                      verbatim_quote: activeView.verbatimQuote,
                    })
                  }
                  className="ct-measure text-[10px] text-accent-2 hover:underline cursor-pointer"
                >
                  Back to § {activeView.clauseId}
                </button>
              ) : activeView.showingSuperseded ? (
                <span className="ct-measure text-[10px] text-warn border border-warn px-1">
                  SUPERSEDED
                </span>
              ) : null}
            </div>
            <p className="text-xs text-ink leading-relaxed">
              “{displayedQuote}”
            </p>
          </blockquote>

          {/* Force Majeure Telemetry Certificate (real digest + 12h countdown) */}
          {forceMajeureCertificate ? (
            <ForceMajeureCertificateCard certificate={forceMajeureCertificate} />
          ) : null}
        </div>
      </section>
    </div>
  );
}

/**
 * Split-screen Forensic Evidence Inspector (D18 / F4-09).
 *
 * Renders the real PyMuPDF contract page PNG (GET /contracts/{pdf_id}/page/{n})
 * with an exact normalized [x0, y0, x1, y1] bounding-box highlight beside the
 * contradicting live Postgres ``erp.*`` row, connected by a crimson delta badge
 * and a Force Majeure SHA-256 Telemetry Certificate with 12 h countdown.
 */
export function ForensicEvidencePanel({
  contradictions,
  unlockMoves = [],
  scenarioId,
  scenarioTitle,
  dataState,
  errorMessage,
  onRetry,
  adminApiKey,
  selectedContradictionId,
  onSelectContradiction,
  layout = "auto",
}: ForensicEvidencePanelProps) {
  const normalized = useMemo(() => {
    const seen = new Map<string, number>();
    return contradictions.map((item) => {
      const norm = normalizeContradiction(item);
      const count = seen.get(norm.id) ?? 0;
      seen.set(norm.id, count + 1);
      if (count === 0) {
        return norm;
      }
      return { ...norm, id: `${norm.id}-${count}` };
    });
  }, [contradictions]);

  const [internalSelectedId, setInternalSelectedId] = useState<string | null>(
    null,
  );
  const [showingSuperseded, setShowingSuperseded] = useState(false);
  const [selectedOverlayClauseId, setSelectedOverlayClauseId] = useState<
    string | null
  >(null);
  const [splitExpanded, setSplitExpanded] = useState(false);
  const [zoom, setZoom] = useState<PdfZoomLevel>(1);
  const [reloadNonce, setReloadNonce] = useState(0);

  const activeId = selectedContradictionId ?? internalSelectedId;
  const active = useMemo(() => {
    if (normalized.length === 0) {
      return null;
    }
    return (
      normalized.find((item) => item.id === activeId) ?? normalized[0] ?? null
    );
  }, [activeId, normalized]);

  const handleSelectContradiction = useCallback(
    (item: NormalizedContradiction) => {
      setInternalSelectedId(item.id);
      setShowingSuperseded(false);
      setSelectedOverlayClauseId(item.clauseId);
      onSelectContradiction?.(item.id);
      if (layout === "auto") {
        setSplitExpanded(true);
      }
    },
    [layout, onSelectContradiction],
  );

  useEffect(() => {
    if (!splitExpanded) {
      return;
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.stopPropagation();
        setSplitExpanded(false);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [splitExpanded]);

  const activeView = useMemo(() => {
    if (!active) {
      return null;
    }
    if (showingSuperseded && active.supersededCitation) {
      return {
        pdfId: active.supersededCitation.pdf_id,
        pageNumber: active.supersededCitation.page_number,
        clauseId: active.supersededCitation.clause_id,
        bbox: active.supersededCitation.bbox_json,
        verbatimQuote: active.supersededCitation.verbatim_quote,
        showingSuperseded: true,
      };
    }
    return {
      pdfId: active.pdfId,
      pageNumber: active.pageNumber,
      clauseId: active.clauseId,
      bbox: active.bbox,
      verbatimQuote: active.verbatimQuote,
      showingSuperseded: false,
    };
  }, [active, showingSuperseded]);

  const currentClauseOverlayId =
    selectedOverlayClauseId ?? activeView?.clauseId ?? "";

  const activePdfId = activeView?.pdfId ?? null;
  const activePageNumber = activeView?.pageNumber ?? null;

  const assetKey =
    activePdfId !== null && activePageNumber !== null
      ? `${activePdfId}:${activePageNumber}:${adminApiKey ? "auth" : "pub"}:${reloadNonce}`
      : "";

  const [pageAsset, setPageAsset] = useState<PageAssetState>({
    key: "",
    status: "loading",
    metadata: null,
    imageSrc: null,
    isBlobUrl: false,
    errorText: null,
  });

  useEffect(() => {
    setShowingSuperseded(false);
    setSelectedOverlayClauseId(null);
  }, [active?.id]);

  useEffect(() => {
    if (activePdfId === null || activePageNumber === null) {
      return;
    }
    const controller = new AbortController();
    let createdBlobUrl: string | null = null;
    let cancelled = false;

    setPageAsset({
      key: assetKey,
      status: "loading",
      metadata: null,
      imageSrc: adminApiKey
        ? null
        : getContractPageImageUrl(activePdfId, activePageNumber),
      isBlobUrl: false,
      errorText: null,
    });

    const load = async () => {
      try {
        const metadataPromise = fetchContractPageMetadata(
          activePdfId,
          activePageNumber,
          { adminApiKey, signal: controller.signal },
        );

        let metadata: ContractPageMetadataApi;
        let imageSrc = getContractPageImageUrl(activePdfId, activePageNumber);
        let isBlobUrl = false;

        if (adminApiKey) {
          const [loadedMetadata, imageResult] = await Promise.all([
            metadataPromise,
            fetchContractPageBlob(activePdfId, activePageNumber, {
              adminApiKey,
              signal: controller.signal,
            }),
          ]);
          if (cancelled) {
            return;
          }
          metadata = loadedMetadata;
          createdBlobUrl = URL.createObjectURL(imageResult.blob);
          imageSrc = createdBlobUrl;
          isBlobUrl = true;
        } else {
          metadata = await metadataPromise;
          if (cancelled) {
            return;
          }
        }
        setPageAsset({
          key: assetKey,
          status: "ready",
          metadata,
          imageSrc,
          isBlobUrl,
          errorText: null,
        });
      } catch (err) {
        if (cancelled) {
          return;
        }
        const message =
          err instanceof ApiClientError
            ? err.status === 401 || err.status === 403
              ? "Live mode requires a valid X-Admin-Key to load contract pages."
              : err.message
            : err instanceof Error
              ? err.message
              : "Failed to load contract page metadata.";
        setPageAsset({
          key: assetKey,
          status: "error",
          metadata: null,
          imageSrc: adminApiKey
            ? null
            : getContractPageImageUrl(activePdfId, activePageNumber),
          isBlobUrl: false,
          errorText: message,
        });
      }
    };

    void load();

    return () => {
      cancelled = true;
      controller.abort();
      if (createdBlobUrl) {
        URL.revokeObjectURL(createdBlobUrl);
      }
    };
  }, [activePageNumber, activePdfId, adminApiKey, assetKey]);

  const effectivePageAsset: PageAssetState = useMemo(() => {
    if (pageAsset.key === assetKey) {
      return pageAsset;
    }
    return {
      key: assetKey,
      status: "loading",
      metadata: null,
      imageSrc:
        !adminApiKey && activePdfId !== null && activePageNumber !== null
          ? getContractPageImageUrl(activePdfId, activePageNumber)
          : null,
      isBlobUrl: false,
      errorText: null,
    };
  }, [activePageNumber, activePdfId, adminApiKey, assetKey, pageAsset]);

  const forceMajeureCertificate = useMemo(() => {
    if (active?.forceMajeure) {
      return active.forceMajeure;
    }
    if (active?.trapClass === "force_majeure_eligibility") {
      return extractForceMajeureFromUnlockMoves(unlockMoves, {
        clauseId: active.clauseId,
        entityId: active.entityId,
      });
    }
    return extractForceMajeureFromUnlockMoves(unlockMoves);
  }, [active, unlockMoves]);

  const resolvedState: DataRegionState =
    dataState === "ready" && normalized.length === 0 ? "empty" : dataState;

  const contradictionList = (
    <div
      role="listbox"
      aria-label="Flagged contract contradictions"
      className="divide-y divide-rule border-b border-rule"
    >
      {normalized.map((item) => {
        const isSelected = active?.id === item.id;
        const badgeColor =
          item.severityTier === "critical"
            ? "text-error"
            : item.severityTier === "high"
              ? "text-warn"
              : "text-ink-2";

        return (
          <button
            key={item.id}
            type="button"
            role="option"
            aria-selected={isSelected}
            data-testid={`contradiction-item-${item.clauseId}`}
            onClick={() => handleSelectContradiction(item)}
            className={`w-full text-left px-sm py-xs flex flex-col gap-3xs transition-colors duration-micro ease-ct-out cursor-pointer ${
              isSelected
                ? "bg-paper-2 border-l-2 border-l-error"
                : "bg-paper hover:bg-paper-2 border-l-2 border-l-transparent"
            }`}
          >
            <div className="flex items-center justify-between gap-sm">
              <span className={`ct-measure text-xs font-medium ${badgeColor}`}>
                {item.severityLabel}
              </span>
              <span className="ct-measure text-xs text-error shrink-0">
                {item.deltaBadgeLabel}
              </span>
            </div>
            <div className="flex items-center justify-between gap-sm text-xs">
              <span className="text-ink font-medium truncate">
                Clause {item.clauseId} · {item.erpTable}
              </span>
              <span className="ct-measure text-muted shrink-0">
                {item.pdfId} p.{item.pageNumber}
              </span>
            </div>
            <span className="ct-measure text-[11px] text-muted-2 truncate">
              bbox [{item.bbox.map((v) => v.toFixed(2)).join(", ")}]
            </span>
          </button>
        );
      })}
    </div>
  );

  return (
    <div id="forensic-evidence-slot" className="h-full flex flex-col min-h-0">
      <CtStateFrame
        state={resolvedState}
        emptyTitle="No legal contradictions flagged"
        emptyDescription="Verified PyMuPDF bounding-box citations and contradicting Postgres erp.* rows appear here once contracts_rag_agent finishes."
        emptyActionLabel={onRetry ? "Inject disruption" : undefined}
        onEmptyAction={onRetry}
        errorMessage={errorMessage}
        onRetry={onRetry}
      >
        {active && activeView ? (
          <div className="flex flex-col min-h-0 flex-1">
            {contradictionList}

            {!splitExpanded || layout === "split" ? (
              <ForensicSplitViewer
                active={active}
                activeView={activeView}
                pageAsset={effectivePageAsset}
                zoom={zoom}
                onZoomChange={setZoom}
                onReloadPage={() => setReloadNonce((n) => n + 1)}
                onSelectPageClause={(clause) =>
                  setSelectedOverlayClauseId(clause.clause_id)
                }
                onToggleSuperseded={() => {
                  setShowingSuperseded((prev) => {
                    const next = !prev;
                    setSelectedOverlayClauseId(
                      next && active.supersededCitation
                        ? active.supersededCitation.clause_id
                        : active.clauseId,
                    );
                    return next;
                  });
                }}
                selectedOverlayClauseId={currentClauseOverlayId}
                forceMajeureCertificate={forceMajeureCertificate}
                wideSplit={layout === "split"}
                onExpandSplit={
                  layout === "auto" ? () => setSplitExpanded(true) : undefined
                }
              />
            ) : (
              <div className="p-sm flex items-center justify-between gap-sm border-t border-rule bg-paper-2">
                <span className="ct-measure text-xs text-muted">
                  Split-screen active · § {currentClauseOverlayId}
                </span>
                <CtButton
                  variant="default"
                  onClick={() => setSplitExpanded(false)}
                >
                  Dock inline
                </CtButton>
              </div>
            )}

            {/* Expanded full-viewport Split-Screen Forensic Dialog */}
            {splitExpanded && layout === "auto" ? (
              <div
                role="dialog"
                aria-modal="true"
                aria-label="Forensic Evidence Split-Screen Inspector"
                data-testid="forensic-split-modal"
                className="fixed inset-0 z-[400] bg-paper-3/92 flex items-stretch justify-center p-md"
              >
                <div className="ct-ticks w-full max-w-[1600px] bg-paper border border-rule-2 flex flex-col min-h-0 overflow-hidden">
                  <header className="flex flex-wrap items-center justify-between gap-sm px-md py-sm border-b border-rule bg-paper-2 shrink-0">
                    <div className="min-w-0">
                      <div className="flex items-center gap-xs">
                        <span className="ct-measure text-xs font-medium text-error">
                          {active.severityLabel}
                        </span>
                        <span className="text-xs text-muted">
                          {scenarioId ? `${scenarioId} · ` : ""}
                          {scenarioTitle ?? "Forensic Evidence Split-Screen"}
                        </span>
                      </div>
                      <h2 className="text-section font-medium text-ink mt-3xs truncate">
                        PDF Clause {activeView.clauseId} ({activeView.pdfId} p.
                        {activeView.pageNumber}) vs {active.erpTable}{" "}
                        {active.erpRecordPk}
                      </h2>
                    </div>

                    <div className="flex items-center gap-xs shrink-0">
                      {normalized.length > 1 ? (
                        <div className="flex items-center gap-3xs mr-xs">
                          {normalized.map((item) => (
                            <button
                              key={item.id}
                              type="button"
                              onClick={() => handleSelectContradiction(item)}
                              aria-pressed={item.id === active.id}
                              className={`ct-measure text-xs px-xs py-3xs border cursor-pointer ${
                                item.id === active.id
                                  ? "border-error bg-error-soft text-error"
                                  : "border-rule-2 bg-paper text-muted hover:text-ink"
                              }`}
                            >
                              § {item.clauseId}
                            </button>
                          ))}
                        </div>
                      ) : null}
                      <CtButton
                        variant="default"
                        onClick={() => setSplitExpanded(false)}
                      >
                        Close (Esc)
                      </CtButton>
                    </div>
                  </header>

                  <ForensicSplitViewer
                    active={active}
                    activeView={activeView}
                    pageAsset={effectivePageAsset}
                    zoom={zoom}
                    onZoomChange={setZoom}
                    onReloadPage={() => setReloadNonce((n) => n + 1)}
                    onSelectPageClause={(clause) =>
                      setSelectedOverlayClauseId(clause.clause_id)
                    }
                    onToggleSuperseded={() => {
                      setShowingSuperseded((prev) => {
                        const next = !prev;
                        setSelectedOverlayClauseId(
                          next && active.supersededCitation
                            ? active.supersededCitation.clause_id
                            : active.clauseId,
                        );
                        return next;
                      });
                    }}
                    selectedOverlayClauseId={currentClauseOverlayId}
                    forceMajeureCertificate={forceMajeureCertificate}
                    wideSplit
                  />
                </div>
              </div>
            ) : null}
          </div>
        ) : null}
      </CtStateFrame>
    </div>
  );
}
