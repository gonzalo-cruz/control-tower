/**
 * Pure deterministic helpers for the split-screen Forensic Evidence Inspector (D18 / F4-09).
 *
 * Bridges both the live FastAPI/LangGraph ``ContractContradiction`` wire format
 * (``src/control_tower/graph/nodes/contracts_rag.py``) and the legacy F4-03
 * ``ContradictionRecord`` frontend format without fabricating missing telemetry.
 */

import type {
  BackendClauseCitation,
  BackendContractContradiction,
  BackendUnlockMove,
  ContractClauseBoxApi,
  ContradictionInput,
  ContradictionRecord,
  JsonScalar,
  UnlockMoveInput,
} from "@/types/control-tower";

export type NormalizedBbox = readonly [number, number, number, number];
export type ContradictionSeverityTier = "critical" | "high" | "moderate" | "info";

export interface ForensicFactRow {
  key: string;
  label: string;
  erpDisplay: string;
  contractDisplay: string;
  deltaDisplay: string | null;
  mismatch: boolean;
}

export interface ForceMajeureCertificateData {
  clauseId: string;
  eligible: boolean | null;
  feedLabel: string;
  observedDisplay: string | null;
  thresholdDisplay: string | null;
  nodeId: string | null;
  telemetrySha256: string | null;
  noticeWindowHours: number;
  triggerStartedAt: string | null;
  noticeDeadlineAt: string | null;
}

export interface NormalizedContradiction {
  id: string;
  severityLabel: string;
  severityTier: ContradictionSeverityTier;
  trapClass: string;
  trapLabel: string;
  requiresEscalation: boolean;
  erpTable: string;
  erpRecordPk: string;
  entityId: string;
  pdfId: string;
  docType: string | null;
  pageNumber: number;
  clauseId: string;
  sectionTitle: string | null;
  bbox: NormalizedBbox;
  verbatimQuote: string;
  description: string | null;
  erpSummary: string;
  contractSummary: string;
  financialDeltaEur: number | null;
  deltaBadgeLabel: string;
  factRows: ForensicFactRow[];
  supersededCitation: BackendClauseCitation | null;
  forceMajeure: ForceMajeureCertificateData | null;
}

export interface BboxOverlayStyle {
  left: string;
  top: string;
  width: string;
  height: string;
}

export interface ForceMajeureCountdown {
  state: "active" | "urgent" | "expired" | "unscheduled";
  formatted: string;
  remainingMs: number | null;
  windowHours: number;
}

const EUR_FMT = new Intl.NumberFormat("en-IE", {
  style: "currency",
  currency: "EUR",
  maximumFractionDigits: 0,
});

const EUR_RATE_FMT = new Intl.NumberFormat("en-IE", {
  style: "currency",
  currency: "EUR",
  maximumFractionDigits: 2,
});

const FIELD_LABELS: Readonly<Record<string, string>> = {
  sla_penalty_eur_per_hour: "SLA penalty / h",
  stoppage_cliff_eur: "Furnace stoppage cliff",
  stoppage_threshold_hours: "Stoppage threshold",
  rail_min_lot_tonnes: "Rail min-lot",
  min_lot_tonnes: "Min lot",
  emergency_surcharge_pct: "Emergency surcharge",
  surcharge_eur: "Surcharge fee",
  adr_segregation_enforced: "ADR Class 3 segregation",
  adr_class: "ADR class",
  scope3_penalty_eur_per_tco2e: "Scope 3 carbon penalty",
  carbon_cap_tco2e: "Carbon cap",
  force_majeure_acknowledged: "ERP FM acknowledged",
  ledger_record_found: "Ledger notice filed",
  wave_threshold_m: "Wave height threshold",
  wind_gust_threshold_kmh: "Wind gust threshold",
  notice_window_hours: "Notice window",
  telemetry_verified: "Telemetry verified",
  telemetry_sha256: "Telemetry SHA-256",
};

const TRAP_LABELS: Readonly<Record<string, string>> = {
  stale_erp_vs_addendum_cliff: "Stale ERP vs Signed Addendum",
  hidden_carrier_surcharge_min_lot_adr: "Carrier Surcharge / Min-Lot / ADR",
  force_majeure_eligibility: "Force Majeure Eligibility",
  scope3_carbon_excess_penalty: "Scope 3 Carbon Penalty",
};

function isBackendContradiction(
  input: ContradictionInput,
): input is BackendContractContradiction {
  return "bbox_json" in input && "entity_table" in input;
}

