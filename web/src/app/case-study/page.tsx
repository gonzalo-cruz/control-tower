import type { Metadata } from "next";
import Link from "next/link";
import { PublicTopRail } from "@/components/shell/PublicTopRail";
import { ArchitectureDiagramSvg } from "@/components/case-study/ArchitectureDiagramSvg";
import { DiscoveryMatrixPanel } from "@/components/case-study/DiscoveryMatrixPanel";
import { RoiSimulatorPanel } from "@/components/case-study/RoiSimulatorPanel";

export const metadata: Metadata = {
  title: "Iberia Polymers Case Study — Iberia Control Tower",
  description:
    "Forward Deployed Engineering case study for Iberia Polymers (0% proprietary data): 72-hour industrial cascade, 12-question discovery matrix, closed-loop MILP-RAG architecture, and editable ROI model.",
};

const FAILURE_MECHANISMS = [
  {
    code: "01.A",
    title: "Temporal Buffer Cliffs & Modal Physics",
    metric: "T+18h → T+36h",
    metricSub: "HUB-VAL dry → €85k furnace cliff",
    body: "When Cartagena (TERM-CAR) goes offline during a 3.8 m Mediterranean storm, static single-period rerouters miss how downstream buffers drain in 6-hour buckets. Valencia empties at T+18 h; VIP IberPlast triggers an irreversible €85,000 furnace-restart cliff at T+36 h — driving €184,200 in 72 h exposure while ADR Class 3 hazmat rules block co-loading SOLV-IND-90 with food-grade PP-HOMO-25.",
  },
  {
    code: "01.B",
    title: "Silent ERP-to-PDF Legal Drift",
    metric: "€1,200/h → €3,400/h",
    metricSub: "+183% SLA hidden in Addendum p.4",
    body: "Stale transactional ERP tables still price IberPlast delays at €1,200/h with zero stoppage cliff. A signed PDF addendum (CTR-IBERPLAST-2026-ADD, p. 4, Clause 7.2) overrides both figures. Without parallel SQL + PyMuPDF bounding-box verification, dispatch optimizes against the wrong objective function.",
  },
  {
    code: "01.C",
    title: "Unproven Escape Hatches & Dirty Feeds",
    metric: "€64,000 / -450 t",
    metricSub: "FM 11.3 unlock & Quarantine guard",
    body: "Contracts also hide lawful escape hatches — Force Majeure Clause 11.3 (triggered by Open-Meteo wave height 3.8 m > 3.5 m within a 12 h filing window) and paid rail min-lot waivers. Simultaneously, corrupted Bronze feeds (-450 t negative stock, malformed DGT XML) trigger phantom INFEASIBLE crises unless quarantined in Silver.",
  },
] as const;

const ROLLOUT_STAGES = [
  {
    stage: "01 · Shadow Read-Only",
    window: "Weeks 1–3",
    scope:
      "Read-only ERP/TMS views + PDF contract corpus + 5 public zero-key feeds (APP_MODE=replay). Zero write access to ERP.",
    exitGate:
      "Discrepancy recall ≥ 95% on 3 historical incidents; signed baseline KPI ledger.",
  },
  {
    stage: "02 · Co-Pilot HITL",
    window: "Weeks 4–7",
    scope:
      "Live 2.5D Operations Theatre, What-If Time-Travel forks (< 300 ms), Git-style SQL dry-run diff + Legal Notice Packet reviewed by Ops & Legal.",
    exitGate:
      "fork_p95 < 300 ms verified; ≥ 80% recommendation acceptance; Legal & InfoSec sign-off.",
  },
  {
    stage: "03 · Guarded Execution",
    window: "Weeks 8–12",
    scope:
      "Scoped ERP write-back strictly behind LangGraph interrupt() approval, erp.execution_ledger idempotency_key, and tested rollback runbook.",
    exitGate:
      "Zero duplicate commits, zero unapproved mutations, live key-rotation & kill-switch drill passed.",
  },
] as const;

