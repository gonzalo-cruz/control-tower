const EUR_INT = new Intl.NumberFormat("en-IE", {
  style: "currency",
  currency: "EUR",
  maximumFractionDigits: 0,
});

const EUR_PRECISE = new Intl.NumberFormat("en-IE", {
  style: "currency",
  currency: "EUR",
  minimumFractionDigits: 2,
  maximumFractionDigits: 4,
});

const INT_FMT = new Intl.NumberFormat("en-IE", {
  maximumFractionDigits: 0,
});

export function formatEurInt(value: number): string {
  return EUR_INT.format(value);
}

export function formatEurPrecise(value: number): string {
  return EUR_PRECISE.format(value);
}

export function formatInt(value: number): string {
  return INT_FMT.format(value);
}

export function formatMs(value: number): string {
  if (!Number.isFinite(value)) return "—";
  if (value >= 1000) return `${(value / 1000).toFixed(2)} s`;
  return `${value.toFixed(1)} ms`;
}

export function formatPct(ratio: number): string {
  if (!Number.isFinite(ratio)) return "—";
  return `${(ratio * 100).toFixed(1)}%`;
}

export function formatShortSha(sha: string | null | undefined, len = 12): string {
  if (!sha) return "—";
  return sha.length > len ? `${sha.slice(0, len)}…` : sha;
}

export function formatUtcTimestamp(iso: string | null | undefined): string {
  if (!iso) return "—";
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) return iso;
  return `${parsed.toISOString().slice(0, 19).replace("T", " ")}Z`;
}

export function formatJsonPretty(raw: string | unknown): string {
  if (typeof raw === "string") {
    try {
      return JSON.stringify(JSON.parse(raw), null, 2);
    } catch {
      return raw;
    }
  }
  try {
    return JSON.stringify(raw, null, 2);
  } catch {
    return String(raw);
  }
}

export function humanizeIdentifier(value: string): string {
  return value.replaceAll("_", " ");
}
