/**
 * Guided Presenter Mode scripts (90s LinkedIn Cut & 5–8 min Executive FDE Demo)
 * and Replay Player shareable permalink codec.
 *
 * Mirrors docs/09-demo-script.md and docs/fde/05-demo-script-5-8min.md.
 */

import type { CascadeCompareMode, ScenarioId } from "@/types/control-tower";

export type PresenterScriptId = "90s" | "fde-6min";
export type ReplayLensId =
  | "events"
  | "evidence"
  | "pareto"
  | "diff"
  | "forensics";

export interface PresenterBeatChoreography {
  scenarioId: ScenarioId;
  bucketIndex: number;
  branch: CascadeCompareMode;
  lens: ReplayLensId;
  highlightNodeId: string | null;
  highlightClauseId: string | null;
}

export interface PresenterBeat {
  id: string;
  index: number;
  timeWindow: string;
  durationSec: number;
  title: string;
  caption: string;
  cueAction: string;
  reviewerSignal: string;
  choreography: PresenterBeatChoreography;
}

export interface PresenterScriptDefinition {
  id: PresenterScriptId;
  label: string;
  shortLabel: string;
  totalDurationSec: number;
  audience: string;
  beats: readonly PresenterBeat[];
}

export const PRESENTER_SCRIPTS: Record<
  PresenterScriptId,
  PresenterScriptDefinition
