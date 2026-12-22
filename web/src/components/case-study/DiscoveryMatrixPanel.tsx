"use client";

import { useState } from "react";

type DiscoveryTrackId = "ALL" | "A" | "B" | "C" | "D";

interface DiscoveryQuestion {
  num: string;
  track: Exclude<DiscoveryTrackId, "ALL">;
  trackLabel: string;
  title: string;
  question: string;
  signal: string;
  redFlag: string;
}

const DISCOVERY_QUESTIONS: readonly DiscoveryQuestion[] = [
  {
    num: "01",
    track: "A",
    trackLabel: "Physics & Economics",
    title: "Multi-period cascade window",
    question:
      "Walk me through your last major terminal or corridor outage. At what hour did a downstream hub run dry, and which customer line hit a step-function shutdown or furnace-restart cliff?",
    signal: "Buffer hours by hub, shutdown cliff EUR, VIP priority matrix.",
    redFlag: "Team only tracks weekly OTIF and cannot name a cliff threshold.",
  },
  {
    num: "02",
    track: "A",
    trackLabel: "Physics & Economics",
    title: "Modal constraints & ADR hazmat rules",
    question:
      "Which SKUs cannot share a truck, barge, or rail wagon (e.g., ADR Class 3 solvents vs. food-grade pellets), and what are your rail min-lots or cabotage windows?",
    signal: "Incompatibility matrix, rail min-lot tonnes, modal lead times.",
    redFlag: "Planners assume any carrier can haul any SKU until dispatch rejects.",
  },
  {
    num: "03",
    track: "A",
    trackLabel: "Physics & Economics",
    title: "Unwritten operational overrides",
    question:
      "During a crisis, what constraints do dispatchers enforce verbally that never appear in ERP/TMS (e.g., 'bypass Valencia during port strikes')?",
    signal: "Top 5 recurring ad-hoc bans driving Time-Travel What-If forks.",
    redFlag: "Overrides live only in WhatsApp/phone calls with zero audit trail.",
  },
  {
    num: "04",
    track: "B",
    trackLabel: "Contracts & Legal Traps",
    title: "ERP-to-PDF drift",
    question:
      "Where do executed contract terms live today — and how often does a signed PDF addendum (updated SLA penalty, stoppage cliff, surcharge) lag behind the ERP rate card?",
    signal: "Addendum ingestion lag (days/weeks) and recent penalty surprises.",
    redFlag: "ERP rates updated annually while commercial addendums change quarterly.",
  },
  {
    num: "05",
    track: "B",
    trackLabel: "Contracts & Legal Traps",
    title: "Escape hatches & waiver fees",
    question:
      "Which contractual levers unlock capacity when the baseline network is infeasible — paid rail min-lot waivers, spot-charter riders, alternative ports — and who owns approval?",
    signal: "Clause types, fixed/variable fees, net-ROI approval thresholds.",
    redFlag: "Ops never reads carrier tariffs during incidents; leaves waivers unused.",
  },
  {
    num: "06",
    track: "B",
    trackLabel: "Contracts & Legal Traps",
    title: "Force Majeure evidence standard",
    question:
      "When invoking Force Majeure on marine storms or highway closures, what timestamped proof does Legal accept, and how short is the formal filing window?",
    signal: "Numeric wave/wind/road thresholds (Open-Meteo, DGT) + 12 h window.",
    redFlag: "Claims lost because telemetry wasn't cryptographically archived in time.",
  },
  {
    num: "07",
    track: "C",
    trackLabel: "Lakehouse Hygiene",
    title: "Dirty feeds & silent failures",
    question:
      "In the last 6 months, what schema changes, negative/duplicate stock records, or malformed carrier XML/EDI drops slipped into planning reports?",
    signal: "Frequency of bad drops and weekly manual reconciliation hours.",
    redFlag: "Corrupt negative stock feeds directly into optimizers causing phantom crises.",
  },
  {
    num: "08",
    track: "C",
    trackLabel: "Lakehouse Hygiene",
    title: "Scope 3 & fuel pass-through",
    question:
      "How do you currently price diesel surcharges (MITECO) and Scope 3 tCO2e trade-offs when deciding between electric rail (REData), sea, and emergency trucks?",
    signal: "Shadow or regulated EUR/tCO2e price and modal emission accounting.",
    redFlag: "ESG reporting happens 6 months post-hoc instead of on the dispatch Pareto.",
  },
  {
    num: "09",
    track: "C",
    trackLabel: "Lakehouse Hygiene",
    title: "Read-only integration seam",
    question:
      "If we start Stage 1 in shadow mode with zero ERP write access, what is the lowest-friction read export (Postgres/DuckDB view, CSV drop, or OData) and who signs off?",
    signal: "Data owner, refresh cadence, NDA/PII exclusion rules.",
    redFlag: "Project stalls waiting 6 months for SAP write-API governance.",
  },
  {
    num: "10",
    track: "D",
    trackLabel: "HITL & Governance",
    title: "Audit & idempotency requirements",
    question:
      "If an operator approves a reroute and Legal dispatches a notice, what audit trail must survive a crash, retry, or double-click — and who can push execute?",
    signal: "Retention policy, approver roles, idempotency_key + SHA-256 ledger.",
    redFlag: "No rollback or duplicate-write guard on ERP allocation mutations.",
  },
  {
    num: "11",
    track: "D",
    trackLabel: "HITL & Governance",
    title: "Deterministic evaluation baseline",
    question:
      "How will we prove after 30 days in shadow mode that this beat status-quo spreadsheets without relying on vibes or cherry-picked incidents?",
    signal: "3–5 historical incidents for replay, 0 FN on CRITICAL cliffs.",
    redFlag: "Success measured only by user satisfaction surveys instead of EUR & math.",
  },
  {
    num: "12",
    track: "D",
    trackLabel: "HITL & Governance",
    title: "Kill switch & budget tolerance",
    question:
      "If an external LLM provider degrades or spikes in latency/cost mid-crisis, what fallback behavior do Operations and InfoSec expect?",
    signal: "p95 interactive latency (< 300 ms fork), LLM_DISABLED=true fallback.",
    redFlag: "System blocks operational rerouting when a third-party LLM times out.",
  },
];

