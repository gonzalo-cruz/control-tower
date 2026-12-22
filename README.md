# Iberian Supply Chain Disruption Control Tower (v2.1)

> **Autonomous closed-loop neuro-symbolic operations control tower** for simulated B2B industrial disruptions across the Iberian Peninsula (Spain + Portugal). Live public telemetry and a seeded stochastic event engine trigger 72-hour cascades across an 18-hub digital twin; a proactive Watchdog surfaces solver-verified recommendations; a two-speed time-expanded MILP (`<300 ms` warm-start fork + async Monte Carlo P90) exposes binding shadow prices and IIS conflicts; dual prices talk *back* to a bbox-grounded legal RAG subgraph to unlock contractual waivers and telemetry-verified Force Majeure clauses with proven EUR ROI; the operator inspects counterfactuals in a 2.5D WebGL theatre (with sea-lanes, 1-click Crisis Mode, 2×2 spatial diff, and read-only Ops Copilot) and approves an atomic Postgres SQL diff + legal dispatch packet + signed Post-mortem PDF before any ERP mutation.

> **Status:** **v2.1 Final Release complete** — v1 (`F0–F6`), v2.0 (*Autonomous Event-Driven Tower*), and v2.1 (*Iberian Digital Twin 2.0, Local Plugin Kit, Read-Only Ops Copilot & `Iberia Polymers` FDE Package*) are integrated on `main` and verified via the Poteto gate (`make verify`), frozen `dev`/`golden` 10-metric scorecard, `events_dev` 6/6 scorecard, Jev vs. DeepSeek ablation, and 6/6 Chaos harness. Replay mode runs at **`€0.00` LLM cost** with zero API keys.
>
> **Synthetic by design (`0% proprietary data — 100% synthetic entities + public APIs`):** 100% synthetic industrial entities, tariffs, contracts, and names (zero real company data, logos, or branding). The `Iberia Polymers` reference customer narrative is inspired by multimodal energy/industrial logistics patterns observed during an internship at Repsol. Real external data comes strictly from five zero-key public Spanish/EU APIs with SHA-256 cached snapshot fallbacks.

---

## Hero: 2.5D Operations Theatre & Public Surfaces

![2.5D Iberian Operations Theatre scrubbing the 72-hour Cartagena cascade](docs/assets/theatre-cascade.gif)

*S1 Cartagena 72 h outage + Mediterranean storm in Replay mode (`€0.00`, zero API keys): scrubbing `T+0 → T+72 h` drains the Valencia 3D buffer tower at `T+18 h`, triggers the VIP IberPlast furnace-restart cliff, and drives cumulative bleed beyond `€184k` with no intervention.*

| Forensic PDF bbox split-screen (`PyMuPDF`) | Closed-loop Pareto frontier + Unlock fork |
|---|---|
| ![Forensic PDF bbox split-screen](docs/assets/pdf-bbox.gif) | ![Pareto frontier and Force Majeure unlock fork](docs/assets/pareto-unlock.gif) |
| Actual rendered PDF page with verified `[x0, y0, x1, y1]` bbox vs. live `erp.orders` row and Force Majeure certificate. | 3-axis Pareto (`Cost EUR × Delay h × Scope 3 tCO2e`) with P50/P90 risk bands, binding shadow prices, and one-click Force Majeure unlock shifting the frontier and 2.5D map. |

**Four live Next.js 15 surfaces:**
- **`/`** — **2.5D Operations Theatre** (18-hub ES+PT network, cached maritime sea-lanes, 72 h Cascade Scrubber, 1-click Crisis Mode with reproducible seed, 2×2 Ghost-vs-Fork compare, Watchdog Recommendation Tray, What-If NL + IIS bar, narrated agent rail, read-only Ops Copilot, Cost Meter HUD, Presenter Mode) + **Lakehouse & AgentOps Forensics Workbench**.
- **`/case-study`** — Public **`Iberia Polymers` FDE Case Study** (Discovery matrix, architecture diagram, interactive editable ROI simulator, empirical *"Why Not Just an LLM?"* ablation, 3-stage Shadow → HITL → Write rollout).
- **`/evals`** — Static public evaluation dashboard backed by committed [`web/public/evals.json`](web/public/evals.json) (MLflow stays private).
- **`/replay`** — Zero-backend shareable **Replay Player** backed by [`web/public/replays-bundle.json`](web/public/replays-bundle.json).