export default function CaseStudyPage() {
  return (
    <div className="min-h-dvh bg-paper text-ink flex flex-col">
      <PublicTopRail
        activeRoute="case-study"
        rightSlot={
          <Link
            href="/replay?s=S1&t=36&branch=no_action&presenter=1"
            className="ct-btn ct-btn--primary min-h-[30px] text-xs no-underline"
          >
            Launch Replay
          </Link>
        }
      />

      <main className="flex-1 w-full max-w-[1440px] mx-auto border-x border-rule">
        {/* HERO SPREAD: 65/35 Asymmetric Technical-Brutalist Dossier */}
        <section
          aria-labelledby="case-study-hero-title"
          className="grid grid-cols-1 lg:grid-cols-12 border-b border-rule ct-grid-bg"
        >
          <div className="lg:col-span-8 p-lg md:p-xl flex flex-col justify-between gap-lg bg-paper/90">
            <div className="flex flex-col gap-md">
              <div className="flex flex-wrap items-center gap-xs">
                <span className="ct-measure text-xs px-xs py-[2px] bg-paper-2 border border-rule-2 text-ink">
                  FDE CASE STUDY // DOSSIER-01
                </span>
                <span className="ct-measure text-xs px-xs py-[2px] border border-success bg-success-soft text-success">
                  0% PROPRIETARY DATA · 100% SYNTHETIC + PUBLIC APIS
                </span>
              </div>

              <h1
                id="case-study-hero-title"
                className="font-display font-medium text-ink leading-[1.03] tracking-[-0.035em]"
                style={{ fontSize: "clamp(2.25rem, 4.6vw, 4rem)" }}
              >
                Iberia Polymers: Closed-Loop Control Over a 72-Hour Industrial Cascade.
              </h1>

              <p className="text-md text-ink-2 leading-relaxed max-w-[68ch]">
                Modeled on multimodal European energy and industrial logistics patterns
                observed during an internship at Repsol — road/rail/sea handoffs, signed
                PDF contract addendums, and non-linear factory stoppage cliffs — built
                strictly with{" "}
                <strong className="text-ink font-medium">
                  zero proprietary data, brands, or figures
                </strong>
                . Deterministic synthetic entities (<span className="ct-measure">seed=202701</span>)
                meet five live zero-key Spanish/EU public feeds.
              </p>
            </div>

            <div className="flex flex-wrap items-center gap-sm pt-sm border-t border-rule">
              <Link
                href="/replay?s=S1&t=36&branch=no_action"
                data-testid="launch-replay-cta"
                className="ct-btn ct-btn--primary min-h-[40px] px-md text-sm no-underline"
              >
                Launch Replay Player →
              </Link>
              <Link
                href="/replay?s=S1&t=36&branch=no_action&presenter=1"
                data-testid="launch-presenter-cta"
                className="ct-btn min-h-[40px] px-md text-sm no-underline"
              >
                Start 90s Presenter Cut
              </Link>
              <Link
                href="/evals"
                className="ct-btn ct-btn--ghost min-h-[40px] px-sm text-sm no-underline ct-measure"
              >
                Inspect /evals (15/15 Golden) →
              </Link>
            </div>
          </div>

          {/* Right 35%: Scale-Jump Verified Benchmark Instrument */}
          <aside className="lg:col-span-4 border-t lg:border-t-0 lg:border-l border-rule bg-paper-2 p-lg flex flex-col justify-between gap-lg ct-ticks">
            <div>
              <span className="ct-measure text-[11px] uppercase tracking-wider text-muted block">
                Reference Disruption · S1 Cartagena
              </span>
              <p className="ct-measure text-hud-hero font-medium text-error mt-xs leading-none">
                €184,200
              </p>
              <p className="text-xs text-ink-2 mt-2xs">
                72h unmitigated exposure incl. €85,000 VIP furnace-restart cliff
              </p>
            </div>

            <dl className="divide-y divide-rule border-y border-rule text-xs">
              <div className="py-xs flex items-baseline justify-between gap-sm">
                <dt className="text-muted">MILP Optimality Gap</dt>
                <dd className="ct-measure text-success font-medium">0.0000% (144 anchors)</dd>
              </div>
              <div className="py-xs flex items-baseline justify-between gap-sm">
                <dt className="text-muted">PyMuPDF BBox Validity</dt>
                <dd className="ct-measure text-success font-medium">100% (1,174 / 1,174)</dd>
              </div>
              <div className="py-xs flex items-baseline justify-between gap-sm">
                <dt className="text-muted">Time-Travel Fork p95</dt>
                <dd className="ct-measure text-ink font-medium">170.0 ms · 0 recompute</dd>
              </div>
              <div className="py-xs flex items-baseline justify-between gap-sm">
                <dt className="text-muted">Chaos Resilience Suite</dt>
                <dd className="ct-measure text-success font-medium">6 / 6 PASS</dd>
              </div>
              <div className="py-xs flex items-baseline justify-between gap-sm">
                <dt className="text-muted">Replay Mode LLM Cost</dt>
                <dd className="ct-measure text-ink font-medium">€0.00 / incident</dd>
              </div>
            </dl>

            <p className="ct-measure text-[11px] text-muted leading-relaxed">
              Feeds: MITECO · Open-Meteo Marine · OSRM · DGT DATEX II · REData
              apidatos.ree.es (SHA-256 cached snapshots).
            </p>
          </aside>
        </section>

        {/* 01 / THE PROBLEM */}
        <section
          id="problem"
          aria-labelledby="problem-heading"
          className="grid grid-cols-1 lg:grid-cols-12 border-b border-rule"
        >
          <div className="lg:col-span-4 p-lg border-b lg:border-b-0 lg:border-r border-rule bg-paper-3 flex flex-col justify-between gap-md">
            <div>
              <span className="ct-measure text-xs text-accent-2 block mb-xs">
                01 // THE PROBLEM
              </span>
              <h2
                id="problem-heading"
                className="text-2xl font-medium text-ink leading-tight"
              >
                Why chatbots and static spreadsheets fail industrial cascades
              </h2>
              <p className="text-sm text-muted mt-sm leading-relaxed">
                Industrial disruptions destroy €100k–€1M/day because physical time-expanded
                inventory, legal contract drift, and dirty telemetry collide at the same hour.
              </p>
            </div>
            <div className="border-t border-rule pt-sm grid grid-cols-2 gap-sm">
              <div>
                <span className="ct-measure text-hud-sub text-ink block">72 h</span>
                <span className="text-xs text-muted">6 h bucket horizon</span>
              </div>
              <div className="border-l border-rule pl-sm">
                <span className="ct-measure text-hud-sub text-error block">4</span>
                <span className="text-xs text-muted">Legal trap classes</span>
              </div>
            </div>
          </div>

          <div className="lg:col-span-8 divide-y divide-rule">
            {FAILURE_MECHANISMS.map((item) => (
              <article
                key={item.code}
                className="p-lg grid grid-cols-1 md:grid-cols-12 gap-md items-start"
              >
                <div className="md:col-span-4">
                  <span className="ct-measure text-xs text-muted block">
                    {item.code}
                  </span>
                  <h3 className="text-md font-medium text-ink mt-2xs">
                    {item.title}
                  </h3>
                  <p className="ct-measure text-sm text-warn mt-sm">
                    {item.metric}
                  </p>
                  <p className="text-xs text-muted">{item.metricSub}</p>
                </div>
                <p className="md:col-span-8 text-sm text-ink-2 leading-relaxed max-w-[66ch]">
                  {item.body}
                </p>
              </article>
            ))}
          </div>
        </section>

        {/* 02 / DISCOVERY */}
        <section
          id="discovery"
          aria-labelledby="discovery-heading"
          className="p-lg border-b border-rule flex flex-col gap-md"
        >
          <div className="grid grid-cols-1 lg:grid-cols-12 gap-md items-end">
            <div className="lg:col-span-7">
              <span className="ct-measure text-xs text-accent-2 block mb-xs">
                02 // FDE DISCOVERY
              </span>
              <h2
                id="discovery-heading"
                className="text-2xl font-medium text-ink leading-tight"
              >
                12 questions that separate real optimization from chatbot theatre
              </h2>
            </div>
            <p className="lg:col-span-5 text-sm text-muted leading-relaxed">
              Structured for a 45–60 minute discovery call with Operations, Planning,
              Legal, and Data/IT leads. Every question maps directly to a verified module
              in the stack.
            </p>
          </div>

          <DiscoveryMatrixPanel />
        </section>

        {/* 03 / ARCHITECTURE + WHY NOT JUST AN LLM */}
        <section
          id="architecture"
          aria-labelledby="architecture-heading"
          className="p-lg border-b border-rule flex flex-col gap-md"
        >
          <div className="grid grid-cols-1 lg:grid-cols-12 gap-md items-end">
            <div className="lg:col-span-7">
              <span className="ct-measure text-xs text-accent-2 block mb-xs">
                03 // ARCHITECTURE &amp; COGNITIVE SEPARATION
              </span>
              <h2
                id="architecture-heading"
                className="text-2xl font-medium text-ink leading-tight"
              >
                Closed-loop neuro-symbolic arbitrage: MILP talks back to Legal RAG
              </h2>
            </div>
            <p className="lg:col-span-5 text-sm text-muted leading-relaxed">
              System 2 LLMs handle generative synthesis; System 1 (Jev) handles calibrated
              routing gates; pure Python <span className="ct-measure text-ink-2">domain/</span>{" "}
              + OR-Tools owns 100% of optimization, dual shadow prices, IIS, and legal-threshold math.
            </p>
          </div>

          <ArchitectureDiagramSvg />

          {/* Empirical "Why Not Just an LLM?" Callout Strip */}
          <div className="border border-rule-2 bg-paper-2 grid grid-cols-1 lg:grid-cols-12 divide-y lg:divide-y-0 lg:divide-x divide-rule">
            <div className="lg:col-span-5 p-md flex flex-col justify-between gap-sm">
              <div>
                <span className="ct-measure text-[11px] uppercase tracking-wider text-warn">
                  Empirical Objection Defense · MLflow 3 Ablation
                </span>
                <h3 className="text-lg font-medium text-ink mt-2xs">
                  &ldquo;Why not just put an LLM in the hot path?&rdquo;
                </h3>
                <p className="text-xs text-ink-2 mt-xs leading-relaxed">
                  Before parser hardening, raw DeepSeek broke JSON contracts on{" "}
                  <strong className="text-error">61.5% (32/52)</strong> of gate calls at{" "}
                  <strong className="text-error">15.32 s p95</strong>. Even post-fix (0%
                  fallbacks), System 2 remains{" "}
                  <strong className="text-ink">21×–39× slower</strong> than System 1 Jev —
                  breaking interactive &lt; 300 ms Time-Travel forks.
                </p>
              </div>
              <Link
                href="/evals#ablation"
                className="ct-measure text-xs text-accent-2 hover:text-ink"
              >
                View full pre-fix &amp; post-fix ablation charts in /evals →
              </Link>
            </div>

            <div className="lg:col-span-7 grid grid-cols-1 sm:grid-cols-3 divide-y sm:divide-y-0 sm:divide-x divide-rule">
              <div className="p-md">
                <span className="ct-measure text-[11px] text-muted block">
                  PRE-FIX DEEPSEEK
                </span>
                <p className="ct-measure text-hud-sub text-error mt-xs">61.5%</p>
                <p className="ct-measure text-xs text-ink-2 mt-2xs">15,322 ms p95</p>
                <p className="text-xs text-muted mt-2xs">
                  32/52 malformed JSON fallbacks
                </p>
              </div>
              <div className="p-md">
                <span className="ct-measure text-[11px] text-muted block">
                  POST-FIX DEEPSEEK
                </span>
                <p className="ct-measure text-hud-sub text-warn mt-xs">9,342 ms</p>
                <p className="ct-measure text-xs text-ink-2 mt-2xs">€0.31 / 100 inc.</p>
                <p className="text-xs text-muted mt-2xs">
                  0% fallbacks · Brier 0.0005 edge
                </p>
              </div>
              <div className="p-md bg-paper-3">
                <span className="ct-measure text-[11px] text-success block">
                  SYSTEM 1 JEV + OR-TOOLS
                </span>
                <p className="ct-measure text-hud-sub text-success mt-xs">212–243 ms</p>
                <p className="ct-measure text-xs text-ink mt-2xs">€0.00 / 100 inc.</p>
                <p className="text-xs text-muted mt-2xs">
                  0% fallbacks · 0.0000% MILP gap
                </p>
              </div>
            </div>
          </div>
        </section>

        {/* 04 / INTERACTIVE EDITABLE ROI MODEL */}
        <section
          id="roi"
          aria-labelledby="roi-heading"
          className="p-lg border-b border-rule flex flex-col gap-md"
        >
          <div className="grid grid-cols-1 lg:grid-cols-12 gap-md items-end">
            <div className="lg:col-span-7">
              <span className="ct-measure text-xs text-accent-2 block mb-xs">
                04 // INTERACTIVE ROI MODEL (SIMULATED)
              </span>
              <h2
                id="roi-heading"
                className="text-2xl font-medium text-ink leading-tight"
              >
                Edit discovery assumptions live &amp; stress-test Year 1 payback
              </h2>
            </div>
            <p className="lg:col-span-5 text-sm text-muted leading-relaxed">
              Anchored to the synthetic S1 Cartagena exposure (€184,200). All figures are
              illustrative planning assumptions — adjust every lever or export CSV for
              finance review.
            </p>
          </div>

          <RoiSimulatorPanel />
        </section>

        {/* 05 / THREE-STAGE ROLLOUT & FOOTER CTA */}
        <section
          id="rollout"
          aria-labelledby="rollout-heading"
          className="p-lg flex flex-col gap-lg"
        >
          <div>
            <span className="ct-measure text-xs text-accent-2 block mb-xs">
              05 // DEPLOYMENT PATH (NO RIP-AND-REPLACE)
            </span>
            <h2
              id="rollout-heading"
              className="text-2xl font-medium text-ink leading-tight"
            >
              12-week progressive rollout from read-only shadow to ACID execution
            </h2>
          </div>

          <div className="border border-rule divide-y divide-rule bg-paper-2">
            {ROLLOUT_STAGES.map((item) => (
              <div
                key={item.stage}
                className="grid grid-cols-1 lg:grid-cols-12 gap-sm px-md py-md items-baseline"
              >
                <div className="lg:col-span-3">
                  <p className="text-sm font-medium text-ink">{item.stage}</p>
                  <p className="ct-measure text-xs text-accent-2">{item.window}</p>
                </div>
                <p className="lg:col-span-5 text-sm text-ink-2 leading-relaxed">
                  {item.scope}
                </p>
                <p className="lg:col-span-4 lg:border-l lg:border-rule lg:pl-md text-xs text-muted leading-relaxed">
                  <span className="ct-measure uppercase text-success block mb-3xs">
                    Exit Gate
                  </span>
                  {item.exitGate}
                </p>
              </div>
            ))}
          </div>

          {/* Closing Action Strip */}
          <div className="border border-rule-2 bg-paper-3 p-lg flex flex-wrap items-center justify-between gap-md ct-ticks">
            <div>
              <span className="ct-measure text-xs text-muted block">
                READY TO INSPECT LIVE ARTIFACTS · ZERO API KEYS
              </span>
              <p className="text-xl font-medium text-ink mt-2xs">
                Scrub the 72-hour Cartagena cascade or review the frozen evaluation ledger.
              </p>
            </div>
            <div className="flex flex-wrap items-center gap-sm">
              <Link
                href="/replay?s=S1&t=36&branch=no_action"
                className="ct-btn ct-btn--primary min-h-[40px] px-md text-sm no-underline"
              >
                Launch Replay Player →
              </Link>
              <Link
                href="/evals"
                className="ct-btn min-h-[40px] px-md text-sm no-underline"
              >
                Open /evals Report
              </Link>
              <Link
                href="/"
                className="ct-btn ct-btn--ghost min-h-[40px] px-sm text-sm no-underline"
              >
                Live 2.5D Tower
              </Link>
            </div>
          </div>
        </section>
      </main>
    </div>
  );
}