const TRACK_FILTERS: readonly { id: DiscoveryTrackId; label: string }[] = [
  { id: "ALL", label: "All 12" },
  { id: "A", label: "A · Physics" },
  { id: "B", label: "B · Legal Traps" },
  { id: "C", label: "C · Lakehouse" },
  { id: "D", label: "D · Governance" },
];

export function DiscoveryMatrixPanel() {
  const [track, setTrack] = useState<DiscoveryTrackId>("ALL");

  const visible =
    track === "ALL"
      ? DISCOVERY_QUESTIONS
      : DISCOVERY_QUESTIONS.filter((q) => q.track === track);

  return (
    <div className="border border-rule bg-paper-2">
      <div className="border-b border-rule px-md py-sm flex flex-wrap items-center justify-between gap-sm bg-paper-3">
        <div className="flex items-center gap-sm">
          <span className="ct-measure text-xs text-ink font-medium">
            FDE DISCOVERY MATRIX
          </span>
          <span className="ct-measure text-xs text-muted">
            {visible.length} / 12 QUESTIONS
          </span>
        </div>

        <div
          role="tablist"
          aria-label="Filter discovery questions by track"
          className="inline-flex flex-wrap border border-rule-2 bg-paper p-[2px]"
        >
          {TRACK_FILTERS.map((item) => (
            <button
              key={item.id}
              type="button"
              role="tab"
              aria-selected={track === item.id}
              onClick={() => setTrack(item.id)}
              className={`px-sm py-[4px] text-xs ct-measure cursor-pointer transition-colors duration-micro ${
                track === item.id
                  ? "bg-accent text-accent-ink font-medium"
                  : "text-muted hover:text-ink"
              }`}
            >
              {item.label}
            </button>
          ))}
        </div>
      </div>

      <div className="divide-y divide-rule">
        {visible.map((q) => (
          <div
            key={q.num}
            className="grid grid-cols-1 lg:grid-cols-12 gap-sm px-md py-sm hover:bg-paper-3/60 transition-colors duration-micro"
          >
            <div className="lg:col-span-3 flex items-baseline gap-sm">
              <span className="ct-measure text-xs text-accent-2 font-medium shrink-0">
                Q{q.num}
              </span>
              <div>
                <p className="text-sm font-medium text-ink">{q.title}</p>
                <p className="ct-measure text-[11px] text-muted">
                  {q.track} · {q.trackLabel}
                </p>
              </div>
            </div>

            <div className="lg:col-span-5">
              <p className="text-sm text-ink-2 leading-relaxed max-w-[66ch]">
                &ldquo;{q.question}&rdquo;
              </p>
            </div>

            <div className="lg:col-span-4 lg:border-l lg:border-rule lg:pl-md flex flex-col gap-2xs text-xs">
              <p className="text-ink-2">
                <span className="ct-measure text-[10px] uppercase text-success mr-xs">
                  Signal:
                </span>
                {q.signal}
              </p>
              <p className="text-muted">
                <span className="ct-measure text-[10px] uppercase text-error mr-xs">
                  Red flag:
                </span>
                {q.redFlag}
              </p>
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}