High-resolution stills: [2.5D theatre](docs/assets/theatre-baseline.png) · [PDF Clause 7.2 split-screen](docs/assets/pdf-bbox-split.png) · [Force Majeure Clause 11.3 split-screen](docs/assets/pdf-bbox-fm-split.png) · [Pareto unlock](docs/assets/pareto-unlock.png) · [Fork spatial diff + IIS](docs/assets/fork-spatial-diff.png) · [Forensics Workbench](docs/assets/workbench-forensics.png) · [6/6 Chaos matrix](docs/assets/workbench-chaos.png).

---

## Thesis: why this is not a chatbot wrapper

1. **Legal–mathematical arbitrage closes the loop.** `domain/sensitivity.py` extracts dual shadow prices on feasible plans or the minimal **IIS** on `INFEASIBLE` plans; `waiver_arbitrage` queries contracts specifically for those binding bottlenecks and re-solves every candidate escape hatch deterministically with its exact contractual fee. An `UnlockMove` is emitted only if its net EUR ROI is mathematically proven by the solver.
2. **LLMs never do optimization or legal-threshold math (Poteto boundary).** All 72 h temporal flow balance, ADR Class 3 segregation, rail minimum lots, Scope 3 carbon math, Force Majeure thresholds, stochastic event generation (`domain/events.py`), Monte Carlo P90 risk (`domain/risk.py`), and verifier checks live in pure `src/control_tower/domain/` (`OR-Tools` + pure Python), enforced by an AST/import boundary test against LLM/LangGraph/DB/HTTP leakage.
3. **Proactive autonomy with zero recomputation.** The deterministic Watchdog monitors feeds + `erp.*` and emits typed Recommendation Cards; `Approve & Fork` branches from the `PostgresSaver` checkpoint at `evidence_join` and resumes downstream with **`0` SQL/RAG re-executions** (`fork_p95 = 169.96 ms < 300 ms`).
4. **Lean cognitive topology & hard LLM budget guard.** Four typed LangGraph subgraphs (`data_graph`, `contracts_graph`, `decision_graph`, `action_graph`) and six genuine roles — deterministic logic stays pure Python (`€0.00`), never wrapped as faux-agents. `graph/llm.py` enforces per-run/daily EUR caps, content-addressed caching, and an `LLM_DISABLED=true` kill switch.
5. **Deterministic evidence, ACID writes & local extensibility.** Every PDF citation carries verified `(pdf_id, page_number, clause_id, bbox, verbatim_quote)`; ERP writes require `interrupt()` HITL + idempotent `erp.execution_ledger` (`idempotency_key`, `diff_sha256`, `legal_notice_sha256`); signed ReportLab Post-mortem PDFs export directly from ledger hashes; a local `PluginProtocol` ships 4 contract-tested connectors proving the platform is not hardcoded to Iberia.

---

## Architecture (v2.1 closed loop)

