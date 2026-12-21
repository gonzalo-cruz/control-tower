"use client";

import { useMemo, useState } from "react";
import type {
  DataRegionState,
  DeltaTableStateApi,
  LakehouseDeltaDiffResponse,
  TableDiffSummaryApi,
} from "@/types/control-tower";
import { CtStateFrame } from "@/components/ui/Primitives";
import { formatInt, formatJsonPretty } from "@/components/workbench/format";

export interface DeltaTimeTravelInspectorProps {
  data: LakehouseDeltaDiffResponse | null;
  state: DataRegionState;
  errorMessage: string | null;
  onRetry: () => void;
}

export function DeltaTimeTravelInspector({
  data,
  state,
  errorMessage,
  onRetry,
}: DeltaTimeTravelInspectorProps) {
  const [selectedTransitionKey, setSelectedTransitionKey] = useState<string | null>(
    null,
  );
  const [changedOnly, setChangedOnly] = useState(true);
  const [selectedTableName, setSelectedTableName] = useState<string | null>(null);

  const transitions = useMemo(() => data?.transitions ?? [], [data]);
  const activeTransition = useMemo(() => {
    if (transitions.length === 0) return null;
    const matched = transitions.find(
      (tr) => `${tr.from_version}->${tr.to_version}` === selectedTransitionKey,
    );
    return matched ?? transitions[transitions.length - 1] ?? null;
  }, [transitions, selectedTransitionKey]);

  const tableStateByName = useMemo(() => {
    const map = new Map<string, DeltaTableStateApi>();
    for (const table of data?.tables ?? []) {
      map.set(table.table_name, table);
    }
    return map;
  }, [data]);

  const visibleRows = useMemo(() => {
    if (!activeTransition) return [];
    const list = changedOnly
      ? activeTransition.tables.filter(
          (row) =>
            row.added_rows > 0 ||
            row.removed_rows > 0 ||
            row.changed_keys.length > 0,
        )
      : activeTransition.tables;
    return list;
  }, [activeTransition, changedOnly]);

  const activeTableDiff: TableDiffSummaryApi | null = useMemo(() => {
    if (!activeTransition) return null;
    const explicit = activeTransition.tables.find(
      (row) => row.table_name === selectedTableName,
    );
    if (explicit) return explicit;
    return visibleRows[0] ?? activeTransition.tables[0] ?? null;
  }, [activeTransition, selectedTableName, visibleRows]);

  const activeTableMeta = activeTableDiff
    ? tableStateByName.get(activeTableDiff.table_name) ?? null
    : null;

  return (
    <section
      id="wb-delta"
      aria-label="Delta Lake _delta_log Time-Travel inspector"
      className="scroll-mt-[144px] border-b border-rule bg-paper"
    >
      <div className="flex flex-wrap items-center justify-between gap-sm px-md py-sm border-b border-rule bg-paper-2">
        <div className="flex flex-wrap items-baseline gap-sm">
          <h2 className="text-sm font-medium text-ink">
            Delta _delta_log Time-Travel diff
          </h2>
          <span className="ct-measure text-xs text-muted">
            GET /lakehouse/delta-diff
          </span>
        </div>

        <div className="flex flex-wrap items-center gap-xs">
          {transitions.map((tr) => {
            const key = `${tr.from_version}->${tr.to_version}`;
            const isActive =
              activeTransition !== null &&
              activeTransition.from_version === tr.from_version &&
              activeTransition.to_version === tr.to_version;
            return (
              <button
                key={key}
                type="button"
                aria-pressed={isActive}
                onClick={() => setSelectedTransitionKey(key)}
                className={`px-sm py-2xs border text-xs ct-measure cursor-pointer transition-colors duration-micro ease-ct-out ${
                  isActive
                    ? "border-accent bg-accent text-accent-ink font-medium"
                    : "border-rule-2 bg-paper text-ink-2 hover:text-ink hover:bg-paper-3"
                }`}
              >
                v{tr.from_version} -&gt; v{tr.to_version}
              </button>
            );
          })}

          <button
            type="button"
            aria-pressed={changedOnly}
            onClick={() => setChangedOnly((prev) => !prev)}
            className={`px-sm py-2xs border text-xs ct-measure cursor-pointer transition-colors duration-micro ease-ct-out ${
              changedOnly
                ? "border-accent-2 bg-accent-2-soft text-accent-2"
                : "border-rule-2 bg-paper text-muted hover:text-ink"
            }`}
          >
            {changedOnly ? "Changed only" : "All tables"}
          </button>
        </div>
      </div>

      <CtStateFrame
        state={state}
        emptyTitle="No Delta _delta_log commits found"
        emptyDescription="Run make pipeline to generate Bronze Delta versions and inspect row-level VERSION AS OF transitions."
        errorMessage={errorMessage}
        onRetry={onRetry}
        loadingRows={4}
      >
        {data && activeTransition ? (
          <div className="flex flex-col">
            {/* Summary strip */}
            <div className="grid grid-cols-2 lg:grid-cols-4 divide-y lg:divide-y-0 lg:divide-x divide-rule border-b border-rule bg-paper-3">
              <div className="p-sm flex flex-col gap-3xs">
                <span className="text-xs text-muted">Versions present</span>
                <span className="ct-measure text-md font-medium text-ink">
                  {data.versions.map((v) => `v${v}`).join(" / ")}
                </span>
              </div>
              <div className="p-sm flex flex-col gap-3xs">
                <span className="text-xs text-muted">Changed tables</span>
                <span className="ct-measure text-md font-medium text-accent-2">
                  {activeTransition.changed_tables.length} /{" "}
                  {activeTransition.tables.length}
                </span>
              </div>
              <div className="p-sm flex flex-col gap-3xs">
                <span className="text-xs text-muted">Rows added</span>
                <span className="ct-measure text-md font-medium text-success">
                  +{formatInt(activeTransition.added_rows_total)}
                </span>
              </div>
              <div className="p-sm flex flex-col gap-3xs">
                <span className="text-xs text-muted">Rows removed</span>
                <span className="ct-measure text-md font-medium text-error">
                  -{formatInt(activeTransition.removed_rows_total)}
                </span>
              </div>
            </div>

            {/* Split table matrix + row sample diff */}
            <div className="grid grid-cols-1 xl:grid-cols-[1.25fr_1fr] divide-y xl:divide-y-0 xl:divide-x divide-rule">
              <div className="overflow-x-auto">
                <table className="w-full border-collapse text-left">
                  <thead>
                    <tr className="border-b border-rule text-xs text-muted bg-paper-2">
                      <th className="py-xs px-md font-medium">Bronze table</th>
                      {data.versions.map((ver) => (
                        <th
                          key={ver}
                          className="py-xs px-xs font-medium text-right ct-measure"
                        >
                          v{ver}
                        </th>
                      ))}
                      <th className="py-xs px-xs font-medium text-right">
                        Delta
                      </th>
                      <th className="py-xs px-md font-medium text-right">
                        Keys
                      </th>
                    </tr>
                  </thead>
                  <tbody>
                    {visibleRows.length === 0 ? (
                      <tr>
                        <td
                          colSpan={data.versions.length + 3}
                          className="p-md text-xs text-muted"
                        >
                          No tables changed in transition v
                          {activeTransition.from_version} -&gt; v
                          {activeTransition.to_version}.
                        </td>
                      </tr>
                    ) : (
                      visibleRows.map((row) => {
                        const meta = tableStateByName.get(row.table_name);
                        const isSelected =
                          activeTableDiff?.table_name === row.table_name;
                        const netDelta = row.rows_after - row.rows_before;
                        return (
                          <tr
                            key={row.table_name}
                            onClick={() => setSelectedTableName(row.table_name)}
                            className={`border-b border-rule-2 last:border-b-0 cursor-pointer transition-colors duration-micro ease-ct-out ${
                              isSelected
                                ? "bg-paper-2"
                                : "hover:bg-paper-2/60"
                            }`}
                          >
                            <td className="py-xs px-md ct-measure text-xs text-ink">
                              <span className="inline-flex items-center gap-xs">
                                <span
                                  aria-hidden="true"
                                  className={`w-1.5 h-1.5 inline-block ${
                                    isSelected ? "bg-accent" : "bg-transparent"
                                  }`}
                                />
                                {row.table_name}
                              </span>
                            </td>
                            {data.versions.map((ver) => {
                              const count = meta?.row_counts[String(ver)];
                              const isFrom = ver === activeTransition.from_version;
                              const isTo = ver === activeTransition.to_version;
                              return (
                                <td
                                  key={ver}
                                  className={`py-xs px-xs ct-measure text-xs text-right ${
                                    isTo
                                      ? "text-ink font-medium"
                                      : isFrom
                                        ? "text-ink-2"
                                        : "text-muted-2"
                                  }`}
                                >
                                  {count !== undefined ? formatInt(count) : "—"}
                                </td>
                              );
                            })}
                            <td
                              className={`py-xs px-xs ct-measure text-xs text-right ${
                                netDelta > 0
                                  ? "text-success"
                                  : netDelta < 0
                                    ? "text-error"
                                    : "text-muted"
                              }`}
                            >
                              {netDelta > 0
                                ? `+${formatInt(netDelta)}`
                                : formatInt(netDelta)}
                            </td>
                            <td
                              className={`py-xs px-md ct-measure text-xs text-right ${
                                row.changed_keys.length > 0
                                  ? "text-warn"
                                  : "text-muted-2"
                              }`}
                            >
                              {row.changed_keys.length}
                            </td>
                          </tr>
                        );
                      })
                    )}
                  </tbody>
                </table>
              </div>

              {/* Right diff detail inspector */}
              <div className="p-md flex flex-col gap-sm bg-paper-3">
                {activeTableDiff ? (
                  <>
                    <div className="flex flex-wrap items-start justify-between gap-xs border-b border-rule pb-xs">
                      <div className="flex flex-col gap-3xs">
                        <span className="ct-measure text-sm font-medium text-ink">
                          {activeTableDiff.table_name}
                        </span>
                        <span className="ct-measure text-xs text-muted">
                          v{activeTransition.from_version} ({formatInt(activeTableDiff.rows_before)}) -&gt; v
                          {activeTransition.to_version} ({formatInt(activeTableDiff.rows_after)}) · +
                          {formatInt(activeTableDiff.added_rows)} / -
                          {formatInt(activeTableDiff.removed_rows)}
                        </span>
                      </div>
                      {activeTableMeta?.log_files.length ? (
                        <span className="ct-measure text-xs text-accent-2">
                          {(() => {
                            const verIdx = activeTableMeta.versions.indexOf(
                              activeTransition.to_version,
                            );
                            return verIdx >= 0
                              ? activeTableMeta.log_files[verIdx]
                              : activeTableMeta.log_files[
                                  activeTableMeta.log_files.length - 1
                                ];
                          })()}
                        </span>
                      ) : null}
                    </div>

                    {activeTableDiff.changed_keys.length > 0 ? (
                      <div className="flex flex-col gap-2xs">
                        <span className="text-xs text-muted">
                          Modified keys ({activeTableDiff.changed_keys.length})
                        </span>
                        <div className="flex flex-wrap gap-2xs">
                          {activeTableDiff.changed_keys.map((key) => (
                            <span
                              key={key}
                              className="px-xs py-3xs border border-warn bg-warn-soft text-warn ct-measure text-xs"
                            >
                              {key}
                            </span>
                          ))}
                        </div>
                      </div>
                    ) : null}

                    {activeTableDiff.added_samples &&
                    activeTableDiff.added_samples.length > 0 ? (
                      <div className="flex flex-col gap-2xs">
                        <span className="text-xs text-success">
                          Added row samples (showing{" "}
                          {activeTableDiff.added_samples.length} of{" "}
                          {formatInt(activeTableDiff.added_rows)})
                        </span>
                        <pre className="p-xs border-l-2 border-success bg-paper overflow-x-auto ct-measure text-xs text-ink-2 leading-relaxed">
                          {formatJsonPretty(activeTableDiff.added_samples)}
                        </pre>
                      </div>
                    ) : null}

                    {activeTableDiff.removed_samples &&
                    activeTableDiff.removed_samples.length > 0 ? (
                      <div className="flex flex-col gap-2xs">
                        <span className="text-xs text-error">
                          Removed / superseded samples (showing{" "}
                          {activeTableDiff.removed_samples.length} of{" "}
                          {formatInt(activeTableDiff.removed_rows)})
                        </span>
                        <pre className="p-xs border-l-2 border-error bg-paper overflow-x-auto ct-measure text-xs text-ink-2 leading-relaxed">
                          {formatJsonPretty(activeTableDiff.removed_samples)}
                        </pre>
                      </div>
                    ) : null}

                    {activeTableDiff.changed_keys.length === 0 &&
                    (!activeTableDiff.added_samples ||
                      activeTableDiff.added_samples.length === 0) &&
                    (!activeTableDiff.removed_samples ||
                      activeTableDiff.removed_samples.length === 0) ? (
                      <p className="text-xs text-muted">
                        No row-level additions, removals, or key modifications in
                        this version transition.
                      </p>
                    ) : null}
                  </>
                ) : (
                  <p className="text-xs text-muted">
                    Select a Bronze table to inspect its _delta_log row diff.
                  </p>
                )}
              </div>
            </div>
          </div>
        ) : null}
      </CtStateFrame>
    </section>
  );
}
