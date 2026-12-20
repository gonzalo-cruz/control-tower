import type {
  FeedFreshnessApi,
  FeedId,
  FeedTickerItem,
  LakehouseHealthResponse,
} from "@/types/control-tower";

interface FeedSpec {
  id: FeedId;
  shortName: string;
  sourceLabel: string;
  defaultUnit: string;
}

export const IBERIAN_FEED_SPECS: readonly FeedSpec[] = [
  {
    id: "miteco_fuel_prices",
    shortName: "MITECO",
    sourceLabel: "Provincial Gasoleo A",
    defaultUnit: "€/L",
  },
  {
    id: "open_meteo_weather",
    shortName: "Meteo",
    sourceLabel: "Open-Meteo Marine & Wind",
    defaultUnit: "m",
  },
  {
    id: "osrm_routes",
    shortName: "OSRM",
    sourceLabel: "Highway Graph Geometry",
    defaultUnit: "lanes",
  },
  {
    id: "dgt_datex2",
    shortName: "DGT",
    sourceLabel: "DATEX II Traffic XML",
    defaultUnit: "alerts",
  },
  {
    id: "ree_redata_grid",
    shortName: "REData",
    sourceLabel: "Iberian Grid Carbon",
    defaultUnit: "g/kWh",
  },
] as const;

function formatFeedValue(
  spec: FeedSpec,
  apiRow: FeedFreshnessApi | undefined,
): { valueDisplay: string; unitDisplay: string } {
  if (!apiRow) {
    return { valueDisplay: "—", unitDisplay: spec.defaultUnit };
  }

  if (apiRow.headline_value !== undefined && apiRow.headline_value !== null) {
    return {
      valueDisplay: String(apiRow.headline_value),
      unitDisplay: apiRow.headline_unit ?? spec.defaultUnit,
    };
  }

  if (apiRow.row_count > 0) {
    return {
      valueDisplay: String(apiRow.row_count),
      unitDisplay: "rows",
    };
  }

  return { valueDisplay: "0", unitDisplay: "rows" };
}

/**
 * Normalize backend `/lakehouse/health` into the 5 Command Rail instrument tickers.
 * When the API is unreachable, returns explicit offline/unmeasured entries (`—`)
 * rather than fabricating telemetry values (Hallmark gate 46a).
 */
export function buildFeedTickers(
  health: LakehouseHealthResponse | null,
): FeedTickerItem[] {
  const byId = new Map<FeedId, FeedFreshnessApi>();
  if (health) {
    for (const row of health.feeds.feeds) {
      byId.set(row.feed, row);
    }
  }

  return IBERIAN_FEED_SPECS.map((spec) => {
    const apiRow = byId.get(spec.id);
    if (!apiRow) {
      return {
        id: spec.id,
        shortName: spec.shortName,
        sourceLabel: spec.sourceLabel,
        valueDisplay: "—",
        unitDisplay: spec.defaultUnit,
        status: "offline",
        provenanceMode: "offline",
        thresholdBreached: false,
        thresholdDetail: "Awaiting /lakehouse/health endpoint",
        sha256Short: null,
        sha256Verified: false,
        fetchedAtUtc: null,
        rowCount: null,
        sourceUrl: null,
      };
    }

    const { valueDisplay, unitDisplay } = formatFeedValue(spec, apiRow);
    const shaFull = apiRow.expected_snapshot_sha256 ?? apiRow.snapshot_sha256[0] ?? null;
    const provenanceMode =
      apiRow.mode === "live" ? "live" : "snapshot";

    return {
      id: spec.id,
      shortName: spec.shortName,
      sourceLabel: spec.sourceLabel,
      valueDisplay,
      unitDisplay,
      status: apiRow.status,
      provenanceMode,
      thresholdBreached: Boolean(apiRow.threshold_breached || apiRow.degraded),
      thresholdDetail:
        apiRow.threshold_note ??
        (apiRow.degraded
          ? `${apiRow.degraded_row_count} degraded rows routed to fallback`
          : null),
      sha256Short: shaFull ? shaFull.slice(0, 12) : null,
      sha256Verified: apiRow.snapshot_sha256_verified,
      fetchedAtUtc: apiRow.latest_fetched_at,
      rowCount: apiRow.row_count,
      sourceUrl: apiRow.source_url,
    };
  });
}

export function formatUtcClock(date: Date): string {
  const hh = String(date.getUTCHours()).padStart(2, "0");
  const mm = String(date.getUTCMinutes()).padStart(2, "0");
  const ss = String(date.getUTCSeconds()).padStart(2, "0");
  return `${hh}:${mm}:${ss} UTC`;
}