function clamp01(value: number): number {
  if (!Number.isFinite(value)) {
    return 0;
  }
  return Math.max(0, Math.min(1, value));
}

export function isValidNormalizedBbox(
  bbox: readonly [number, number, number, number] | null | undefined,
): bbox is NormalizedBbox {
  if (!bbox || bbox.length !== 4) {
    return false;
  }
  const [x0, y0, x1, y1] = bbox;
  return (
    Number.isFinite(x0) &&
    Number.isFinite(y0) &&
    Number.isFinite(x1) &&
    Number.isFinite(y1) &&
    x0 >= 0 &&
    y0 >= 0 &&
    x1 <= 1 &&
    y1 <= 1 &&
    x0 < x1 &&
    y0 < y1
  );
}

/**
 * Clamp a normalized bbox to [0, 1] and guarantee non-zero width/height for safe CSS layout.
 */
export function sanitizeBbox(
  raw: readonly [number, number, number, number],
): NormalizedBbox {
  const x0 = clamp01(raw[0]);
  const y0 = clamp01(raw[1]);
  const x1 = Math.max(x0 + 0.004, clamp01(raw[2]));
  const y1 = Math.max(y0 + 0.004, clamp01(raw[3]));
  return [Math.min(x0, 0.996), Math.min(y0, 0.996), Math.min(x1, 1), Math.min(y1, 1)];
}

/**
 * Convert normalized PyMuPDF [x0, y0, x1, y1] coordinates into percentage CSS overlay geometry.
 * Exact at any rendered container size or DPI with zero PDF.js dependency.
 */
export function computeBboxOverlayStyle(bbox: NormalizedBbox): BboxOverlayStyle {
  const safe = sanitizeBbox(bbox);
  return {
    left: `${(safe[0] * 100).toFixed(4)}%`,
    top: `${(safe[1] * 100).toFixed(4)}%`,
    width: `${((safe[2] - safe[0]) * 100).toFixed(4)}%`,
    height: `${((safe[3] - safe[1]) * 100).toFixed(4)}%`,
  };
}

export function bboxToPixelCoords(
  bbox: NormalizedBbox,
  widthPx: number,
  heightPx: number,
): readonly [number, number, number, number] {
  const safe = sanitizeBbox(bbox);
  return [
    Math.max(0, Math.min(widthPx, Math.round(safe[0] * widthPx))),
    Math.max(0, Math.min(heightPx, Math.round(safe[1] * heightPx))),
    Math.max(0, Math.min(widthPx, Math.round(safe[2] * widthPx))),
    Math.max(0, Math.min(heightPx, Math.round(safe[3] * heightPx))),
  ];
}

export function formatEurDelta(amount: number): string {
  const sign = amount > 0 ? "+" : amount < 0 ? "-" : "";
  return `${sign}${EUR_FMT.format(Math.abs(amount))}`;
}

export function truncateSha256(hash: string | null | undefined, edge = 10): string {
  if (!hash) {
    return "—";
  }
  const trimmed = hash.trim();
  if (trimmed.length <= edge * 2 + 1) {
    return trimmed;
  }
  return `${trimmed.slice(0, edge)}…${trimmed.slice(-edge)}`;
}

function humanizeFieldKey(key: string): string {
  const known = FIELD_LABELS[key];
  if (known) {
    return known;
  }
  return key
    .replaceAll("_", " ")
    .replace(/\b\w/g, (ch) => ch.toUpperCase());
}

function formatScalarValue(key: string, value: JsonScalar | undefined): string {
  if (value === undefined || value === null) {
    return "—";
  }
  if (typeof value === "boolean") {
    return value ? "true" : "false";
  }
  if (typeof value === "number") {
    if (key.includes("eur_per_hour")) {
      return `${EUR_FMT.format(value)}/h`;
    }
    if (key.includes("eur_per_tco2e")) {
      return `${EUR_RATE_FMT.format(value)}/tCO2e`;
    }
    if (key.endsWith("_eur")) {
      return EUR_FMT.format(value);
    }
    if (key.endsWith("_pct")) {
      return `${value.toFixed(1)}%`;
    }
    if (key.endsWith("_hours")) {
      return `${value} h`;
    }
    if (key.endsWith("_tonnes")) {
      return `${value.toLocaleString("en-IE")} t`;
    }
    if (key.endsWith("_m")) {
      return `${value.toFixed(1)} m`;
    }
    if (key.endsWith("_kmh")) {
      return `${value.toFixed(0)} km/h`;
    }
    return value.toLocaleString("en-IE");
  }
  if (key === "telemetry_sha256") {
    return truncateSha256(value, 8);
  }
  return value;
}

