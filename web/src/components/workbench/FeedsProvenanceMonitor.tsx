"use client";

import type {
  DataRegionState,
  FeedFreshnessReportResponse,
} from "@/types/control-tower";
import { CtStateFrame } from "@/components/ui/Primitives";
import {
  formatInt,
  formatShortSha,
  formatUtcTimestamp,
  humanizeIdentifier,
} from "@/components/workbench/format";

export interface FeedsProvenanceMonitorProps {
  data: FeedFreshnessReportResponse | null;
  state: DataRegionState;
  errorMessage: string | null;
  onRetry: () => void;
}

export function FeedsProvenanceMonitor({
  data,
  state,
  errorMessage,
  onRetry,
}: FeedsProvenanceMonitorProps) {
  return (
    <section
      id="wb-feeds"
      aria-label="Iberian public telemetry feeds monitor"
      className="scroll-mt-[144px] border-b border-rule bg-paper"
    >
      <div className="flex flex-wrap items-center justify-between gap-sm px-md py-sm border-b border-rule bg-paper-2">
        <div className="flex flex-wrap items-baseline gap-sm">
          <h2 className="text-sm font-medium text-ink">
            Iberian public telemetry monitor
          </h2>
          <span className="ct-measure text-xs text-muted">
            GET /lakehouse/feeds
          </span>
        </div>
        {data ? (
          <div className="flex items-center gap-md text-xs ct-measure">
            <span className="text-muted">
              Max age {data.max_age_hours.toFixed(0)}h
            </span>
            <span className={data.healthy ? "text-success" : "text-warn"}>
              {data.feeds.filter((f) => f.healthy).length} / {data.feeds.length}{" "}
              HEALTHY
            </span>
          </div>
        ) : null}
      </div>

      <CtStateFrame
        state={state}
        emptyTitle="No feed provenance records available"
        emptyDescription="Start FastAPI and run make pipeline to populate MITECO, Open-Meteo, OSRM, DGT DATEX II, and REData monitors."
        errorMessage={errorMessage}
        onRetry={onRetry}
        loadingRows={5}
      >
        {data ? (
          <div className="overflow-x-auto">
            <table className="w-full border-collapse text-left">
              <thead>
                <tr className="border-b border-rule text-xs text-muted bg-paper-3">
                  <th className="py-xs px-md font-medium">Feed</th>
                  <th className="py-xs px-xs font-medium">Bronze table</th>
                  <th className="py-xs px-xs font-medium text-right">Rows</th>
                  <th className="py-xs px-xs font-medium">Mode</th>
                  <th className="py-xs px-xs font-medium">Status</th>
                  <th className="py-xs px-xs font-medium">Freshness</th>
                  <th className="py-xs px-xs font-medium">SHA-256 integrity</th>
                  <th className="py-xs px-md font-medium text-right">
                    Fetched (UTC)
                  </th>
                </tr>
              </thead>
              <tbody>
                {data.feeds.map((feed) => {
                  const observedSha =
                    feed.expected_snapshot_sha256 ?? feed.snapshot_sha256[0] ?? null;
                  const freshnessPct =
                    feed.age_hours !== null && feed.max_age_hours > 0
                      ? Math.min(100, (feed.age_hours / feed.max_age_hours) * 100)
                      : 0;
                  const statusClass =
                    feed.status === "ok"
                      ? "text-success"
                      : feed.status === "degraded" || feed.status === "stale"
                        ? "text-warn"
                        : "text-error";

                  return (
                    <tr
                      key={feed.feed}
                      className="border-b border-rule-2 last:border-b-0 hover:bg-paper-2/60"
                    >
                      <td className="py-sm px-md">
                        <div className="flex flex-col gap-3xs">
                          <span className="text-sm font-medium text-ink">
                            {humanizeIdentifier(feed.feed)}
                          </span>
                          {feed.source_url ? (
                            <a
                              href={feed.source_url}
                              target="_blank"
                              rel="noreferrer"
                              className="ct-measure text-xs text-muted hover:text-accent-2 truncate max-w-[28ch]"
                            >
                              {feed.source_url}
                            </a>
                          ) : null}
                        </div>
                      </td>
                      <td className="py-sm px-xs ct-measure text-xs text-ink-2">
                        {feed.table}
                      </td>
                      <td className="py-sm px-xs ct-measure text-xs text-ink text-right">
                        {formatInt(feed.row_count)}
                        {feed.degraded_row_count > 0 ? (
                          <span className="block text-warn">
                            {formatInt(feed.degraded_row_count)} degraded
                          </span>
                        ) : null}
                      </td>
                      <td className="py-sm px-xs ct-measure text-xs">
                        <span className="text-accent-2">
                          {feed.mode ?? "—"}
                        </span>
                        {feed.requested_mode &&
                        feed.requested_mode !== feed.mode ? (
                          <span className="block text-muted-2">
                            req {feed.requested_mode}
                          </span>
                        ) : null}
                      </td>
                      <td className={`py-sm px-xs ct-measure text-xs ${statusClass}`}>
                        {feed.status.toUpperCase()}
                      </td>
                      <td className="py-sm px-xs min-w-[130px]">
                        {feed.age_hours !== null ? (
                          <div className="flex flex-col gap-3xs">
                            <span className="ct-measure text-xs text-ink-2">
                              {feed.age_hours.toFixed(1)}h /{" "}
                              {feed.max_age_hours.toFixed(0)}h
                            </span>
                            <div className="h-1.5 bg-paper-2 border border-rule">
                              <div
                                className={`h-full ${
                                  feed.age_hours > feed.max_age_hours
                                    ? "bg-warn"
                                    : "bg-accent-2"
                                }`}
                                style={{ width: `${freshnessPct}%` }}
                              />
                            </div>
                          </div>
                        ) : (
                          <span className="ct-measure text-xs text-muted">—</span>
                        )}
                      </td>
                      <td className="py-sm px-xs">
                        <div className="flex flex-col gap-3xs">
                          <span
                            className="ct-measure text-xs text-ink-2"
                            title={observedSha ?? undefined}
                          >
                            {formatShortSha(observedSha, 16)}
                          </span>
                          <span
                            className={`ct-measure text-xs ${
                              feed.snapshot_sha256_verified
                                ? "text-success"
                                : "text-error"
                            }`}
                          >
                            {feed.snapshot_sha256_verified
                              ? "SHA MATCH"
                              : "UNVERIFIED"}
                          </span>
                        </div>
                      </td>
                      <td className="py-sm px-md ct-measure text-xs text-muted text-right">
                        {formatUtcTimestamp(feed.latest_fetched_at)}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        ) : null}
      </CtStateFrame>
    </section>
  );
}
