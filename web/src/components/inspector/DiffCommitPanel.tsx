"use client";

import { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import type {
  DataRegionState,
  ErpExecutionReceipt,
  HitlDecision,
  HitlInterruptPayload,
  LegalNoticePacket,
  LegalPacketCitation,
  PostMortemDownloadReceipt,
  RunOutcome,
  TelemetryProofRecord,
} from "@/types/control-tower";
import {
  formatShortHash,
  isSha256Hex,
  parseUnifiedSqlDiff,
  type ParsedDiffLine,
  type ParsedSqlDiff,
  type SqlTokenKind,
} from "@/lib/sql-diff";
import { CtButton, CtStateFrame } from "@/components/ui/Primitives";

export type ArtifactTab = "sql" | "legal";

export interface DiffCommitPanelProps {
  /** Data-region state of the parent stream/HITL loader. */
  state: DataRegionState;
  /** Latest `interrupt_waiting` payload (or GET /hitl/{thread_id} response). */
  hitlPayload: HitlInterruptPayload | null;
  /** Final receipt returned by `erp_committed` after HITL approval. */
  receipt: ErpExecutionReceipt | null;
  /** Final branch outcome emitted by `run_completed`. */
  outcome: RunOutcome | null;
  /** True while POST /hitl/{thread_id}/resume is in flight. */
  submitting?: boolean;
  /** Error surfaced from stream or HITL resume call. */
  errorMessage?: string | null;
  /** Retry handler for the error state frame (re-run or re-fetch HITL payload). */
  onRetry?: () => void;
  /** Submit operator APPROVED/REJECTED decision for atomic ledger execution. */
  onSubmitDecision?: (params: {
    decision: HitlDecision;
    actor: string;
    notes: string;
    selectedPlanId?: string | null;
  }) => void;
  /** Optional hook to open the cited PDF clause inside the Evidence inspector. */
  onInspectCitation?: (citation: LegalPacketCitation) => void;
  /** Optional handler to download the signed ReportLab Post-mortem PDF (V20-05). */
  onDownloadPostMortem?: () => void;
  postMortemDownloading?: boolean;
  postMortemReceipt?: PostMortemDownloadReceipt | null;
  postMortemError?: string | null;
  /** Optional hook to open the Why-this-plan explainability drawer. */
  onOpenWhyThisPlan?: () => void;
}

const EUR_FORMATTER = new Intl.NumberFormat("en-IE", {
  style: "currency",
  currency: "EUR",
  maximumFractionDigits: 2,
});

const TOKEN_CLASS_MAP: Record<SqlTokenKind, string> = {
  keyword: "text-accent-2 font-medium",
  table: "text-warn font-medium",
  string: "text-success",
  number: "text-ink",
  punctuation: "text-muted",
  plain: "text-ink-2",
};

const KNOWN_ERP_TABLES = [
  "erp.shipments",
  "erp.allocations",
  "erp.inventory",
] as const;

function formatBytes(bytes: number): string {
  if (bytes < 1024) {
    return `${bytes} B`;
  }
  if (bytes < 1024 * 1024) {
    return `${(bytes / 1024).toFixed(1)} KB`;
  }
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function formatUtcTimestamp(raw: string | null | undefined): string {
  if (!raw) {
    return "—";
  }
  const date = new Date(raw);
  if (Number.isNaN(date.getTime())) {
    return raw;
  }
  return date.toISOString().replace("T", " ").replace(/\.\d+Z$/, "Z");
}

function CopyButton({
  value,
  label = "Copy",
  ariaLabel,
  className = "",
}: {
  value: string;
  label?: string;
  ariaLabel?: string;
  className?: string;
}) {
  const [status, setStatus] = useState<"idle" | "copied" | "failed">("idle");

  useEffect(() => {
    if (status === "idle") {
      return;
    }
    const timer = window.setTimeout(() => setStatus("idle"), 1600);
    return () => window.clearTimeout(timer);
  }, [status]);

  const handleCopy = useCallback(() => {
    if (!value) {
      return;
    }
    const clipboard = typeof navigator !== "undefined" ? navigator.clipboard : undefined;
    if (!clipboard?.writeText) {
      setStatus("failed");
      return;
    }
    clipboard
      .writeText(value)
      .then(() => setStatus("copied"))
      .catch(() => setStatus("failed"));
  }, [value]);

  const text =
    status === "copied" ? "Copied" : status === "failed" ? "Unavailable" : label;

  return (
    <button
      type="button"
      onClick={handleCopy}
      aria-label={ariaLabel ?? label}
      className={`ct-measure text-xs px-xs py-3xs border border-rule-2 bg-paper text-ink-2 hover:text-ink hover:border-muted hover:bg-paper-2 transition-colors duration-micro ease-ct-out cursor-pointer shrink-0 ${className}`.trim()}
    >
      {text}
    </button>
  );
}

function HashDigestRow({
  label,
  digest,
  defaultExpanded = false,
}: {
  label: string;
  digest: string | null | undefined;
  defaultExpanded?: boolean;
}) {
  const [expanded, setExpanded] = useState(defaultExpanded);
  const valid = isSha256Hex(digest);

  return (
    <div className="flex flex-col gap-3xs py-2xs border-b last:border-b-0 border-rule-2">
      <div className="flex items-center justify-between gap-xs">
        <span className="text-xs text-muted shrink-0">{label}</span>
        <div className="flex items-center gap-2xs min-w-0">
          <button
            type="button"
            disabled={!digest}
            onClick={() => setExpanded((open) => !open)}
            title={digest ?? "No hash generated"}
            className={`ct-measure text-xs truncate cursor-pointer disabled:cursor-default ${
              valid ? "text-ink-2 hover:text-ink" : "text-muted-2"
            }`}
          >
            {digest ? (expanded ? "Collapse" : formatShortHash(digest, 10)) : "pending"}
          </button>
          {digest ? (
            <CopyButton
              value={digest}
              label="Copy"
              ariaLabel={`Copy ${label}`}
            />
          ) : null}
        </div>
      </div>
      {expanded && digest ? (
        <code className="ct-measure text-xs text-ink break-all bg-paper-3 border border-rule px-xs py-2xs select-all">
          {digest}
        </code>
      ) : null}
    </div>
  );
}

function DiffLineRow({
  line,
  wrapLines,
}: {
  line: ParsedDiffLine;
  wrapLines: boolean;
}) {
  if (line.kind === "hunk") {
    return (
      <tr className="bg-accent-2-soft/70 border-y border-rule">
        <td
          colSpan={3}
          className="ct-measure text-xs text-accent-2 px-xs py-3xs select-none"
        >
          {line.text}
        </td>
      </tr>
    );
  }

  const rowClass =
    line.kind === "add"
      ? "bg-success-soft/70 border-l-2 border-l-success"
      : line.kind === "del"
        ? "bg-error-soft/70 border-l-2 border-l-error"
        : "bg-paper-3 border-l-2 border-l-transparent";

  const sigilClass =
    line.kind === "add"
      ? "text-success"
      : line.kind === "del"
        ? "text-error"
        : "text-muted-2";

  const sigil = line.kind === "add" ? "+" : line.kind === "del" ? "-" : " ";

  return (
    <tr className={`${rowClass} border-b border-rule/40 last:border-b-0`}>
      <td className="ct-measure text-xs text-muted text-right pl-xs pr-2xs py-2xs select-none align-top w-[34px]">
        {line.oldLine ?? ""}
      </td>
      <td className="ct-measure text-xs text-muted text-right pr-xs py-2xs select-none align-top border-r border-rule w-[34px]">
        {line.newLine ?? ""}
      </td>
      <td
        className={`ct-measure text-xs leading-[1.45] px-xs py-2xs align-top ${
          wrapLines ? "whitespace-pre-wrap break-words" : "whitespace-pre"
        }`}
      >
        <span className={`${sigilClass} inline-block w-3 select-none`} aria-hidden="true">
          {sigil}
        </span>
        {line.tokens.map((token, idx) => (
          <span key={idx} className={TOKEN_CLASS_MAP[token.kind]}>
            {token.value}
          </span>
        ))}
      </td>
    </tr>
  );
}

function SqlDiffView({
  parsedDiff,
  rawSqlDiff,
  infeasible,
  mutationCount,
}: {
  parsedDiff: ParsedSqlDiff;
  rawSqlDiff: string;
  infeasible: boolean;
  mutationCount: number;
}) {
  const [tableFilter, setTableFilter] = useState<string>("all");
  const [wrapLines, setWrapLines] = useState(true);

  const visibleSections = useMemo(() => {
    if (tableFilter === "all") {
      return parsedDiff.sections;
    }
    return parsedDiff.sections.filter((section) => section.table === tableFilter);
  }, [parsedDiff.sections, tableFilter]);

  if (parsedDiff.sections.length === 0) {
    return (
      <div className="p-md flex flex-col gap-xs border-b border-rule bg-paper-3">
        <p className="text-xs font-medium text-warn">
          {infeasible
            ? "Plan INFEASIBLE — no executable ERP SQL diff generated"
            : mutationCount === 0
              ? "Zero ERP row mutations queued"
              : "No unified diff lines available"}
        </p>
        <p className="text-xs text-muted max-w-[56ch]">
          {infeasible
            ? "Resolve the IIS bottleneck via a Time-Travel constraint or Waiver / Force Majeure unlock fork before approving a commit."
            : "Only feasible plans with canonical diffs over erp.shipments, erp.allocations, or erp.inventory can be committed."}
        </p>
      </div>
    );
  }

  const filterTables = Array.from(
    new Set([
      ...parsedDiff.tables,
      ...KNOWN_ERP_TABLES.filter((table) => parsedDiff.tables.includes(table)),
    ]),
  );

  return (
    <div className="flex flex-col">
      {/* Toolbar: table filters + wrap/copy controls */}
      <div className="flex flex-wrap items-center justify-between gap-xs px-md py-xs border-b border-rule bg-paper-2">
        <div className="flex flex-wrap items-center gap-2xs" role="group" aria-label="Filter SQL diff by table">
          <button
            type="button"
            onClick={() => setTableFilter("all")}
            className={`ct-measure text-xs px-xs py-3xs border transition-colors duration-micro ease-ct-out cursor-pointer ${
              tableFilter === "all"
                ? "border-accent bg-accent-soft text-ink"
                : "border-rule-2 bg-paper text-muted hover:text-ink"
            }`}
          >
            All +{parsedDiff.totalAdded}/-{parsedDiff.totalRemoved}
          </button>
          {filterTables.map((table) => {
            const section = parsedDiff.sections.find((s) => s.table === table);
            const active = tableFilter === table;
            return (
              <button
                key={table}
                type="button"
                onClick={() => setTableFilter(table)}
                className={`ct-measure text-xs px-xs py-3xs border transition-colors duration-micro ease-ct-out cursor-pointer ${
                  active
                    ? "border-accent bg-accent-soft text-ink"
                    : "border-rule-2 bg-paper text-muted hover:text-ink"
                }`}
              >
                {table.replace(/^erp\./, "")}{" "}
                {section ? `+${section.addedCount}/-${section.removedCount}` : ""}
              </button>
            );
          })}
        </div>

        <div className="flex items-center gap-2xs shrink-0">
          <button
            type="button"
            onClick={() => setWrapLines((wrap) => !wrap)}
            className="ct-measure text-xs px-xs py-3xs border border-rule-2 bg-paper text-ink-2 hover:text-ink hover:border-muted transition-colors duration-micro ease-ct-out cursor-pointer"
          >
            {wrapLines ? "Scroll" : "Wrap"}
          </button>
          <CopyButton
            value={rawSqlDiff}
            label="Copy diff"
            ariaLabel="Copy unified SQL diff"
          />
        </div>
      </div>

      {/* Per-table unified diff blocks */}
      <div className="divide-y divide-rule">
        {visibleSections.map((section) => (
          <section key={`${section.table}-${section.header}`} aria-label={`SQL diff for ${section.table}`}>
            <div className="flex items-center justify-between gap-sm px-md py-2xs bg-paper-2 border-b border-rule">
              <div className="flex items-center gap-xs min-w-0">
                <span className="ct-measure text-xs font-medium text-ink truncate">
                  {section.table}
                </span>
                <span className="ct-measure text-xs text-muted-2 hidden sm:inline truncate">
                  {section.fromFile ?? `a/${section.table}`} →{" "}
                  {section.toFile ?? `b/${section.table}`}
                </span>
              </div>
              <div className="flex items-center gap-xs ct-measure text-xs shrink-0">
                <span className="text-success">+{section.addedCount}</span>
                <span className="text-error">-{section.removedCount}</span>
              </div>
            </div>

            <div className="overflow-x-auto bg-paper-3">
              <table className="w-full border-collapse text-left">
                <tbody>
                  {section.lines.map((line, index) => (
                    <DiffLineRow
                      key={`${section.table}-${index}`}
                      line={line}
                      wrapLines={wrapLines}
                    />
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        ))}
      </div>
    </div>
  );
}

function TelemetryProofRow({ proof }: { proof: TelemetryProofRecord }) {
  return (
    <div className="py-xs border-b last:border-b-0 border-rule-2 flex flex-col gap-3xs">
      <div className="flex items-center justify-between gap-xs">
        <span className="ct-measure text-xs font-medium text-accent-2">
          {proof.feed}
        </span>
        <span className="ct-measure text-xs text-muted">
          {proof.filename} · {formatBytes(proof.bytes)}
        </span>
      </div>
      <div className="flex items-center justify-between gap-xs">
        <code
          className="ct-measure text-xs text-ink-2 break-all min-w-0"
          title={proof.sha256}
        >
          sha256={proof.sha256}
        </code>
        <CopyButton
          value={proof.sha256}
          label="Copy"
          ariaLabel={`Copy ${proof.feed} SHA-256`}
        />
      </div>
      <div className="flex flex-wrap items-center justify-between gap-xs text-xs text-muted-2">
        <span className="ct-measure">
          fetched {formatUtcTimestamp(proof.fetched_at)}
        </span>
        <span className="truncate max-w-[260px]" title={proof.source_url}>
          {proof.source_url}
        </span>
      </div>
    </div>
  );
}

function LegalPacketView({
  packet,
  onInspectCitation,
}: {
  packet: LegalNoticePacket | null;
  onInspectCitation?: (citation: LegalPacketCitation) => void;
}) {
  const [rawOpen, setRawOpen] = useState(false);

  if (!packet) {
    return (
      <div className="p-md flex flex-col gap-xs bg-paper-3">
        <p className="text-xs font-medium text-warn">
          No auto-drafted legal dispatch packet attached
        </p>
        <p className="text-xs text-muted max-w-[56ch]">
          When clauses or Force Majeure / waiver escapes ground the selected plan,
          the packet embeds verbatim PDF citations and raw SHA-256 telemetry proofs here.
        </p>
      </div>
    );
  }

  const isForceMajeure = packet.notice_type === "INVOKE_FORCE_MAJEURE";

  return (
    <div className="flex flex-col divide-y divide-rule">
      {/* Header & Financial Terms */}
      <section className="p-md bg-paper-3 flex flex-col gap-sm">
        <div className="flex flex-wrap items-center justify-between gap-xs">
          <span
            className={`ct-measure text-xs font-medium px-xs py-3xs border ${
              isForceMajeure
                ? "border-warn text-warn bg-warn-soft"
                : "border-accent-2 text-accent-2 bg-accent-2-soft"
            }`}
          >
            {isForceMajeure ? "FORCE MAJEURE NOTICE" : "WAIVER INVOCATION"}
          </span>
          <span className="ct-measure text-xs text-muted">
            {formatUtcTimestamp(packet.issued_at)}
          </span>
        </div>

        <dl className="grid grid-cols-2 gap-x-md gap-y-xs text-xs">
          <div>
            <dt className="text-muted">Notice ID</dt>
            <dd className="ct-measure text-ink break-all">{packet.notice_id}</dd>
          </div>
          <div>
            <dt className="text-muted">Counterparty</dt>
            <dd className="ct-measure text-ink">{packet.counterparty}</dd>
          </div>
          <div>
            <dt className="text-muted">Subject</dt>
            <dd className="text-ink-2">{packet.subject}</dd>
          </div>
          <div>
            <dt className="text-muted">Unlock Move</dt>
            <dd className="ct-measure text-ink-2">{packet.unlock_id ?? "N/A"}</dd>
          </div>
          <div>
            <dt className="text-muted">Contractual Fee</dt>
            <dd className="ct-measure text-ink">
              {EUR_FORMATTER.format(packet.fee_eur)}
            </dd>
          </div>
          <div>
            <dt className="text-muted">Net ROI</dt>
            <dd
              className={`ct-measure ${
                typeof packet.net_roi_eur === "number" && packet.net_roi_eur > 0
                  ? "text-success"
                  : "text-ink-2"
              }`}
            >
              {typeof packet.net_roi_eur === "number"
                ? EUR_FORMATTER.format(packet.net_roi_eur)
                : "—"}
            </dd>
          </div>
        </dl>
      </section>

      {/* Verbatim PDF citations */}
      <section className="p-md flex flex-col gap-xs" aria-label="Verbatim PDF citations">
        <div className="flex items-center justify-between gap-xs">
          <h3 className="text-xs font-medium text-ink">
            Verbatim citations ({packet.citations.length})
          </h3>
          <span className="ct-measure text-xs text-muted">PyMuPDF bbox</span>
        </div>

        <div className="flex flex-col gap-sm">
          {packet.citations.map((citation, idx) => (
            <article
              key={`${citation.pdf_id}-${citation.clause_id}-${idx}`}
              className="border-l-2 border-l-accent-2 bg-paper-2 px-sm py-xs flex flex-col gap-2xs"
            >
              <div className="flex flex-wrap items-center justify-between gap-xs">
                <span className="ct-measure text-xs font-medium text-ink">
                  {citation.pdf_id} · p.{citation.page_number} · Clause{" "}
                  {citation.clause_id}
                </span>
                <span className="ct-measure text-xs text-muted">
                  {citation.doc_type}
                </span>
              </div>
              <blockquote className="text-xs text-ink-2 leading-relaxed">
                &ldquo;{citation.verbatim_quote}&rdquo;
              </blockquote>
              <div className="flex flex-wrap items-center justify-between gap-xs">
                <span className="ct-measure text-xs text-muted-2">
                  bbox [
                  {citation.bbox_json.map((coord) => coord.toFixed(4)).join(", ")}]
                </span>
                {onInspectCitation ? (
                  <button
                    type="button"
                    onClick={() => onInspectCitation(citation)}
                    className="ct-measure text-xs text-accent-2 hover:text-ink underline underline-offset-2 cursor-pointer"
                  >
                    Open PDF bbox
                  </button>
                ) : null}
              </div>
            </article>
          ))}
        </div>
      </section>

      {/* Raw telemetry SHA-256 proofs */}
      <section className="p-md flex flex-col gap-2xs" aria-label="Telemetry SHA-256 proofs">
        <div className="flex items-center justify-between gap-xs">
          <h3 className="text-xs font-medium text-ink">
            Raw telemetry proofs ({packet.telemetry_proofs.length})
          </h3>
          <span className="ct-measure text-xs text-success">SHA-256 verified</span>
        </div>
        <div>
          {packet.telemetry_proofs.map((proof) => (
            <TelemetryProofRow key={`${proof.feed}-${proof.sha256}`} proof={proof} />
          ))}
        </div>
      </section>

      {/* Statutory declaration & raw notice_text */}
      <section className="p-md flex flex-col gap-xs bg-paper-2">
        <h3 className="text-xs font-medium text-ink">Declaration</h3>
        <p className="text-xs text-ink-2 leading-relaxed">{packet.declaration}</p>
        <div className="flex items-center justify-between gap-xs pt-2xs border-t border-rule">
          <button
            type="button"
            aria-expanded={rawOpen}
            onClick={() => setRawOpen((open) => !open)}
            className="ct-measure text-xs text-ink-2 hover:text-ink cursor-pointer"
          >
            {rawOpen ? "Hide raw dispatch packet" : "Show raw dispatch packet"}
          </button>
          <CopyButton
            value={packet.notice_text}
            label="Copy packet"
            ariaLabel="Copy auto-drafted legal dispatch packet"
          />
        </div>
        {rawOpen ? (
          <pre className="ct-measure text-xs text-ink-2 bg-paper-3 border border-rule p-sm overflow-x-auto whitespace-pre-wrap break-words max-h-[260px]">
            {packet.notice_text}
          </pre>
        ) : null}
      </section>
    </div>
  );
}

function ExecutionReceiptView({
  receipt,
  outcome,
  idempotencyKey,
  diffSha256,
  legalNoticeSha256,
}: {
  receipt: ErpExecutionReceipt | null;
  outcome: RunOutcome | null;
  idempotencyKey: string;
  diffSha256: string | null;
  legalNoticeSha256: string | null;
}) {
  if (receipt) {
    const isReplay = receipt.already_executed && !receipt.applied;
    return (
      <section
        role="status"
        aria-live="polite"
        aria-label="ERP execution ledger receipt"
        className={`ct-ticks m-md border p-md flex flex-col gap-sm ${
          isReplay
            ? "border-accent-2 bg-accent-2-soft/50"
            : "border-success bg-success-soft/50"
        }`}
      >
        <div className="flex items-center justify-between gap-sm">
          <span
            className={`ct-measure text-xs font-medium ${
              isReplay ? "text-accent-2" : "text-success"
            }`}
          >
            {isReplay ? "IDEMPOTENT REPLAY · 0 WRITES" : "LEDGER COMMITTED · ACID"}
          </span>
          <span className="ct-measure text-xs text-ink">
            {receipt.rows_affected} row{receipt.rows_affected === 1 ? "" : "s"}
          </span>
        </div>

        <p className="text-xs text-ink-2">
          {isReplay
            ? "Duplicate execution blocked by erp.execution_ledger ON CONFLICT guard. Returning immutable original receipt."
            : "Approved ERP mutations and SHA-256 digests were persisted atomically in erp.execution_ledger."}
        </p>

        <dl className="grid grid-cols-1 gap-2xs border-t border-rule pt-xs text-xs">
          <div className="flex items-center justify-between gap-xs">
            <dt className="text-muted shrink-0">idempotency_key</dt>
            <dd className="ct-measure text-ink break-all text-right">
              {receipt.idempotency_key}
            </dd>
          </div>
          <div className="flex items-center justify-between gap-xs">
            <dt className="text-muted shrink-0">selected_plan</dt>
            <dd className="ct-measure text-ink">{receipt.selected_plan}</dd>
          </div>
          <div className="flex items-center justify-between gap-xs">
            <dt className="text-muted shrink-0">executed_by</dt>
            <dd className="ct-measure text-ink">{receipt.executed_by}</dd>
          </div>
          <div className="flex items-center justify-between gap-xs">
            <dt className="text-muted shrink-0">executed_at</dt>
            <dd className="ct-measure text-ink">
              {formatUtcTimestamp(receipt.executed_at)}
            </dd>
          </div>
        </dl>

        <div className="border-t border-rule pt-2xs">
          <HashDigestRow
            label="diff_sha256"
            digest={receipt.diff_sha256}
            defaultExpanded
          />
          <HashDigestRow
            label="legal_notice_sha256"
            digest={receipt.legal_notice_sha256}
            defaultExpanded
          />
        </div>
      </section>
    );
  }

  if (outcome === "rejected") {
    return (
      <section
        role="status"
        aria-live="polite"
        aria-label="HITL rejection notice"
        className="ct-ticks m-md border border-warn bg-warn-soft/50 p-md flex flex-col gap-xs"
      >
        <span className="ct-measure text-xs font-medium text-warn">
          PLAN REJECTED · 0 MUTATIONS
        </span>
        <p className="text-xs text-ink-2">
          Operator rejected this branch at the HITL gate. No rows were mutated in{" "}
          <code className="ct-measure">erp.*</code>. Fork a new Time-Travel branch to
          propose an alternative plan.
        </p>
        <div className="border-t border-rule pt-2xs">
          <HashDigestRow label="idempotency_key" digest={idempotencyKey} />
          <HashDigestRow label="diff_sha256" digest={diffSha256} />
          <HashDigestRow label="legal_notice_sha256" digest={legalNoticeSha256} />
        </div>
      </section>
    );
  }

  if (outcome === "approved_no_commit") {
    return (
      <section
        role="status"
        aria-live="polite"
        className="ct-ticks m-md border border-warn bg-warn-soft/50 p-md flex flex-col gap-xs"
      >
        <span className="ct-measure text-xs font-medium text-warn">
          APPROVED · NO COMMIT EXECUTED
        </span>
        <p className="text-xs text-ink-2">
          Plan had no executable mutations or was infeasible, so{" "}
          <code className="ct-measure">erp.execution_ledger</code> was left untouched.
        </p>
      </section>
    );
  }

  return null;
}

/**
 * Dual Dry-Run Git SQL Diff + Auto-Drafted Legal Packet + Atomic HITL Commit Panel.
 *
 * Implements the D17/D18 Commit inspector tab against the live FastAPI HITL
 * endpoints (`GET /incidents/{id}/hitl/{thread}` and `POST .../resume`).
 */
export function DiffCommitPanel({
  state,
  hitlPayload,
  receipt,
  outcome,
  submitting = false,
  errorMessage = null,
  onRetry,
  onSubmitDecision,
  onInspectCitation,
  onDownloadPostMortem,
  postMortemDownloading = false,
  postMortemReceipt = null,
  postMortemError = null,
  onOpenWhyThisPlan,
}: DiffCommitPanelProps) {
  const actorInputId = useId();
  const notesInputId = useId();

  const [artifactTab, setArtifactTab] = useState<ArtifactTab>("sql");
  const sqlTabRef = useRef<HTMLButtonElement>(null);
  const legalTabRef = useRef<HTMLButtonElement>(null);
  const [actor, setActor] = useState("ops-lead");
  const [notes, setNotes] = useState("");
  const [actorError, setActorError] = useState<string | null>(null);
  const [confirmingDecision, setConfirmingDecision] = useState<HitlDecision | null>(
    null,
  );

  const dryRunDiff = hitlPayload?.dry_run_diff ?? null;
  const legalPacket = hitlPayload?.legal_notice_packet ?? null;
  const idempotencyKey =
    receipt?.idempotency_key ??
    dryRunDiff?.idempotency_key ??
    hitlPayload?.idempotency_key ??
    "";
  const diffSha256 = receipt?.diff_sha256 ?? dryRunDiff?.diff_sha256 ?? null;
  const legalNoticeSha256 =
    receipt?.legal_notice_sha256 ??
    dryRunDiff?.legal_notice_sha256 ??
    legalPacket?.legal_notice_sha256 ??
    null;

  // Reset pending inline confirmation whenever the active branch/diff changes
  useEffect(() => {
    setConfirmingDecision(null);
    setActorError(null);
  }, [idempotencyKey, hitlPayload?.branch_id, diffSha256]);

  const parsedDiff = useMemo(
    () => parseUnifiedSqlDiff(dryRunDiff?.sql_diff),
    [dryRunDiff?.sql_diff],
  );

  const mutationCount =
    dryRunDiff?.mutation_count ??
    dryRunDiff?.rows_affected ??
    Math.max(parsedDiff.totalAdded, parsedDiff.totalRemoved);
  const infeasible = Boolean(hitlPayload?.infeasible);
  const selectedPlanId =
    dryRunDiff?.plan_id ??
    (typeof hitlPayload?.selected_plan?.plan_id === "string"
      ? hitlPayload.selected_plan.plan_id
      : null);

  const isFinalized =
    receipt !== null || outcome === "rejected" || outcome === "approved_no_commit";

  const canApproveCommit =
    !infeasible &&
    mutationCount > 0 &&
    isSha256Hex(diffSha256) &&
    isSha256Hex(legalNoticeSha256) &&
    Boolean(idempotencyKey) &&
    Boolean(onSubmitDecision) &&
    !submitting &&
    !isFinalized;

  const approveBlockedReason = infeasible
    ? "Commit blocked: plan is INFEASIBLE."
    : mutationCount === 0
      ? "Commit blocked: 0 ERP mutations queued."
      : !isSha256Hex(diffSha256) || !isSha256Hex(legalNoticeSha256)
        ? "Commit blocked: missing SHA-256 dry-run digests."
        : null;

  const handleRequestConfirmation = (decision: HitlDecision) => {
    const trimmedActor = actor.trim();
    if (!trimmedActor) {
      setActorError("Enter an operator actor identifier before deciding.");
      return;
    }
    setActorError(null);
    setConfirmingDecision(decision);
  };

  const handleConfirmDecision = () => {
    if (!confirmingDecision || !onSubmitDecision) {
      return;
    }
    const trimmedActor = actor.trim();
    if (!trimmedActor) {
      setActorError("Enter an operator actor identifier before deciding.");
      setConfirmingDecision(null);
      return;
    }
    setActorError(null);
    const chosen = confirmingDecision;
    setConfirmingDecision(null);
    onSubmitDecision({
      decision: chosen,
      actor: trimmedActor,
      notes: notes.trim(),
      selectedPlanId,
    });
  };

  const handleTabKeyDown = (event: React.KeyboardEvent<HTMLDivElement>) => {
    let nextTab: ArtifactTab | null = null;
    if (event.key === "ArrowRight" && artifactTab === "sql") {
      nextTab = "legal";
    } else if (event.key === "ArrowLeft" && artifactTab === "legal") {
      nextTab = "sql";
    } else if (event.key === "Home") {
      nextTab = "sql";
    } else if (event.key === "End") {
      nextTab = "legal";
    }
    if (!nextTab) {
      return;
    }
    event.preventDefault();
    setArtifactTab(nextTab);
    (nextTab === "sql" ? sqlTabRef : legalTabRef).current?.focus();
  };

  const hasContent = Boolean(hitlPayload || receipt);
  const effectiveState: DataRegionState =
    state === "error" && !hasContent
      ? "error"
      : state === "loading" && !hasContent
        ? "loading"
        : !hasContent
          ? "empty"
          : "ready";

  return (
    <div className="flex flex-col min-h-full bg-paper">
      <CtStateFrame
        state={effectiveState}
        emptyTitle="No SQL diff queued"
        emptyDescription="Git-style Postgres dry-run diffs, Auto-Drafted Legal Notices, and idempotency_key commit receipts surface here once the pipeline pauses at the HITL gate."
        errorMessage={errorMessage}
        onRetry={onRetry}
        loadingRows={4}
      >
        <div className="flex flex-col">
          {/* Top summary bar */}
          <header className="px-md py-sm border-b border-rule bg-paper-2 flex flex-col gap-xs">
            <div className="flex flex-wrap items-center justify-between gap-xs">
              <div className="flex items-center gap-xs min-w-0">
                <span className="ct-measure text-xs font-medium text-ink">
                  {hitlPayload?.branch_id ?? "v1"}
                </span>
                <span className="text-muted-2">/</span>
                <span className="ct-measure text-xs text-ink-2 truncate">
                  {selectedPlanId ?? receipt?.selected_plan ?? "PENDING"}
                </span>
              </div>
              <span
                className={`ct-measure text-xs font-medium px-xs py-3xs border ${
                  receipt
                    ? "border-success text-success bg-success-soft"
                    : outcome === "rejected"
                      ? "border-warn text-warn bg-warn-soft"
                      : infeasible
                        ? "border-error text-error bg-error-soft"
                        : "border-warn text-warn bg-warn-soft"
                }`}
              >
                {receipt
                  ? receipt.already_executed
                    ? "REPLAYED"
                    : "COMMITTED"
                  : outcome === "rejected"
                    ? "REJECTED"
                    : infeasible
                      ? "INFEASIBLE"
                      : "AWAITING HITL"}
              </span>
            </div>

            <div className="flex flex-wrap items-center justify-between gap-xs text-xs">
              <span className="ct-measure text-muted">
                {mutationCount} mutation{mutationCount === 1 ? "" : "s"} ·{" "}
                <span className="text-success">+{parsedDiff.totalAdded}</span> /{" "}
                <span className="text-error">-{parsedDiff.totalRemoved}</span>
              </span>
              <div className="flex items-center gap-xs shrink-0">
                {onOpenWhyThisPlan ? (
                  <button
                    type="button"
                    onClick={onOpenWhyThisPlan}
                    className="ct-measure text-[11px] px-xs py-[2px] border border-rule-2 bg-paper text-ink-2 hover:text-ink hover:border-muted cursor-pointer"
                  >
                    Why this plan?
                  </button>
                ) : null}
                {onDownloadPostMortem ? (
                  <CtButton
                    type="button"
                    data-testid="post-mortem-pdf-btn"
                    loading={postMortemDownloading}
                    onClick={onDownloadPostMortem}
                    className="!min-h-[24px] !text-[11px] !px-xs"
                  >
                    Post-mortem PDF
                  </CtButton>
                ) : null}
              </div>
            </div>

            {postMortemReceipt ? (
              <div
                data-testid="post-mortem-receipt-banner"
                className="border-t border-rule pt-2xs flex flex-wrap items-center justify-between gap-xs text-[11px] ct-measure"
              >
                <span className="text-success truncate">
                  Signed PDF: {postMortemReceipt.filename} (€{postMortemReceipt.costEur})
                </span>
                {postMortemReceipt.pdfSha256 ? (
                  <span className="text-accent-2 shrink-0">
                    sha:{postMortemReceipt.pdfSha256.slice(0, 10)}…
                  </span>
                ) : null}
              </div>
            ) : null}

            {postMortemError ? (
              <p role="alert" className="text-[11px] text-error">
                {postMortemError}
              </p>
            ) : null}
          </header>

          {/* Idempotency key & SHA-256 fingerprint strip */}
          <section
            aria-label="Idempotency key and SHA-256 digests"
            className="px-md py-xs border-b border-rule bg-paper"
          >
            <div className="flex items-center justify-between gap-xs py-2xs border-b border-rule-2">
              <span className="text-xs text-muted shrink-0">idempotency_key</span>
              <div className="flex items-center gap-2xs min-w-0">
                <code className="ct-measure text-xs text-ink break-all text-right">
                  {idempotencyKey || "—"}
                </code>
                {idempotencyKey ? (
                  <CopyButton
                    value={idempotencyKey}
                    label="Copy"
                    ariaLabel="Copy idempotency key"
                  />
                ) : null}
              </div>
            </div>
            <HashDigestRow label="diff_sha256" digest={diffSha256} />
            <HashDigestRow label="legal_notice_sha256" digest={legalNoticeSha256} />
          </section>

          {/* Post-decision Ledger Receipt / Rejection banner */}
          <ExecutionReceiptView
            receipt={receipt}
            outcome={outcome}
            idempotencyKey={idempotencyKey}
            diffSha256={diffSha256}
            legalNoticeSha256={legalNoticeSha256}
          />

          {/* Inline runtime error banner when HITL resume fails */}
          {errorMessage && hasContent ? (
            <div
              role="alert"
              className="mx-md mt-sm border-l-2 border-error bg-error-soft px-sm py-xs flex items-start justify-between gap-sm"
            >
              <p className="text-xs text-ink">{errorMessage}</p>
              {onRetry ? (
                <button
                  type="button"
                  onClick={onRetry}
                  className="ct-measure text-xs text-ink underline underline-offset-2 shrink-0 cursor-pointer"
                >
                  Retry
                </button>
              ) : null}
            </div>
          ) : null}

          {/* Atomic HITL Approve / Reject Controls */}
          {!isFinalized && hitlPayload ? (
            <section
              aria-label="HITL approval controls"
              className="px-md py-sm border-b border-rule bg-paper-2 flex flex-col gap-xs"
            >
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-xs">
                <div className="flex flex-col gap-3xs">
                  <label htmlFor={actorInputId} className="text-xs text-muted">
                    Operator actor
                  </label>
                  <input
                    id={actorInputId}
                    type="text"
                    value={actor}
                    disabled={submitting}
                    onChange={(event) => {
                      setActor(event.target.value);
                      if (actorError) {
                        setActorError(null);
                      }
                    }}
                    aria-invalid={actorError ? "true" : undefined}
                    className="ct-input ct-measure"
                    placeholder="ops-lead"
                  />
                </div>
                <div className="flex flex-col gap-3xs">
                  <label htmlFor={notesInputId} className="text-xs text-muted">
                    Audit note (optional)
                  </label>
                  <input
                    id={notesInputId}
                    type="text"
                    value={notes}
                    disabled={submitting}
                    onChange={(event) => setNotes(event.target.value)}
                    className="ct-input"
                    placeholder="Verified against clause 11.3"
                  />
                </div>
              </div>

              {actorError ? (
                <p role="alert" className="text-xs text-error">
                  {actorError}
                </p>
              ) : null}

              {confirmingDecision ? (
                <div
                  role="region"
                  aria-label="Atomic HITL confirmation"
                  className={`ct-ticks border p-sm flex flex-col gap-xs ${
                    confirmingDecision === "APPROVED"
                      ? "border-success bg-success-soft/40"
                      : "border-error bg-error-soft/40"
                  }`}
                >
                  <p className="text-xs font-medium text-ink">
                    {confirmingDecision === "APPROVED"
                      ? `Confirm atomic ACID commit (${mutationCount} mutation${
                          mutationCount === 1 ? "" : "s"
                        })?`
                      : "Confirm rejection of this branch?"}
                  </p>
                  <p className="ct-measure text-xs text-ink-2 break-all">
                    {confirmingDecision === "APPROVED"
                      ? `Claims ${idempotencyKey} in erp.execution_ledger (ON CONFLICT DO NOTHING). diff=${formatShortHash(
                          diffSha256,
                          10,
                        )} · legal=${formatShortHash(legalNoticeSha256, 10)}`
                      : `Records REJECTED decision by ${actor.trim()}. 0 rows mutated in erp.*.`}
                  </p>
                  <div className="flex items-center justify-end gap-xs">
                    <CtButton
                      variant="ghost"
                      onClick={() => setConfirmingDecision(null)}
                      disabled={submitting}
                    >
                      Cancel
                    </CtButton>
                    <CtButton
                      variant={
                        confirmingDecision === "APPROVED" ? "primary" : "danger"
                      }
                      loading={submitting}
                      onClick={handleConfirmDecision}
                    >
                      {confirmingDecision === "APPROVED"
                        ? "Confirm atomic commit"
                        : "Confirm rejection"}
                    </CtButton>
                  </div>
                </div>
              ) : (
                <div className="flex flex-wrap items-center justify-between gap-xs pt-2xs">
                  <span className="text-xs text-muted">
                    {approveBlockedReason ??
                      "Guarded by erp.execution_ledger ACID transaction."}
                  </span>
                  <div className="flex items-center gap-xs shrink-0">
                    <CtButton
                      variant="danger"
                      disabled={submitting || !onSubmitDecision}
                      onClick={() => handleRequestConfirmation("REJECTED")}
                    >
                      Reject
                    </CtButton>
                    <CtButton
                      variant="primary"
                      loading={submitting}
                      disabled={!canApproveCommit}
                      onClick={() => handleRequestConfirmation("APPROVED")}
                    >
                      Approve & commit
                    </CtButton>
                  </div>
                </div>
              )}
            </section>
          ) : null}

          {/* Dual Artifact Tabs: Git SQL Diff vs Legal Dispatch Packet */}
          <div
            role="tablist"
            aria-label="Dry-run artifacts"
            onKeyDown={handleTabKeyDown}
            className="grid grid-cols-2 border-b border-rule bg-paper"
          >
            <button
              ref={sqlTabRef}
              type="button"
              role="tab"
              id="ct-commit-tab-sql"
              aria-selected={artifactTab === "sql"}
              aria-controls="ct-commit-panel-sql"
              tabIndex={artifactTab === "sql" ? 0 : -1}
              onClick={() => setArtifactTab("sql")}
              className={`px-md py-xs text-xs font-medium flex items-center justify-between border-r border-rule transition-colors duration-micro ease-ct-out cursor-pointer ${
                artifactTab === "sql"
                  ? "bg-paper-2 text-ink border-b-2 border-b-accent"
                  : "bg-paper text-muted hover:text-ink hover:bg-paper-2"
              }`}
            >
              <span>SQL Dry-Run Diff</span>
              <span className="ct-measure text-muted-2">
                {parsedDiff.sections.length}
              </span>
            </button>
            <button
              ref={legalTabRef}
              type="button"
              role="tab"
              id="ct-commit-tab-legal"
              aria-selected={artifactTab === "legal"}
              aria-controls="ct-commit-panel-legal"
              tabIndex={artifactTab === "legal" ? 0 : -1}
              onClick={() => setArtifactTab("legal")}
              className={`px-md py-xs text-xs font-medium flex items-center justify-between transition-colors duration-micro ease-ct-out cursor-pointer ${
                artifactTab === "legal"
                  ? "bg-paper-2 text-ink border-b-2 border-b-accent"
                  : "bg-paper text-muted hover:text-ink hover:bg-paper-2"
              }`}
            >
              <span>Legal Packet</span>
              <span className="ct-measure text-muted-2">
                {legalPacket ? legalPacket.citations.length : 0}
              </span>
            </button>
          </div>

          {/* Active Artifact Body */}
          {artifactTab === "sql" ? (
            <div
              role="tabpanel"
              id="ct-commit-panel-sql"
              aria-labelledby="ct-commit-tab-sql"
            >
              <SqlDiffView
                key={`${idempotencyKey}:${diffSha256 ?? "none"}`}
                parsedDiff={parsedDiff}
                rawSqlDiff={dryRunDiff?.sql_diff ?? ""}
                infeasible={infeasible}
                mutationCount={mutationCount}
              />
            </div>
          ) : (
            <div
              role="tabpanel"
              id="ct-commit-panel-legal"
              aria-labelledby="ct-commit-tab-legal"
            >
              <LegalPacketView
                packet={legalPacket}
                onInspectCitation={onInspectCitation}
              />
            </div>
          )}
        </div>
      </CtStateFrame>
    </div>
  );
}