function formatNumericDelta(key: string, erpVal: number, contractVal: number): string {
  const diff = contractVal - erpVal;
  if (Math.abs(diff) < 1e-9) {
    return "0";
  }
  const sign = diff > 0 ? "+" : "-";
  const abs = Math.abs(diff);
  if (key.includes("eur_per_hour")) {
    return `${sign}${EUR_FMT.format(abs)}/h`;
  }
  if (key.includes("eur_per_tco2e")) {
    return `${sign}${EUR_RATE_FMT.format(abs)}/t`;
  }
  if (key.endsWith("_eur")) {
    return `${sign}${EUR_FMT.format(abs)}`;
  }
  if (key.endsWith("_pct")) {
    return `${sign}${abs.toFixed(1)} pp`;
  }
  if (key.endsWith("_tonnes")) {
    return `${sign}${abs.toLocaleString("en-IE")} t`;
  }
  return `${sign}${abs.toLocaleString("en-IE")}`;
}

export function computeFactDiffs(
  erpFacts: Record<string, JsonScalar>,
  contractFacts: Record<string, JsonScalar>,
): ForensicFactRow[] {
  const keys = Array.from(
    new Set([...Object.keys(erpFacts), ...Object.keys(contractFacts)]),
  );
  const rows: ForensicFactRow[] = [];

  for (const key of keys) {
    const erpVal = erpFacts[key];
    const contractVal = contractFacts[key];
    if (erpVal === undefined && contractVal === undefined) {
      continue;
    }

    let mismatch = false;
    let deltaDisplay: string | null = null;

    if (typeof erpVal === "number" && typeof contractVal === "number") {
      mismatch = Math.abs(contractVal - erpVal) > 1e-6;
      if (mismatch) {
        deltaDisplay = formatNumericDelta(key, erpVal, contractVal);
      }
    } else if (typeof erpVal === "boolean" && typeof contractVal === "boolean") {
      mismatch = erpVal !== contractVal;
      deltaDisplay = mismatch ? "FLAG MISMATCH" : null;
    } else if (erpVal !== undefined && contractVal !== undefined) {
      mismatch = String(erpVal) !== String(contractVal);
      deltaDisplay = mismatch ? "DIFF" : null;
    } else if (erpVal === undefined && contractVal !== undefined) {
      mismatch =
        key !== "telemetry_sha256" &&
        key !== "telemetry_verified" &&
        key !== "notice_window_hours";
      deltaDisplay = mismatch ? "MISSING IN ERP" : null;
    }

    rows.push({
      key,
      label: humanizeFieldKey(key),
      erpDisplay: formatScalarValue(key, erpVal),
      contractDisplay: formatScalarValue(key, contractVal),
      deltaDisplay,
      mismatch,
    });
  }

  // Sort mismatched facts first so the critical contradiction leads visually.
  return rows.sort((a, b) => Number(b.mismatch) - Number(a.mismatch));
}

function normalizeSeverity(raw: string): {
  label: string;
  tier: ContradictionSeverityTier;
} {
  const upper = raw.trim().toUpperCase();
  if (upper === "CRITICAL" || upper === "CONTRADICTION_CRITICAL") {
    return { label: "CONTRADICTION_CRITICAL", tier: "critical" };
  }
  if (upper === "HIGH") {
    return { label: "CONTRADICTION_HIGH", tier: "high" };
  }
  if (upper === "MEDIUM" || upper === "MODERATE" || upper === "CONTRADICTION_MODERATE") {
    return { label: "CONTRADICTION_MODERATE", tier: "moderate" };
  }
  return { label: upper || "INFO", tier: "info" };
}

function inferFinancialDeltaEur(
  erpFacts: Record<string, JsonScalar>,
  contractFacts: Record<string, JsonScalar>,
): number | null {
  const erpCliff = erpFacts.stoppage_cliff_eur;
  const contractCliff = contractFacts.stoppage_cliff_eur;
  if (typeof contractCliff === "number") {
    const base = typeof erpCliff === "number" ? erpCliff : 0;
    const diff = contractCliff - base;
    if (Math.abs(diff) > 1e-6) {
      return diff;
    }
  }
  const erpSurcharge = erpFacts.surcharge_eur;
  const contractSurcharge = contractFacts.surcharge_eur;
  if (typeof contractSurcharge === "number") {
    const base = typeof erpSurcharge === "number" ? erpSurcharge : 0;
    const diff = contractSurcharge - base;
    if (Math.abs(diff) > 1e-6) {
      return diff;
    }
  }
  return null;
}