> = {
  "90s": {
    id: "90s",
    label: "90-Second LinkedIn Cut",
    shortLabel: "90s Cut",
    totalDurationSec: 90,
    audience: "Databricks / Palantir FDE & Industrial AI Leads",
    beats: [
      {
        id: "90s-01",
        index: 0,
        timeWindow: "0:00 – 0:12",
        durationSec: 12,
        title: "72h Cartagena Cascade & Furnace Cliff",
        caption:
          "When a petrochemical terminal goes down during a Mediterranean storm, a chatbot is useless — and static routing misses the 36-hour furnace-stoppage cliff. Here live Iberian telemetry drives a 72-hour multi-period simulation over a Delta Lakehouse.",
        cueAction:
          "Inject S1 Cartagena 72h Outage + Marine Storm. Scrub T+0h → T+36h: HUB-VAL drains empty at T+18h and VIP IberPlast triggers an €85,000 furnace-restart cliff (€184,200 total exposure).",
        reviewerSignal:
          "3-second stop-scroll visual hook + real industrial physics + zero-token WebGL/SVG craft.",
        choreography: {
          scenarioId: "S1",
          bucketIndex: 6, // T+36h
          branch: "no_action",
          lens: "events",
          highlightNodeId: "HUB-VAL",
          highlightClauseId: null,
        },
      },
      {
        id: "90s-02",
        index: 1,
        timeWindow: "0:12 – 0:28",
        durationSec: 16,
        title: "Parallel SQL + PyMuPDF BBox Forensic Proof",
        caption:
          "LangGraph audits DuckDB Gold and multi-document PDF contracts in parallel. Cross-checking the ERP against a signed addendum catches a silent €85,000 stoppage cliff — grounded to exact bounding-box coordinates inside the actual PDF.",
        cueAction:
          "Inspect CONTRADICTION_CRITICAL on CTR-IBERPLAST-2026-ADD p.4 Clause 7.2 (3,400 €/h + €85k cliff vs stale ERP 1,200 €/h) with exact normalized PyMuPDF bbox coordinates.",
        reviewerSignal:
          "Verifiable multi-doc grounding + undeniable forensic proof (100% bbox validity across 1,174 citations).",
        choreography: {
          scenarioId: "S1",
          bucketIndex: 6,
          branch: "v1",
          lens: "evidence",
          highlightNodeId: "TERM-CAR",
          highlightClauseId: "7.2",
        },
      },
      {
        id: "90s-03",
        index: 2,
        timeWindow: "0:28 – 0:44",
        durationSec: 16,
        title: "Closed-Loop MILP ⇄ Legal Waiver Arbitrage",
        caption:
          "LLMs don't do optimization math. A time-expanded MILP balances cost, delay, ADR hazmat, and live Spanish grid carbon — then feeds binding shadow prices BACK to the legal agent to uncover solver-proven escape hatches.",
        cueAction:
          "Hover the 3-Axis Pareto Frontier (Cost € × Delay h × Scope 3 tCO2e) and spotlight Clause 11.3 Force Majeure Unlock Move (Open-Meteo wave 3.8 m > 3.5 m, SHA-256 verified → €64,000 net savings).",
        reviewerSignal:
          "Bidirectional neuro-symbolic arbitrage (MILP → Legal RAG → counterfactual MILP), not a one-way wrapper.",
        choreography: {
          scenarioId: "S1",
          bucketIndex: 6,
          branch: "v1",
          lens: "pareto",
          highlightNodeId: "TERM-CAR",
          highlightClauseId: "11.3",
        },
      },
      {
        id: "90s-04",
        index: 3,
        timeWindow: "0:44 – 1:04",
        durationSec: 20,
        title: "Zero-Recompute Time-Travel Fork (< 300 ms)",
        caption:
          "Operator Time-Travel forks directly from the Postgres checkpoint — zero repeated SQL or RAG calls, live spatial diff in under 300 ms — and one-click Force Majeure unlocks €64,000 with cryptographic telemetry proof.",
        cueAction:
          "Switch to fork-1 ('No uses el almacén de Valencia') showing dashed Ghost v1 beneath rerouted corridors + 0 ms CACHED CHECKPOINT badges, then click Apply Unlock: Force Majeure 11.3 (fork-2).",
        reviewerSignal:
          "True LangGraph multi-branch checkpoint forking (0 SQL/RAG re-calls) + Ghost-vs-Fork spatial diff.",
        choreography: {
          scenarioId: "S1",
          bucketIndex: 6,
          branch: "fork-2",
          lens: "pareto",
          highlightNodeId: "HUB-VAL",
          highlightClauseId: "11.3",
        },
      },
      {
        id: "90s-05",
        index: 4,
        timeWindow: "1:04 – 1:20",
        durationSec: 16,
        title: "ACID SQL Diff, Legal Packet & Chaos Forensics",
        caption:
          "Approval commits atomically via idempotency_key alongside the verifiable legal notice. Underneath: Delta Lake Time-Travel, Silver quarantine forensics, MLflow 3 System-1 vs System-2 ablations, and a proven-red 6/6 Chaos CI gate.",
        cueAction:
          "Inspect Git-style Postgres SQL Dry-Run Diff + Auto-Drafted Legal Dispatch Packet with SHA-256 hashes, then show verified Delta v0→v2, Jev vs DeepSeek ablation, and 6/6 Chaos matrix.",
        reviewerSignal:
          "End-to-end FDE production rigor, idempotency, and honest empirical verification.",
        choreography: {
          scenarioId: "S1",
          bucketIndex: 11,
          branch: "fork-2",
          lens: "diff",
          highlightNodeId: "HUB-MAD",
          highlightClauseId: "11.3",
        },
      },
      {
        id: "90s-06",
        index: 5,
        timeWindow: "1:20 – 1:30",
        durationSec: 10,
        title: "Zero-API-Key Shareable Replay End Card",
        caption:
          "Scrub the 72-hour cascade and inspect solver-proven Time-Travel forks yourself with zero API keys at the shareable link below.",
        cueAction:
          "Hold on the full Iberian network + Forensics summary card. Copy shareable permalink for LinkedIn / outreach.",
        reviewerSignal:
          "Unbreakable hands-on proof — zero keys, zero live MLflow exposure, instant verification.",
        choreography: {
          scenarioId: "S1",
          bucketIndex: 8,
          branch: "fork-2",
          lens: "forensics",
          highlightNodeId: null,
          highlightClauseId: null,
        },
      },
    ],
  },
  "fde-6min": {
    id: "fde-6min",
    label: "5–8 Min Executive FDE Demo",
    shortLabel: "5–8m FDE",
    totalDurationSec: 390,
    audience: "VP Operations · Legal · Supply Chain Planning · Engineering Leads",
    beats: [
      {
        id: "fde-01",
        index: 0,
        timeWindow: "0:00 – 0:45",
        durationSec: 45,
        title: "Framing & Strict NDA Boundary",
        caption:
          "Before we click anything, one boundary: everything here is 0% proprietary data — 100% synthetic entities plus 5 zero-key public Spanish/EU APIs. The operational pattern models multimodal terminals, signed PDF addendums, and hidden outage cliffs.",
        cueAction:
          "Show Iberian network baseline, 5 public telemetry digests (MITECO, Open-Meteo, OSRM, DGT, REData), and S1 Cartagena baseline.",
        reviewerSignal:
          "Immediate trust & compliance posture; establishes synthetic reference customer Iberia Polymers.",
        choreography: {
          scenarioId: "S1",
          bucketIndex: 0,
          branch: "no_action",
          lens: "events",
          highlightNodeId: "TERM-CAR",
          highlightClauseId: null,
        },
      },
      {
        id: "fde-02",
        index: 1,
        timeWindow: "0:45 – 1:45",
        durationSec: 60,
        title: "The 72-Hour Cascade (Physics Over Chatbots)",
        caption:
          "Static spreadsheets and generic chatbots miss the time dimension. Here the disruption propagates in 6-hour buckets across real road geometry and coastal cabotage — showing the exact hour a buffer runs dry and turns a delay into a factory shutdown.",
        cueAction:
          "Scrub T+0h → T+18h (HUB-VAL depletes) → T+36h (VIP IberPlast +€85,000 furnace cliff; Bleed HUD hits €184,200).",
        reviewerSignal:
          "Explains why multi-period MILP is mandatory over single-period heuristics.",
        choreography: {
          scenarioId: "S1",
          bucketIndex: 6,
          branch: "no_action",
          lens: "events",
          highlightNodeId: "HUB-VAL",
          highlightClauseId: null,
        },
      },
      {
        id: "fde-03",
        index: 2,
        timeWindow: "1:45 – 2:45",
        durationSec: 60,
        title: "Parallel Audit & Forensic PDF BBox Proof",
        caption:
          "DuckDB Gold SQL and hybrid BM25 + pgvector contract RAG ran in parallel. The ERP thought delay penalties were €1,200/h; a signed PDF addendum changed it to €3,400/h plus an €85,000 furnace cliff — verified to exact PyMuPDF bounding-box coordinates.",
        cueAction:
          "Open Forensic Evidence on Clause 7.2 (CTR-IBERPLAST-2026-ADD p.4) vs stale erp.customers row.",
        reviewerSignal:
          "Eliminates hallucinated citations; Legal sees exact page, clause, and bounding box.",
        choreography: {
          scenarioId: "S1",
          bucketIndex: 6,
          branch: "v1",
          lens: "evidence",
          highlightNodeId: "TERM-CAR",
          highlightClauseId: "7.2",
        },
      },
      {
        id: "fde-04",
        index: 3,
        timeWindow: "2:45 – 4:00",
        durationSec: 75,
        title: "Bidirectional Arbitrage & Time-Travel Counterfactuals",
        caption:
          "Our pure domain/ OR-Tools MILP feeds binding dual shadow prices — or minimal IIS conflicts when infeasible — back to legal retrieval to uncover waivers and telemetry-verified Force Majeure escape hatches. Each fork resumes from the checkpoint with zero SQL or RAG recompute.",
        cueAction:
          "Walk through Pareto anchors, apply Force Majeure Clause 11.3 (fork-2, -€64,000), and compare against fork-1 Valencia bypass + S4 IIS rescue.",
        reviewerSignal:
          "Demonstrates solver-proven ROI and < 300 ms interactive Time-Travel SLA.",
        choreography: {
          scenarioId: "S1",
          bucketIndex: 6,
          branch: "fork-1",
          lens: "pareto",
          highlightNodeId: "HUB-VAL",
          highlightClauseId: "11.3",
        },
      },
      {
        id: "fde-05",
        index: 4,
        timeWindow: "4:00 – 5:00",
        durationSec: 60,
        title: "HITL Approval, ACID Execution & Audit Lineage",
        caption:
          "Nothing mutates the ERP until a human approves. Double-clicks or worker crashes hit idempotency_key inside one ACID transaction — one mutation, immutable audit lineage, and a signed Legal Dispatch Packet carrying SHA-256 telemetry proof.",
        cueAction:
          "Show Git-style SQL diff + Auto-Drafted Legal Notice Packet + diff_sha256 / legal_notice_sha256.",
        reviewerSignal:
          "Addresses CISO, Legal, and ERP-owner concerns before Stage 3 write-back.",
        choreography: {
          scenarioId: "S1",
          bucketIndex: 11,
          branch: "fork-2",
          lens: "diff",
          highlightNodeId: "HUB-MAD",
          highlightClauseId: "11.3",
        },
      },
      {
        id: "fde-06",
        index: 5,
        timeWindow: "5:00 – 6:30",
        durationSec: 90,
        title: "Why Not Just an LLM? & Stage-1 Shadow Rollout",
        caption:
          "In our MLflow ablation, raw DeepSeek fell back on 61.5% of gate calls at 15.3 s p95 — and even post-fix stays 21–39× slower than System 1 Jev at €0.00/100. Stage 1 starts in read-only shadow mode over 3 historical incidents with zero ERP write risk.",
        cueAction:
          "Show Forensics summary (v1 golden 15/15, v2 events_dev 30/30, Jev vs DeepSeek ablation, 6/6 Chaos) and ask for 3 historical incidents.",
        reviewerSignal:
          "Empirical engineering discipline + low-friction FDE discovery handoff.",
        choreography: {
          scenarioId: "S4",
          bucketIndex: 7,
          branch: "v1",
          lens: "forensics",
          highlightNodeId: "TERM-HUE",
          highlightClauseId: "9.2",
        },
      },
    ],
  },
};

