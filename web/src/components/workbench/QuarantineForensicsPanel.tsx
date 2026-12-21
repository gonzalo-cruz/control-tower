"use client";

import { Fragment, useMemo, useState } from "react";
import type {
  DataRegionState,
  QuarantineImpactReportApi,
  QuarantineRecordsResponse,
} from "@/types/control-tower";
import { CtStateFrame } from "@/components/ui/Primitives";
import {
  formatEurInt,
  formatInt,
  formatJsonPretty,
  formatUtcTimestamp,
  humanizeIdentifier,
} from "@/components/workbench/format";

export interface QuarantineForensicsPanelProps {
  impact: QuarantineImpactReportApi | null;
  impactState: DataRegionState;
  impactError: string | null;
  onRetryImpact: () => void;
  records: QuarantineRecordsResponse | null;
  recordsState: DataRegionState;
  recordsError: string | null;
  sourceFilter: string;
  ruleFilter: string;
  onSourceFilterChange: (next: string) => void;
  onRuleFilterChange: (next: string) => void;
  onRetryRecords: () => void;
}

export function QuarantineForensicsPanel({
  impact,
  impactState,
  impactError,
  onRetryImpact,
  records,
  recordsState,
  recordsError,
  sourceFilter,
  ruleFilter,
  onSourceFilterChange,
  onRuleFilterChange,
  onRetryRecords,
}: QuarantineForensicsPanelProps) {
  const [expandedId, setExpandedId] = useState<string | null>(null);

  const ruleEntries = useMemo(
    () =>
      Object.entries(impact?.rejection_rule_counts ?? {}).sort(
        (a, b) => b[1] - a[1],
      ),
    [impact],
  );
  const maxRuleCount = useMemo(
    () => Math.max(1, ...ruleEntries.map(([, count]) => count)),
    [ruleEntries],
  );

  const sourceOptions = useMemo(
    () => Object.keys(records?.source_table_counts ?? {}),
    [records],
  );
  const ruleOptions = useMemo(
    () => Object.keys(records?.rejection_rule_counts ?? {}),
    [records],
  );

  const cleanQty = impact?.clean_inventory_quantity_t ?? null;
  const corruptQty = impact?.corrupt_negative_stock_value_t ?? null;
  const maxQtyMag = Math.max(
    1,
    Math.abs(cleanQty ?? 0),
    Math.abs(corruptQty ?? 0),
  );

  return (
    <section
      id="wb-quarantine"
      aria-label="Silver quarantine records and counterfactual impact"
      className="scroll-mt-[144px] border-b border-rule bg-paper"
    >
      <div className="flex flex-wrap items-center justify-between gap-sm px-md py-sm border-b border-rule bg-paper-2">
        <div className="flex flex-wrap items-baseline gap-sm">
          <h2 className="text-sm font-medium text-ink">
            Silver quarantine &amp; counterfactual impact
          </h2>
          <span className="ct-measure text-xs text-muted">
            silver.quarantine_records · GET /lakehouse/quarantine
          </span>
        </div>
        {impact ? (
          <span
            className={`ct-measure text-xs px-xs py-3xs border ${
              impact.healthy
                ? "border-success bg-success-soft text-success"
                : "border-error bg-error-soft text-error"
            }`}
          >
            {impact.healthy ? "GUARD VERIFIED" : "ACTION REQUIRED"}
          </span>
        ) : null}
      </div>

      <div className="grid grid-cols-1 xl:grid-cols-[0.95fr_1.35fr] divide-y xl:divide-y-0 xl:divide-x divide-rule">
        {/* Counterfactual Quarantine Impact Card */}
        <div className="p-md bg-paper-3">
          <CtStateFrame
            state={impactState}
            emptyTitle="Quarantine impact unavailable"
            emptyDescription="Build the Silver dbt models to compute phantom shortfall prevention and misallocation risk."
            errorMessage={impactError}
            onRetry={onRetryImpact}
            loadingRows={4}
          >
            {impact ? (
              <div className="ct-ticks border border-rule bg-paper p-md flex flex-col gap-md">
                <div className="flex items-start justify-between gap-sm border-b border-rule pb-sm">
                  <div className="flex flex-col gap-2xs">
                    <span className="text-xs text-muted">
                      Prevented misallocation exposure
                    </span>
                    <span className="ct-measure text-hud-hero font-medium text-ink">
                      {formatEurInt(impact.prevented_misallocation_eur)}
                    </span>
                  </div>
                  <span
                    className={`ct-measure text-xs px-xs py-3xs border shrink-0 ${
                      impact.would_trigger_phantom_infeasible
                        ? "border-error bg-error-soft text-error"
                        : "border-rule-2 bg-paper-2 text-muted"
                    }`}
                  >
                    {impact.would_trigger_phantom_infeasible
                      ? "PHANTOM INFEASIBLE BLOCKED"
                      : "NOMINAL"}
                  </span>
                </div>

                {/* Key numeric telemetry */}
                <div className="grid grid-cols-2 sm:grid-cols-3 gap-sm border-b border-rule pb-sm">
                  <div className="flex flex-col gap-3xs">
                    <span className="text-xs text-muted">Coverage</span>
                    <span className="ct-measure text-hud-sub font-medium text-success">
                      {impact.coverage_pct.toFixed(1)}%
                    </span>
                    <span className="ct-measure text-xs text-muted-2">
                      {impact.injected_quarantined_records} /{" "}
                      {impact.injected_expected_records} injected
                    </span>
                  </div>
                  <div className="flex flex-col gap-3xs">
                    <span className="text-xs text-muted">
                      Phantom shortfall
                    </span>
                    <span className="ct-measure text-hud-sub font-medium text-error">
                      {formatInt(impact.phantom_shortfall_tonnes)} t
                    </span>
                    <span className="ct-measure text-xs text-muted-2">
                      blocked before MILP
                    </span>
                  </div>
                  <div className="flex flex-col gap-3xs">
                    <span className="text-xs text-muted">Total quarantined</span>
                    <span className="ct-measure text-hud-sub font-medium text-ink">
                      {formatInt(impact.total_quarantine_records)}
                    </span>
                    <span className="ct-measure text-xs text-muted-2">
                      {impact.extra_quarantine_records ?? 0} organic
                    </span>
                  </div>
                </div>

                {/* Corrupt vs clean v1 comparison */}
                {corruptQty !== null || cleanQty !== null ? (
                  <div className="flex flex-col gap-xs border-b border-rule pb-sm">
                    <span className="text-xs text-muted">
                      Negative stock fault vs clean Delta v1
                    </span>
                    <div className="flex flex-col gap-2xs">
                      <div className="grid grid-cols-[120px_1fr_72px] items-center gap-xs">
                        <span className="ct-measure text-xs text-error">
                          Quarantined
                        </span>
                        <div className="h-3 bg-paper-2 border border-rule relative">
                          <div
                            className="h-full bg-error"
                            style={{
                              width: `${Math.min(100, (Math.abs(corruptQty ?? 0) / maxQtyMag) * 100)}%`,
                            }}
                          />
                        </div>
                        <span className="ct-measure text-xs text-error text-right">
                          {corruptQty !== null ? `${formatInt(corruptQty)} t` : "—"}
                        </span>
                      </div>
                      <div className="grid grid-cols-[120px_1fr_72px] items-center gap-xs">
                        <span className="ct-measure text-xs text-success">
                          Clean v1
                        </span>
                        <div className="h-3 bg-paper-2 border border-rule relative">
                          <div
                            className="h-full bg-success"
                            style={{
                              width: `${Math.min(100, (Math.abs(cleanQty ?? 0) / maxQtyMag) * 100)}%`,
                            }}
                          />
                        </div>
                        <span className="ct-measure text-xs text-success text-right">
                          {cleanQty !== null ? `${formatInt(cleanQty)} t` : "—"}
                        </span>
                      </div>
                    </div>
                  </div>
                ) : null}

                {/* Rejection rule distribution */}
                {ruleEntries.length > 0 ? (
                  <div className="flex flex-col gap-2xs">
                    <div className="flex items-center justify-between text-xs text-muted">
                      <span>Rejection rule distribution</span>
                      {impact.malformed_xml_expected !== undefined ? (
                        <span className="ct-measure text-muted-2">
                          XML {impact.malformed_xml_quarantined ?? 0}/
                          {impact.malformed_xml_expected} · ERP{" "}
                          {impact.injected_corrupt_quarantined ?? 0}/
                          {impact.injected_corrupt_expected ?? 0}
                        </span>
                      ) : null}
                    </div>
                    <div className="flex flex-col gap-2xs">
                      {ruleEntries.map(([rule, count]) => (
                        <div
                          key={rule}
                          className="grid grid-cols-[minmax(120px,1.2fr)_1fr_44px] items-center gap-xs"
                        >
                          <span className="ct-measure text-xs text-ink-2 truncate">
                            {rule}
                          </span>
                          <div className="h-2.5 bg-paper-2 border border-rule">
                            <div
                              className="h-full bg-warn"
                              style={{
                                width: `${(count / maxRuleCount) * 100}%`,
                              }}
                            />
                          </div>
                          <span className="ct-measure text-xs text-ink text-right">
                            {formatInt(count)}
                          </span>
                        </div>
                      ))}
                    </div>
                  </div>
                ) : null}
              </div>
            ) : null}
          </CtStateFrame>
        </div>

        {/* silver.quarantine_records interactive table */}
        <div className="flex flex-col min-w-0">
          <div className="flex flex-wrap items-center justify-between gap-sm px-md py-xs border-b border-rule bg-paper-2">
            <div className="flex items-center gap-xs text-xs text-muted">
              <span>Records</span>
              {records ? (
                <span className="ct-measure text-ink-2">
                  {formatInt(records.returned_count)} /{" "}
                  {formatInt(records.filtered_count)} matched (
                  {formatInt(records.total_count)} total)
                </span>
              ) : null}
            </div>

            <div className="flex flex-wrap items-center gap-xs">
              <label className="sr-only" htmlFor="wb-quar-source">
                Filter by source table
              </label>
              <select
                id="wb-quar-source"
                value={sourceFilter}
                onChange={(e) => onSourceFilterChange(e.target.value)}
                className="ct-input h-[30px] text-xs ct-measure w-auto pr-lg"
              >
                <option value="">All tables</option>
                {sourceOptions.map((tbl) => (
                  <option key={tbl} value={tbl}>
                    {tbl} ({records?.source_table_counts[tbl] ?? 0})
                  </option>
                ))}
              </select>

              <label className="sr-only" htmlFor="wb-quar-rule">
                Filter by rejection rule
              </label>
              <select
                id="wb-quar-rule"
                value={ruleFilter}
                onChange={(e) => onRuleFilterChange(e.target.value)}
                className="ct-input h-[30px] text-xs ct-measure w-auto pr-lg"
              >
                <option value="">All rules</option>
                {ruleOptions.map((rule) => (
                  <option key={rule} value={rule}>
                    {humanizeIdentifier(rule)} (
                    {records?.rejection_rule_counts[rule] ?? 0})
                  </option>
                ))}
              </select>
            </div>
          </div>

          <CtStateFrame
            state={recordsState}
            emptyTitle="No quarantine records matched"
            emptyDescription="Adjust the table or rejection-rule filter, or verify silver.quarantine_records is materialized in DuckDB."
            errorMessage={recordsError}
            onRetry={onRetryRecords}
            loadingRows={5}
          >
            <div className="overflow-x-auto max-h-[460px] overflow-y-auto">
              <table className="w-full border-collapse text-left">
                <thead className="sticky top-0 bg-paper-2 border-b border-rule z-raised">
                  <tr className="text-xs text-muted">
                    <th className="py-xs px-sm font-medium">Table</th>
                    <th className="py-xs px-sm font-medium">Record PK</th>
                    <th className="py-xs px-sm font-medium">Rejection rule</th>
                    <th className="py-xs px-sm font-medium text-right">
                      Detected (UTC)
                    </th>
                    <th className="py-xs px-sm font-medium text-right">
                      Payload
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {(records?.records ?? []).map((row) => {
                    const isExpanded = expandedId === row.quarantine_id;
                    return (
                      <Fragment key={row.quarantine_id}>
                        <tr className="border-b border-rule-2 hover:bg-paper-2/60">
                          <td className="py-xs px-sm ct-measure text-xs text-accent-2 whitespace-nowrap">
                            {row.source_table}
                          </td>
                          <td
                            className="py-xs px-sm ct-measure text-xs text-ink max-w-[240px] truncate"
                            title={row.record_pk}
                          >
                            {row.record_pk}
                          </td>
                          <td className="py-xs px-sm ct-measure text-xs text-warn whitespace-nowrap">
                            {row.rejection_rule}
                          </td>
                          <td className="py-xs px-sm ct-measure text-xs text-muted text-right whitespace-nowrap">
                            {formatUtcTimestamp(row.detected_at)}
                          </td>
                          <td className="py-xs px-sm text-right whitespace-nowrap">
                            <button
                              type="button"
                              aria-expanded={isExpanded}
                              onClick={() =>
                                setExpandedId((prev) =>
                                  prev === row.quarantine_id
                                    ? null
                                    : row.quarantine_id,
                                )
                              }
                              className="ct-measure text-xs text-ink-2 underline underline-offset-2 cursor-pointer"
                            >
                              {isExpanded ? "Hide" : "JSON"}
                            </button>
                          </td>
                        </tr>
                        {isExpanded ? (
                          <tr className="border-b border-rule-2 bg-paper-3">
                            <td colSpan={5} className="px-sm pb-sm pt-xs">
                              <div className="flex items-center justify-between text-xs text-muted mb-2xs">
                                <span className="ct-measure">
                                  {row.quarantine_id}
                                </span>
                                <span>raw_payload_json</span>
                              </div>
                              <pre className="p-xs border-l-2 border-warn bg-paper overflow-x-auto ct-measure text-xs text-ink-2 leading-relaxed">
                                {formatJsonPretty(row.raw_payload_json)}
                              </pre>
                            </td>
                          </tr>
                        ) : null}
                      </Fragment>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </CtStateFrame>
        </div>
      </div>
    </section>
  );
}