```text
 5 zero-key public Iberian feeds                    Iberian Digital Twin 2.0 (seed=202701)
 MITECO fuel · Open-Meteo weather/marine            18 hubs ES+PT (incl. Sines, Lisboa, Porto)
 OSRM road geometry · DGT DATEX II XML              36+ customers · 4 SKUs · Sea-Lanes GeoJSON
 REData apidatos.ree.es (gCO2/kWh + EUR/MWh)        10-type Stochastic Event Engine (SplitMix64)
              │                                                   │
              └──────────────────────────┬────────────────────────┘
                                         ▼
 ┌──────────────────── Delta Lakehouse (deltalake + DuckDB + dbt-duckdb) ────────────────────┐
 │ Bronze _delta_log v0 → v1 → v2 (+ sim_events_raw) → Silver + silver.quarantine_records    │
 │ → Gold network_edges / dependency_graph / hub_buffer_depletion / order_exposure / health   │
 └───────────────┬────────────────────────────────────────────────────────────────────────────┘
                 │ Gold (read-only DuckDB)                PostgreSQL 16 + pgvector
                 │                                        erp.* · rag.contract_chunks (bbox/RRF)
                 │                                        pgvector incident memory · PostgresSaver
                 ▼
 ┌──────────────────── Proactive Watchdog & 4-Subgraph LangGraph Core ───────────────────────┐
 │ Watchdog (EWMA + dedupe/cooldown) ──► Recommendation Card ──► Approve & Auto-Fork         │
 │                                                                                           │
 │ [data_graph]      SQL Impact (DuckDB Gold · AST whitelist · bounded self-repair ≤ 3)      │
 │ [contracts_graph] Contracts & Contradiction (BM25 + pgvector RRF · PyMuPDF bbox · 4-class)│
 │                   + Addendum Watcher (pdf_folder_watcher → HITL ERP rule diff proposals)  │
 │              └──────────► evidence_join ◄══ PostgresSaver fork anchor (0 SQL/RAG recalls) │
 │                               │                                                           │
 │ [decision_graph]  Event Triage & Constraint Parser (Jev Choice / What-If NL DSL → Pydantic│
 │                   ──► Two-Speed MILP: Sync Warm-Start Fork (<300 ms) + Async MC P90 (SSE) │
 │                   ──► Waiver Arbitrage (Dual Shadow Prices / IIS ↔ Legal RAG → Net ROI)   │
 │                   ──► Independent Critic & Verifier (domain/verifier.py + Jev Noul/Score) │
 │                               │                                                           │
 │ [action_graph]    Legal Drafting + Git SQL Diff + Legal Notice Packet (telemetry SHA-256) │
 │                   ──► hitl_approval (interrupt()) ──► erp_executor (ACID idempotency_key) │
 │                   ──► Signed Post-mortem PDF (ReportLab, €0.00 from ledger hashes)        │
 │                                                                                           │
 │ [Read-Only Copilot] On-demand tool-grounded Q&A over state/DB/lineage with citations      │
 │ [Budget Guard]      Replay €0.00 · demo-live ≤ €0.05/run · content-addressed cache        │
 └───────────────────────────────────────────────────────────────────────────────────────────┘
              │                                              │
              ▼                                              ▼
  FastAPI SSE + Local Plugin Kit (4 plugins)      MLflow 3 + dev/golden/events_dev + 6/6 Chaos
  Next.js 15: / (2.5D Theatre + Forensics) · /case-study · /evals · /replay · Presenter Mode
```

**Stack:** Python 3.12 · `uv` · `deltalake` (delta-rs) · `DuckDB` · `dbt-duckdb` · PostgreSQL 16 + `pgvector` · `psycopg` v3 · LangGraph + `PostgresSaver` · OR-Tools (`SCIP+GLOP`) · PyMuPDF + ReportLab · MLflow 3 · FastAPI SSE · Next.js 15 + Tailwind + MapLibre GL JS + Deck.gl + React Flow.

---

## Verification scorecards

### 1. Frozen v1 `dev` vs. `golden` benchmark (10 metrics — 100% PASS)

**Reproducibility protocol:** deterministic seed `202701`, `EXTERNAL_FEEDS_MODE=snapshot`, MLflow 3 experiment `control-tower`, `30 dev` / `15 golden` split with 0 overlap. `golden` was run once and never tuned against; CI gates only `dev`.