function buildDeltaBadgeLabel(
  trapClass: string,
  financialDeltaEur: number | null,
  erpFacts: Record<string, JsonScalar>,
  contractFacts: Record<string, JsonScalar>,
): string {
  if (financialDeltaEur !== null) {
    return `Δ ${formatEurDelta(financialDeltaEur)}`;
  }
  const erpSla = erpFacts.sla_penalty_eur_per_hour;
  const contractSla = contractFacts.sla_penalty_eur_per_hour;
  if (typeof erpSla === "number" && typeof contractSla === "number" && erpSla !== contractSla) {
    return `Δ ${formatNumericDelta("sla_penalty_eur_per_hour", erpSla, contractSla)}`;
  }
  const erpCarbon = erpFacts.scope3_penalty_eur_per_tco2e;
  const contractCarbon = contractFacts.scope3_penalty_eur_per_tco2e;
  const baseCarbon = typeof erpCarbon === "number" ? erpCarbon : 0;
  if (
    typeof contractCarbon === "number" &&
    Math.abs(contractCarbon - baseCarbon) > 1e-9
  ) {
    const delta = formatNumericDelta(
      "scope3_penalty_eur_per_tco2e",
      baseCarbon,
      contractCarbon,
    ).replace(/\/t$/, "/tCO2e");
    return `Δ ${delta}`;
  }
  if (trapClass === "force_majeure_eligibility") {
    return "Δ FM UNACK";
  }
  if (erpFacts.adr_segregation_enforced === false) {
    return "Δ ADR RISK";
  }
  return "Δ CONFLICT";
}

function extractForceMajeureFromBackend(
  item: BackendContractContradiction,
): ForceMajeureCertificateData | null {
  const isFm =
    item.contradiction_class === "force_majeure_eligibility" ||
    typeof item.contract_facts.telemetry_sha256 === "string";
  if (!isFm) {
    return null;
  }

  const sha =
    typeof item.contract_facts.telemetry_sha256 === "string"
      ? item.contract_facts.telemetry_sha256
      : null;
  const windowRaw = item.contract_facts.notice_window_hours;
  const windowHours =
    typeof windowRaw === "number" && Number.isFinite(windowRaw) && windowRaw > 0
      ? windowRaw
      : 12;
  const waveThreshold =
    typeof item.contract_facts.wave_threshold_m === "number"
      ? `${item.contract_facts.wave_threshold_m.toFixed(1)} m wave`
      : typeof item.contract_facts.wind_gust_threshold_kmh === "number"
        ? `${item.contract_facts.wind_gust_threshold_kmh.toFixed(0)} km/h wind`
        : null;

  const observedMatch = item.description.match(
    /(open_meteo_\w+|dgt_\w+)\s+([\w_]+)=([0-9.]+)\s*(\S*)/i,
  );
  const feedLabel = observedMatch?.[1]
    ? observedMatch[1].replaceAll("_", " ").toUpperCase()
    : "DGT / OPEN-METEO";
  const observedDisplay =
    observedMatch?.[3] !== undefined
      ? `${observedMatch[3]} ${observedMatch[4] ?? ""}`.trim()
      : null;

  const startedAt =
    typeof item.contract_facts.trigger_started_at === "string"
      ? item.contract_facts.trigger_started_at
      : null;
  const deadlineAt =
    typeof item.contract_facts.notice_deadline_at === "string"
      ? item.contract_facts.notice_deadline_at
      : null;

  return {
    clauseId: item.clause_id,
    eligible:
      typeof item.contract_facts.telemetry_verified === "boolean"
        ? item.contract_facts.telemetry_verified
        : null,
    feedLabel,
    observedDisplay,
    thresholdDisplay: waveThreshold,
    nodeId: item.entity_id || null,
    telemetrySha256: sha,
    noticeWindowHours: windowHours,
    triggerStartedAt: startedAt,
    noticeDeadlineAt: deadlineAt,
  };
}

export function isBackendUnlockMove(
  move: UnlockMoveInput,
): move is BackendUnlockMove {
  return "move_type" in move && "unlock_id" in move;
}