export interface ReplayPermalinkState {
  scenarioId: ScenarioId;
  bucketIndex: number;
  branch: CascadeCompareMode;
  lens: ReplayLensId;
  presenter: boolean;
  scriptId: PresenterScriptId;
  beatIndex: number;
  captions: boolean;
  cleanFeed: boolean;
}

export const DEFAULT_REPLAY_PERMALINK_STATE: ReplayPermalinkState = {
  scenarioId: "S1",
  bucketIndex: 6, // T+36h cliff highlight by default
  branch: "no_action",
  lens: "events",
  presenter: false,
  scriptId: "90s",
  beatIndex: 0,
  captions: true,
  cleanFeed: false,
};

const VALID_SCENARIOS = new Set<ScenarioId>(["S1", "S2", "S3", "S4", "S5"]);
const VALID_BRANCHES = new Set<CascadeCompareMode>([
  "no_action",
  "v1",
  "fork-1",
  "fork-2",
]);
const VALID_LENSES = new Set<ReplayLensId>([
  "events",
  "evidence",
  "pareto",
  "diff",
  "forensics",
]);

function parseBoolParam(raw: string | null, fallback: boolean): boolean {
  if (raw === null) return fallback;
  if (raw === "1" || raw === "true") return true;
  if (raw === "0" || raw === "false") return false;
  return fallback;
}