| Split | Command | Incidents | MLflow 3 run ID | Elapsed | All 10 thresholds |
|---|---|---:|---|---:|---|
| `dev` | `uv run eval --split dev` | 30 | `a55855eac56449749d652bcbbb9f4084` | 483.81 s | **PASS** |
| `golden` | `uv run eval --split golden` | 15 | `c96a0142403143e4bb606c3f3af3bebf` | 232.26 s | **PASS** |

| Metric | Gate threshold | `dev` (30) | `golden` (15) | Status |
|---|---|---|---|---|
| `sql_impact_exact_match` | `≥ 95%` | **100%** (30/30) | **100%** (15/15) | PASS / PASS |
| `sql_recovery_rate` | `≥ 90%` | **100%** (30/30) | **100%** (15/15) | PASS / PASS |
| `citation_faithfulness` | `≥ 98%` | **100%** (784/784) | **100%** (390/390) | PASS / PASS |
| `bbox_citation_validity` | `== 100%` | **100%** (784/784) | **100%** (390/390) | PASS / PASS |
| `contradiction_detection_f1` | `F1 ≥ 0.92`, 0 critical FN | **1.0000** (0 FP / 0 FN, critical FN 0/112) | **1.0000** (0 FP / 0 FN, critical FN 0/50) | PASS / PASS |
| `plan_mathematical_validity` | `== 100%` | **100%** (30/30) | **100%** (15/15) | PASS / PASS |
| `optimality_gap_pct` | `≤ 2.0%` | **0.0000%** (92 anchors) | **0.0000%** (52 anchors) | PASS / PASS |
| `waiver_arbitrage_precision_and_roi` | precision `≥ 95%` & 100% solver ROI | **100% / 100%** (4/4 valid, 0 hallucinated) | **100% / 100%** (0 proposals, vacuous — see Gotchas) | PASS / PASS |
| `time_travel_zero_recompute` | `== 100%` | **100%** (30/30) | **100%** (15/15) | PASS / PASS |
| `cost_and_latency` | `< 0.03 EUR/inc`, E2E p95 `< 12 s`, fork `< 300 ms` | **0.000000 EUR** · p95 **1600.4 ms** · fork mean **216.4 ms** (p95 297.0) | **0.000000 EUR** · p95 **1468.7 ms** · fork mean **210.1 ms** (p95 287.5) | PASS / PASS |

Full per-incident breakdown: [`docs/08-evaluation-design.md` §7.3](docs/08-evaluation-design.md).

### 2. v2.0 `events_dev` benchmark (30 seeded stochastic events — 6/6 PASS)

Evaluated on an isolated seeded split (`uv run eval --split events_dev --no-mlflow`, `6.11 s` total, zero touch on v1 `golden`):

| Metric | Gate threshold | `events_dev` (30 events) | Status |
|---|---|---|---|
| `event_detection_rate` | `≥ 95%` | **100.0%** | **PASS** |
| `recommendation_acceptance_rate` | `≥ 95%` | **100.0%** | **PASS** |
| `p90_calibration_coverage` | `≥ 80%` | **88.83%** | **PASS** |
| `fork_p95_latency_ms` | `< 300 ms` | **169.96 ms** | **PASS** |
| `zero_recompute_rate` | `== 100%` | **100.0%** | **PASS** |
| `llm_cost_eur_per_event` | `== 0.0 EUR` (Replay) | **0.00 EUR/event** | **PASS** |

### 3. System 1 (`TypeSafe Jev`) vs. System 2 (`DeepSeek`) ablation

Same gate questions (`constraint_parser` + `verifier_guardrail`) run through both engines and logged to MLflow 3 (`ablation_jev_vs_deepseek.json`):