export function getUnlockMoveId(move: UnlockMoveInput): string {
  return isBackendUnlockMove(move) ? move.unlock_id : move.waiver_id;
}

export function getUnlockMoveLabel(move: UnlockMoveInput): string {
  if (isBackendUnlockMove(move)) {
    const kind = move.move_type.replaceAll("_", " ");
    return `${kind} · ${move.entity_id}`;
  }
  return move.title;
}

export function extractForceMajeureFromUnlockMoves(
  unlockMoves: readonly UnlockMoveInput[],
  scope?: { clauseId?: string; entityId?: string },
): ForceMajeureCertificateData | null {
  const isFmMove = (move: UnlockMoveInput): boolean => {
    if (isBackendUnlockMove(move)) {
      return (
        move.move_type.toUpperCase() === "INVOKE_FORCE_MAJEURE" ||
        move.clause_id === "11.3"
      );
    }
    const mech = typeof move.mechanism === "string" ? move.mechanism.toUpperCase() : "";
    return mech.includes("FORCE_MAJEURE") || move.clause_id === "11.3";
  };

  const matchesScope = (move: UnlockMoveInput): boolean => {
    if (!scope?.clauseId && !scope?.entityId) {
      return true;
    }
    if (scope.clauseId && move.clause_id === scope.clauseId) {
      return true;
    }
    if (scope.entityId && isBackendUnlockMove(move) && move.entity_id === scope.entityId) {
      return true;
    }
    return false;
  };

  const fmMove = unlockMoves.find((move) => isFmMove(move) && matchesScope(move));
  if (!fmMove) {
    return null;
  }

  if (isBackendUnlockMove(fmMove)) {
    return {
      clauseId: fmMove.clause_id,
      eligible: fmMove.telemetry_sha256 !== null ? true : null,
      feedLabel: "DGT / OPEN-METEO",
      observedDisplay: null,
      thresholdDisplay: null,
      nodeId: fmMove.entity_id || null,
      telemetrySha256: fmMove.telemetry_sha256,
      noticeWindowHours: 12,
      triggerStartedAt: null,
      noticeDeadlineAt: null,
    };
  }

  const deadlineHours =
    typeof fmMove.notice_deadline_hours === "number" &&
    Number.isFinite(fmMove.notice_deadline_hours) &&
    fmMove.notice_deadline_hours > 0
      ? fmMove.notice_deadline_hours
      : 12;

  return {
    clauseId: fmMove.clause_id,
    eligible: fmMove.telemetry_sha256 !== null ? true : null,
    feedLabel: "DGT / OPEN-METEO",
    observedDisplay: null,
    thresholdDisplay: null,
    nodeId: null,
    telemetrySha256: fmMove.telemetry_sha256,
    noticeWindowHours: deadlineHours,
    triggerStartedAt: null,
    noticeDeadlineAt: null,
  };
}