export function parseReplayPermalink(
  params: URLSearchParams | Readonly<Record<string, string | null | undefined>>,
): ReplayPermalinkState {
  const get = (key: string): string | null => {
    if (params instanceof URLSearchParams) {
      return params.get(key);
    }
    const v = params[key];
    return typeof v === "string" ? v : null;
  };

  const rawScenario = get("s")?.toUpperCase() as ScenarioId | undefined;
  const scenarioId: ScenarioId =
    rawScenario && VALID_SCENARIOS.has(rawScenario)
      ? rawScenario
      : DEFAULT_REPLAY_PERMALINK_STATE.scenarioId;

  const rawT = get("t");
  let bucketIndex = DEFAULT_REPLAY_PERMALINK_STATE.bucketIndex;
  if (rawT !== null) {
    const parsedHours = Number.parseInt(rawT, 10);
    if (Number.isFinite(parsedHours)) {
      const idx = Math.round(parsedHours / 6);
      bucketIndex = Math.max(0, Math.min(11, idx));
    }
  }

  const rawBranch = get("branch") as CascadeCompareMode | null;
  const branch: CascadeCompareMode =
    rawBranch && VALID_BRANCHES.has(rawBranch)
      ? rawBranch
      : DEFAULT_REPLAY_PERMALINK_STATE.branch;

  const rawLens = get("lens") as ReplayLensId | null;
  const lens: ReplayLensId =
    rawLens && VALID_LENSES.has(rawLens)
      ? rawLens
      : DEFAULT_REPLAY_PERMALINK_STATE.lens;

  const presenter = parseBoolParam(
    get("presenter"),
    DEFAULT_REPLAY_PERMALINK_STATE.presenter,
  );
  const rawScript = get("script");
  const scriptId: PresenterScriptId =
    rawScript === "fde-6min" ? "fde-6min" : "90s";

  const maxBeat = PRESENTER_SCRIPTS[scriptId].beats.length - 1;
  const rawBeat = get("beat");
  let beatIndex = 0;
  if (rawBeat !== null) {
    const parsedBeat = Number.parseInt(rawBeat, 10);
    if (Number.isFinite(parsedBeat)) {
      beatIndex = Math.max(0, Math.min(maxBeat, parsedBeat));
    }
  }

  const captions = parseBoolParam(
    get("captions"),
    DEFAULT_REPLAY_PERMALINK_STATE.captions,
  );
  const cleanFeed = parseBoolParam(
    get("clean"),
    DEFAULT_REPLAY_PERMALINK_STATE.cleanFeed,
  );

  return {
    scenarioId,
    bucketIndex,
    branch,
    lens,
    presenter,
    scriptId,
    beatIndex,
    captions,
    cleanFeed,
  };
}

export function buildReplayPermalinkQuery(state: ReplayPermalinkState): string {
  const params = new URLSearchParams();
  params.set("s", state.scenarioId);
  params.set("t", String(state.bucketIndex * 6));
  params.set("branch", state.branch);
  params.set("lens", state.lens);
  if (state.presenter) {
    params.set("presenter", "1");
    params.set("script", state.scriptId);
    params.set("beat", String(state.beatIndex));
    if (!state.captions) {
      params.set("captions", "0");
    }
    if (state.cleanFeed) {
      params.set("clean", "1");
    }
  }
  return params.toString();
}

export function formatMmSs(totalSeconds: number): string {
  const safe = Math.max(0, Math.floor(totalSeconds));
  const m = Math.floor(safe / 60);
  const s = safe % 60;
  return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
}