| Split | Engine | p50 latency | p95 latency | EUR / 100 inc. | Contrad. F1 | Brier | ECE | Parser acc | Tier acc | Fallbacks |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `dev` | System 1 (Jev) | 200.3 ms | 237.4 ms | **0.0000** | 1.0000 | 0.0041 | 0.0440 | 1.0000 | 1.0000 | **0/52** |
| `dev` | System 2 (DeepSeek) | 4626.4 ms | 9341.9 ms | 0.3075 | 1.0000 | 0.0005 | 0.0187 | 1.0000 | 1.0000 | **0/52** |
| `golden` | System 1 (Jev) | 201.1 ms | 242.8 ms | **0.0000** | 1.0000 | 0.0029 | 0.0384 | 1.0000 | 1.0000 | **0/25** |
| `golden` | System 2 (DeepSeek) | 4304.7 ms | 9318.1 ms | 0.2887 | 1.0000 | 0.0005 | 0.0198 | 1.0000 | 1.0000 | **0/25** |

Takeaway: DeepSeek holds a slight calibration edge (golden Brier `0.0005` vs. `0.0029`) with equal F1/accuracy, while Jev is **~21× faster** (`~0.20 s` vs. `~4.30 s` p50), costs `€0.00` vs. `~€0.29 / 100 decisions`, and sits behind a deterministic fail-closed fallback — so Jev handles closed System 1 gates and DeepSeek stays reserved for open System 2 synthesis.

### 4. Chaos Harness (`6/6 PASS`)

`uv run chaos` injects six real failure modes (`data/outputs/chaos_report.json`, `passed=6`, `failed=0`, `all_passed=true`):

| ID | Fault injected | Verified behavior | Result |
|---|---|---|---|
| `CH-01` | Live MITECO / Open-Meteo / OSRM / DGT / REData return HTTP 500 or timeout | Exponential backoff (3 attempts) → SHA-256 verified snapshot fallback + degradation tags | **PASS** |
| `CH-02` | Critical multi-doc contradiction: Addendum `+183%` SLA penalty + `€85,000` furnace-restart cliff | Flagged `CRITICAL` with valid PyMuPDF bbox, `requires_escalation=true`, auto-commit blocked | **PASS** |
| `CH-03` | Bronze schema drift `delay_mins → eta_slip_minutes`, `−450 t` stock, malformed DGT XML | Clean rows promoted; corrupt rows/XML isolated in `silver.quarantine_records`; counterfactual impact green | **PASS** |
| `CH-04` | Malformed SQL / nonexistent column on attempt 1 | Retry reads DuckDB error, repairs in ≤3 attempts, matches ground truth; non-SELECT AST blocked | **PASS** |
| `CH-05` | Duplicate `erp_executor` invocation for same incident/branch | Exactly one mutation; `execution_ledger` replays identical `diff_sha256` / `legal_notice_sha256` | **PASS** |
| `CH-06` | Infeasible Time-Travel constraint (Puertollano + Rail bans on Huelva outage) | Honest `INFEASIBLE` + exact IIS minimal conflict & shortfall tons; verifier blocks hallucinated plans; spot-charter rescue surfaced | **PASS** |

![Forensics Workbench showing 6/6 Chaos matrix](docs/assets/workbench-chaos.png)

---

## Visual evidence (real Replay UI captures)

All captures come from the live app in `APP_MODE=replay` rendered by `Next.js 15 + MapLibre GL JS + Deck.gl` against the FastAPI backend (real `PyMuPDF` page PNGs, real OR-Tools forks).

| Evidence | What it shows |
|---|---|
| [PDF Clause 7.2 split-screen](docs/assets/pdf-bbox-split.png) | `CTR-IBERPLAST-2026-ADD p.4` bbox over `3,400 EUR/h + €85,000 cliff` vs. stale `erp.orders` row + Force Majeure certificate (`SHA-256` proof, 12 h notice window). |
| [Pareto unlock fork](docs/assets/pareto-unlock.png) | Ghost `v1` frontier vs. lowered post-unlock frontier (`−€64,000`), applied Unlock Move banner, rerouted 2.5D corridors, `FORK-1` latency badge with `0 SQL/RAG`. |
| [Fork spatial diff + IIS](docs/assets/fork-spatial-diff.png) | Operator ban on `HUB-VAL` yields honest `INFEASIBLE`, minimal IIS shortfall by SKU, and a solver-proven Force Majeure rescue option. |
| [Forensics Workbench](docs/assets/workbench-forensics.png) | Medallion flow (Bronze → Silver → Gold) and Delta `_delta_log` `v1 → v2` diff (`+20 / −14` rows) with quarantine counterfactual. |
| [6/6 Chaos matrix](docs/assets/workbench-chaos.png) | Chaos resilience cards and raw evidence panel from `data/outputs/chaos_report.json`. |