export function normalizeContradiction(
  input: ContradictionInput,
): NormalizedContradiction {
  if (isBackendContradiction(input)) {
    const severity = normalizeSeverity(input.severity);
    const financialDeltaEur = inferFinancialDeltaEur(
      input.erp_facts,
      input.contract_facts,
    );
    const factRows = computeFactDiffs(input.erp_facts, input.contract_facts);
    const primaryMismatch = factRows.find((row) => row.mismatch) ?? factRows[0];

    return {
      id: input.contradiction_id,
      severityLabel: severity.label,
      severityTier: severity.tier,
      trapClass: input.contradiction_class,
      trapLabel: TRAP_LABELS[input.contradiction_class] ?? input.contradiction_class,
      requiresEscalation: input.requires_escalation,
      erpTable: input.entity_table,
      erpRecordPk: input.erp_record_pk,
      entityId: input.entity_id,
      pdfId: input.pdf_id,
      docType: input.doc_type,
      pageNumber: input.page_number,
      clauseId: input.clause_id,
      sectionTitle: input.section_title,
      bbox: sanitizeBbox(input.bbox_json),
      verbatimQuote: input.verbatim_quote,
      description: input.description,
      erpSummary: primaryMismatch
        ? `${primaryMismatch.label}: ${primaryMismatch.erpDisplay}`
        : `${input.entity_table} (${input.erp_record_pk})`,
      contractSummary: primaryMismatch
        ? `${primaryMismatch.label}: ${primaryMismatch.contractDisplay}`
        : `Clause ${input.clause_id}`,
      financialDeltaEur,
      deltaBadgeLabel: buildDeltaBadgeLabel(
        input.contradiction_class,
        financialDeltaEur,
        input.erp_facts,
        input.contract_facts,
      ),
      factRows,
      supersededCitation: input.superseded_citation ?? null,
      forceMajeure: extractForceMajeureFromBackend(input),
    };
  }

  const legacy: ContradictionRecord = input;
  const severity = normalizeSeverity(legacy.severity);
  const deltaBadgeLabel =
    legacy.financial_delta_eur !== null
      ? `Δ ${formatEurDelta(legacy.financial_delta_eur)}`
      : legacy.trap_class === "force_majeure_eligibility"
        ? "Δ FM UNACK"
        : "Δ CONFLICT";

  return {
    id: legacy.contradiction_id,
    severityLabel: severity.label,
    severityTier: severity.tier,
    trapClass: legacy.trap_class,
    trapLabel: TRAP_LABELS[legacy.trap_class] ?? legacy.trap_class,
    requiresEscalation: severity.tier === "critical" || severity.tier === "high",
    erpTable: legacy.erp_table,
    erpRecordPk: legacy.erp_row_pk,
    entityId: legacy.erp_row_pk,
    pdfId: legacy.citation.pdf_id,
    docType: legacy.citation.doc_type ?? null,
    pageNumber: legacy.citation.page_number,
    clauseId: legacy.citation.clause_id,
    sectionTitle: null,
    bbox: sanitizeBbox(legacy.citation.bbox),
    verbatimQuote: legacy.citation.verbatim_quote,
    description: null,
    erpSummary: legacy.erp_value,
    contractSummary: legacy.contract_value,
    financialDeltaEur: legacy.financial_delta_eur,
    deltaBadgeLabel,
    factRows: [
      {
        key: "contradicted_term",
        label: TRAP_LABELS[legacy.trap_class] ?? legacy.trap_class,
        erpDisplay: legacy.erp_value,
        contractDisplay: legacy.contract_value,
        deltaDisplay: deltaBadgeLabel,
        mismatch: true,
      },
    ],
    supersededCitation: null,
    forceMajeure: null,
  };
}

/**
 * Resolve the highest-precision bbox for the active clause: prefer backend
 * PyMuPDF metadata coordinates for the matching clause_id, else fall back to
 * the SSE event's verified bbox_json.
 */
export function resolveActiveClauseBox(
  item: NormalizedContradiction,
  metadataClauses: readonly ContractClauseBoxApi[] | undefined,
): NormalizedBbox {
  if (metadataClauses) {
    const matched = metadataClauses.find(
      (clause) => clause.clause_id === item.clauseId,
    );
    if (matched && isValidNormalizedBbox(matched.bbox_json)) {
      return matched.bbox_json;
    }
  }
  return item.bbox;
}

export function formatCountdownMs(remainingMs: number): string {
  const clamped = Math.max(0, Math.floor(remainingMs / 1000));
  const hours = Math.floor(clamped / 3600);
  const minutes = Math.floor((clamped % 3600) / 60);
  const seconds = clamped % 60;
  return [hours, minutes, seconds]
    .map((part) => String(part).padStart(2, "0"))
    .join(":");
}

export function computeForceMajeureCountdown(
  certificate: ForceMajeureCertificateData,
  nowMs: number,
): ForceMajeureCountdown {
  const windowHours = certificate.noticeWindowHours > 0 ? certificate.noticeWindowHours : 12;
  let deadlineMs: number | null = null;

  if (certificate.noticeDeadlineAt) {
    const parsed = Date.parse(certificate.noticeDeadlineAt);
    if (Number.isFinite(parsed)) {
      deadlineMs = parsed;
    }
  } else if (certificate.triggerStartedAt) {
    const started = Date.parse(certificate.triggerStartedAt);
    if (Number.isFinite(started)) {
      deadlineMs = started + windowHours * 3600 * 1000;
    }
  }

  if (deadlineMs === null) {
    return {
      state: "unscheduled",
      formatted: `${String(windowHours).padStart(2, "0")}:00:00`,
      remainingMs: null,
      windowHours,
    };
  }

  const remainingMs = deadlineMs - nowMs;
  if (remainingMs <= 0) {
    return {
      state: "expired",
      formatted: "00:00:00",
      remainingMs: 0,
      windowHours,
    };
  }

  return {
    state: remainingMs <= 2 * 3600 * 1000 ? "urgent" : "active",
    formatted: formatCountdownMs(remainingMs),
    remainingMs,
    windowHours,
  };
}