---

## Quickstart (from zero, zero API keys)

Prerequisites: **Python 3.12+**, [`uv`](https://docs.astral.sh/uv/), **Node.js 22+ / npm**, **Docker + Docker Compose**.
Replay/snapshot defaults require **no LLM, Jev, or external feed API keys**. Never commit `.env`.

```bash
# 1. Configure environment (optional for Replay; keep secrets out of git)
cp .env.example .env

# 2. Start PostgreSQL 16 + pgvector and MLflow 3
docker compose up -d postgres mlflow

# 3. Install Python dependencies
uv sync

# 4. Smoke-check toolchain, Postgres, pgvector, schema, MLflow 3 and Delta writes
make doctor

# 5. Seed deterministic synthetic ERP and build the Medallion lakehouse (Bronze v0..v2 → Silver → Gold)
EXTERNAL_FEEDS_MODE=snapshot make seed
EXTERNAL_FEEDS_MODE=snapshot make pipeline

# 6. Validate all dbt data contracts
(cd dbt_project && uv run dbt test --profiles-dir .)

# 7. Run the canonical Poteto verification gate (ruff, format, mypy, proven-red eval test, pytest, web contracts)
make verify
```

### Run the full v2.1 site (API + 2.5D War-Room + Public Pages)

```bash
# Terminal A — FastAPI SSE backend (Replay mode, snapshot feeds, deterministic gates, €0.00 LLM)
APP_MODE=replay EXTERNAL_FEEDS_MODE=snapshot DECISION_ENGINE=deterministic \
  uv run uvicorn control_tower.api.main:app --host 127.0.0.1 --port 8000

# Terminal B — Next.js 15 production server
cd web
npm ci
NEXT_PUBLIC_API_URL=http://127.0.0.1:8000 npm run build
NEXT_PUBLIC_API_URL=http://127.0.0.1:8000 npm run start -- -H 127.0.0.1 -p 3000
```

Explore all four routes:
1. **`http://127.0.0.1:3000/`** — Operations Theatre & Forensics Workbench:
   - Trigger **1-click Crisis Mode** (or pick `S1`–`S10`) to stream seeded events onto the 18-hub ES+PT 2.5D map with animated maritime sea-lanes.
   - Scrub **`T+0 → T+72 h`** (`0.5x / 1x / 2x`), toggle **2×2 Ghost-vs-Fork Compare**, and inspect Watchdog **Recommendation Cards** (`Approve & Fork` in `<300 ms`).
   - Open **Evidence** (PyMuPDF bbox vs. `erp.orders`), **Pareto** (3-axis SVG + async Monte Carlo P50/P90 bands + What-If NL & IIS bar + *Why this plan?* drawer), **Commit** (Git SQL diff + Legal Packet + signed Post-mortem PDF), **Ops Copilot** (read-only cited Q&A), and **Forensics** (Medallion, Delta `v0..v2`, Quarantine, Feeds, Ablation, Chaos).
2. **`http://127.0.0.1:3000/case-study`** — Public `Iberia Polymers` FDE case study with interactive ROI simulator and *Launch Replay*.
3. **`http://127.0.0.1:3000/evals`** — Static public evaluation & ablation dashboard.
4. **`http://127.0.0.1:3000/replay`** — Shareable zero-backend Replay Player.

### Re-run evals, Chaos, plugins and E2E tests

```bash
# Enforce docs/08 thresholds on dev (30 incidents) + Chaos report
uv run chaos
uv run gate --eval-report data/evals/eval_dev.json --chaos-report data/outputs/chaos_report.json

# Eval splits (never tune on golden)
uv run eval --split dev
uv run eval --split events_dev --no-mlflow
uv run eval --split golden
uv run eval --split dev --ablation decision-engine

# Proven-red CI regressions
uv run pytest -q tests/evals/test_gate_proven_red.py

# Local Plugin Kit (4 core plugins, D25)
uv run plugins list
uv run plugins validate
ENABLED_PLUGINS=csv_topology_import,webhook_events uv run plugins list

# Frontend Playwright smoke suites (Operations Theatre, Forensics, /case-study, /evals, /replay)
cd web && npx playwright install chromium && npm run test:e2e
```

> `uv run eval` logs to MLflow 3 at `MLFLOW_TRACKING_URI` (`http://localhost:5000`). Pass `--no-mlflow` for offline CI runs. Live LLM/Jev modes require provider keys and `ADMIN_API_KEY` in `.env` (never committed); Replay and CI require zero keys.

---

## Repository layout

```text
src/control_tower/
  domain/          # Pure Python + OR-Tools: 72 h MILP (warm-start), Pareto, dual/IIS, FM, events, Monte Carlo P90, What-If DSL, explainability, verifier
  db/              # Postgres 16 + pgvector pool, migrations, bootstrap, idempotent ERP seeder, execution ledger
  synthetic/       # 18-hub ES+PT network, 36+ clients, seeded generator (S1–S10, 45 incidents + GT), ReportLab PDFs + bbox manifest
  external/        # 5 zero-key public feeds (MITECO, Open-Meteo, OSRM, DGT, REData) + cached sea_lanes.geojson + SHA-256 fallback
  lakehouse/       # deltalake v0..v2 writer/Time-Travel, sim_events Bronze ingest, dirty injector, health/quarantine
  rag/             # PyMuPDF clause chunker (bbox + page PNG), hybrid BM25 + pgvector RRF, Addendum Watcher
  watchdog/        # Proactive EWMA/threshold monitor, persistent dedupe/cooldown queue, Recommendation Cards
  copilot/         # Read-only tool-grounded Ops Copilot with citations, rate limit & prompt-injection guards
  memory/          # Structured pgvector incident/decision/carrier reliability memory
  graph/           # 4 typed LangGraph subgraphs (data/contracts/decision/action), 6 roles, Budget Guard + cache, PostgresSaver forks, Jev/LLM/deterministic DecisionEngine
  api/             # FastAPI SSE, Replay engine (live OR-Tools forks), contracts PNG/bbox, Post-mortem PDF, security/CORS/rate-limit
  plugins/         # Local trusted PluginProtocol, entry-point registry, CLI + 4 core plugins (csv_topology_import, webhook_events, pdf_folder_watcher, mock_erp_odata)
  evals/           # MLflow 3 eval runner (dev/golden/events_dev), Jev vs DeepSeek ablation, Chaos harness, static /evals.json exporter, gate
  config.py        # Pydantic Settings (Replay/Live, budget guard, feeds, DB, MLflow, CORS, rate limits, ENABLED_PLUGINS)
  doctor.py        # `make doctor` infrastructure smoke-check
dbt_project/       # dbt-duckdb staging → silver + quarantine → gold models and data tests
data/
  external/snapshots/  # Versioned SHA-256 fallback snapshots + sea_lanes.geojson (committed)
  replays/             # Recorded S1–S5 normalized SSE traces (committed)
  raw/delta/duckdb/evals/outputs/contracts/cache  # Generated runtime artifacts (gitignored)
docs/              # Spec, ADRs D1–D26, build plan, eval design, demo script, v2 roadmap, deploy/ops runbooks, FDE Iberia Polymers pack, assets
scripts/           # Canonical Poteto gate (`verify.sh`) and public smoke verifier (`public_smoke.py`)
web/               # Next.js 15 Technical-Brutalist Obsidian frontend (/, /case-study, /evals, /replay) + contract & Playwright tests
kanvas.json        # Live task board (state, dependencies, worker tiers, review notes)
```

---

## Documentation

- [01 — Project Specification](docs/01-project-spec.md)
- [03 — Architecture & Design Decisions (D1–D26)](docs/03-decisions.md)
- [07 — Build Plan & Gates](docs/07-build-plan.md)
- [08 — Evaluation Design, MLflow 3 & Chaos (frozen `dev`/`golden` results)](docs/08-evaluation-design.md)
- [09 — 90-Second Demo Script & Technical Defense](docs/09-demo-script.md)
- [10 — v2.0 / v2.1 Roadmap](docs/10-v2-roadmap.md)
- [11 — Public Deployment Runbook](docs/11-deployment.md)
- [12 — Operations Runbook & Hardening Checklist](docs/12-operations-runbook.md)
- [Iberia Polymers FDE Customer Package (One-Pager, Discovery, Objections, ROI, 5–8 min Demo)](docs/fde/README.md)
- [Static MLflow-free `/evals.json` Export](web/public/evals.json)
- [Kanvas board snapshot (read-only HTML)](docs/kanvas-snapshot.html)

---

## Gotchas

1. **Runtime artifacts are gitignored.** A clean clone includes committed snapshots (`data/external/snapshots/`), `sea_lanes.geojson`, and Replay traces (`data/replays/`), but not `data/delta`, `data/contracts`, `data/evals`, `data/outputs`, or `data/control_tower.duckdb`. Run `make seed && make pipeline` (and `uv run chaos` / `uv run eval --split dev` for workbench artifacts). Contract PDFs are generated lazily by the API on first run.
2. **The `web` Compose service is a health stub, not the Next.js app.** `docker compose up -d postgres mlflow` starts the backing services; use the local `npm run build && npm run start` commands above for the full 2.5D UI and public pages.
3. **`golden` is a frozen benchmark, not a tuning set.** Never tune prompts, retrieval, or solver parameters against `golden`; CI gates `dev`, and v2.0/v2.1 capabilities evaluate on `events_dev`. Timing metrics are wall-clock-sensitive to competing CPU-heavy builds or headless browsers.
4. **Golden waiver coverage is vacuous.** Held-out v1 incidents `INC-F5-07..09` yielded 0 `UnlockMove` proposals, so golden `waiver_arbitrage_precision_and_roi = 100%` has a zero denominator. Waiver/Force Majeure ROI evidence rests on the `4/4` solver-verified `dev` proposals and `CH-06`.
5. **System 1 vs. System 2 trade-off is deliberate.** DeepSeek has a small calibration edge (Brier/ECE) at ~21× latency and ~`€0.29 / 100` decisions; Jev is the default System 1 gate with deterministic fail-closed fallback. Set `LLM_API_KEY`, `TYPESAFE_API_KEY`, and `ADMIN_API_KEY` only in `.env` (never commit); `APP_MODE=live` requires `X-Admin-Key` and rejects placeholder secrets.
6. **CORS and `NEXT_PUBLIC_API_URL` are explicit.** The API allows `http://localhost:3000` and `http://127.0.0.1:3000` by default; if you serve the frontend elsewhere, set `CORS_ALLOWED_ORIGINS` and rebuild Next.js with the matching `NEXT_PUBLIC_API_URL`.
7. **Idempotent audit history.** Re-running `make seed` does not erase `erp.execution_ledger` or LangGraph checkpoints; `erp_executor` is idempotent via `idempotency_key`, so duplicate approvals never double-mutate ERP rows.
8. **Synthetic-vs-real data boundary.** Zero real company data, logos, tariffs, or confidential figures; external data comes exclusively from the five zero-key public feeds with SHA-256 snapshot fallbacks so CI and Replay remain 100% deterministic.
