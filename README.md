# Iberian Supply Chain Disruption Control Tower (v2.0)

> **Closed-loop neuro-symbolic operations control tower** for simulated B2B industrial disruptions across the Iberian Peninsula. Live public telemetry triggers a 72-hour cascade; a time-expanded MILP exposes binding bottlenecks and IIS conflicts; the solver's dual shadow prices talk *back* to a bbox-grounded legal RAG agent to unlock contractual waivers and telemetry-verified Force Majeure clauses with solver-proven EUR ROI; the operator scrubs the counterfactual on a 2.5D WebGL map of Spain and approves an atomic Postgres SQL diff + legal notice before ERP mutation.

> **Status:** v2.0 reference implementation complete — Phases 0–5 verified with the Poteto gate (`make verify`), frozen `dev`/`golden` scorecard, 6/6 Chaos harness, and zero-key Replay UI. Public deploy and Gate 6 sign-off are tracked in `kanvas.json` (`F6-01`, `GT-07`); Replay runs locally with zero API keys using the quickstart below.
>
> **Synthetic by design (`0% proprietary data — 100% synthetic entities + public APIs`):** 100% synthetic industrial entities, tariffs, contracts and names (no real company data, logos or branding). The `Iberia Polymers` reference case is inspired by multimodal energy/industrial logistics patterns observed during an internship at Repsol. Real external data comes only from zero-key public Spanish/EU APIs with SHA-256 cached snapshot fallbacks.

---

## Hero: 2.5D Operations Theatre

![2.5D Iberian Operations Theatre scrubbing the 72-hour Cartagena cascade](docs/assets/theatre-cascade.gif)

*S1 Cartagena 72 h outage + Mediterranean storm in Replay mode (zero API keys): scrubbing `T+0 → T+72 h` drains the Valencia 3D buffer tower at `T+18 h`, triggers the VIP IberPlast furnace-restart cliff, and drives the cumulative bleed beyond `€184k` with no intervention.*

| Forensic PDF bbox split-screen (`PyMuPDF`) | Closed-loop Pareto frontier + Unlock fork |
|---|---|
| ![Forensic PDF bbox split-screen](docs/assets/pdf-bbox.gif) | ![Pareto frontier and Force Majeure unlock fork](docs/assets/pareto-unlock.gif) |
| Actual rendered PDF page with verified `[x0, y0, x1, y1]` bbox vs. live `erp.orders` row and Force Majeure certificate. | 3-axis Pareto (`Cost EUR × Delay h × Scope 3 tCO2e`), binding shadow prices, and a one-click Force Majeure unlock that shifts the frontier and reroutes the 2.5D map. |

High-resolution stills: [2.5D theatre](docs/assets/theatre-baseline.png) · [PDF Clause 7.2 split-screen](docs/assets/pdf-bbox-split.png) · [Force Majeure Clause 11.3 split-screen](docs/assets/pdf-bbox-fm-split.png) · [Pareto unlock](docs/assets/pareto-unlock.png) · [Fork spatial diff + IIS](docs/assets/fork-spatial-diff.png) · [Forensics Workbench](docs/assets/workbench-forensics.png) · [6/6 Chaos matrix](docs/assets/workbench-chaos.png).

---

## Thesis: why this is not a chatbot wrapper

1. **Legal–mathematical arbitrage closes the loop.** `domain/sensitivity.py` extracts dual shadow prices on feasible plans or the minimal **IIS** on `INFEASIBLE` plans; `waiver_arbitrage` queries contracts only for those binding bottlenecks, then re-solves every candidate legality escape hatch deterministically with its exact contractual fee. An `UnlockMove` is emitted only if its net EUR ROI is mathematically proven by the solver.
2. **LLMs never do optimization or legal-threshold math.** All 72 h temporal flow balance, ADR Class 3 segregation, rail minimum lots, Scope 3 carbon accounting, Force Majeure thresholds, Pareto optimality and verifier checks live in pure `src/control_tower/domain/` (`OR-Tools` MILP + pure Python), enforced by an AST/import boundary test against LLM/LangGraph/DB/HTTP leakage.
3. **Stateful Time-Travel without recomputation.** Operator NL constraints and unlock moves fork from the `PostgresSaver` checkpoint at `evidence_join` and resume at `constraint_parser`; SQL impact and contract RAG never re-run on any fork (`0` calls, verified by spy + trace).
4. **Deterministic evidence and closed verification.** Every citation carries `(pdf_id, page_number, clause_id, bbox, verbatim_quote)`, verified against `PyMuPDF` text and pixel boxes; ERP writes are guarded by an ACID `erp.execution_ledger` `idempotency_key`; the eval gate is proven-red on three injected regressions.

---

## Architecture (closed loop)

```text
 5 zero-key public Iberian feeds                    100% synthetic network (seed=202701)
 MITECO fuel · Open-Meteo weather/marine            5 terminals · 3 hubs · 18 customers · 4 SKUs
 OSRM routes · DGT DATEX II XML                     45 incidents (30 dev / 15 golden) + GT + PDFs
 REData apidatos.ree.es (gCO2/kWh + EUR/MWh)
              │                                                   │
              └──────────────────────────┬────────────────────────┘
                                         ▼
 ┌──────────────────── Delta Lakehouse (deltalake + DuckDB + dbt-duckdb) ────────────────────┐
 │ Bronze _delta_log v0 → v1 → v2 (10 tables) → Silver + silver.quarantine_records (8/8)     │
 │ → Gold network_edges / dependency_graph / hub_buffer_depletion / order_exposure / health   │
 └───────────────┬────────────────────────────────────────────────────────────────────────────┘
                 │ Gold (read-only DuckDB)                PostgreSQL 16 + pgvector
                 │                                        erp.* · rag.contract_chunks(bbox/tsvector/vector)
                 │                                        LangGraph PostgresSaver checkpoints
                 ▼
 ┌────────────────────────────── LangGraph closed loop ──────────────────────────────────────┐
 │ intake ─┬─ impact_sql_agent (DuckDB Gold · AST whitelist · retry ≤ 3)                     │
 │         └─ contracts_rag_agent (BM25 + pgvector RRF · PyMuPDF bbox · 4-class contradictions)│
 │              └──────────► evidence_join ◄══ PostgresSaver fork anchor (0 SQL/RAG recalls)  │
 │                               │                                                           │
 │                               ▼                                                           │
 │ constraint_parser (System 1 Jev Choice / LLM / deterministic fallback)                    │
 │                               │                                                           │
 │                               ▼                                                           │
 │ optimizer (pure domain/: OR-Tools 72 h MILP · 3-axis Pareto · dual shadow prices / IIS)   │
 │        ▲                      │                                                           │
 │        │ deterministic        ▼                                                           │
 │        │ re-solve      waiver_arbitrage (binding shadow price / IIS → legal RAG waivers   │
 │        └──────────────────────  & telemetry-verified Force Majeure → verified net ROI)     │
 │                               │                                                           │
 │                               ▼                                                           │
 │ verifier_guardrail (domain/verifier.py + Jev Noul/Choice/Score)                          │
 │                               │                                                           │
 │                               ▼                                                           │
 │ dry_run_diff (Git-style SQL diff + Legal Notice Packet with telemetry SHA-256)            │
 │                               │                                                           │
 │                               ▼                                                           │
 │ hitl_approval (LangGraph interrupt()) ──approve──► erp_executor (ACID idempotency_key)    │
 │                                                         │                                 │
 │                                                         └──► erp.execution_ledger audit │
 └───────────────────────────────────────────────────────────────────────────────────────────┘
              │                                              │
              ▼                                              ▼
  FastAPI SSE + Replay/Live switch               MLflow 3 tracing + eval gate + 6/6 Chaos
  2.5D War-Room UI (Next.js 15 + MapLibre GL JS + Deck.gl + React Flow)
```

**Stack:** Python 3.12 · `uv` · `deltalake` (delta-rs) · `DuckDB` · `dbt-duckdb` · PostgreSQL 16 + `pgvector` · `psycopg` v3 · LangGraph + `PostgresSaver` · OR-Tools · PyMuPDF + ReportLab · MLflow 3 · FastAPI SSE · Next.js 15 + Tailwind + MapLibre GL JS + Deck.gl + React Flow.

---

## Verification scorecard (frozen 2026-12-20)

**Reproducibility protocol:** deterministic seed `202701`, `EXTERNAL_FEEDS_MODE=snapshot`, MLflow 3 experiment `control-tower` (`http://localhost:5000`), `30 dev` / `15 golden` split with 0 overlap. `golden` is run once and never tuned against; CI gates only `dev`.

| Split | Command | Incidents | MLflow 3 run ID | Elapsed | All 10 thresholds |
|---|---|---:|---|---:|---|
| `dev` | `uv run eval --split dev` | 30 | `a55855eac56449749d652bcbbb9f4084` | 483.81 s | **PASS** |
| `golden` | `uv run eval --split golden` | 15 | `c96a0142403143e4bb606c3f3af3bebf` | 232.26 s | **PASS** |

### `dev` vs. frozen `golden` (10 metrics)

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

**Frozen `golden` coverage:** 15/15 PASS across all five families (3 incidents each), `13 OPTIMAL + 2 INFEASIBLE` honest solver refusals, `390/390` citations pass verbatim + bbox checks, `0` critical false negatives, `15/15` fork runs with `0` SQL/RAG recalls. Full per-incident rows: [`docs/08-evaluation-design.md` §7.3](docs/08-evaluation-design.md).

### System 1 (`TypeSafe Jev`) vs. System 2 (`DeepSeek`) ablation

Same gate questions (`constraint_parser` + `verifier_guardrail`) run through both engines and logged to MLflow 3 (`ablation_jev_vs_deepseek.json`):

| Split | Engine | p50 latency | p95 latency | EUR / 100 inc. | Contrad. F1 | Brier | ECE | Parser acc | Tier acc | Fallbacks |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `dev` | System 1 (Jev) | 200.3 ms | 237.4 ms | **0.0000** | 1.0000 | 0.0041 | 0.0440 | 1.0000 | 1.0000 | **0/52** |
| `dev` | System 2 (DeepSeek) | 4626.4 ms | 9341.9 ms | 0.3075 | 1.0000 | 0.0005 | 0.0187 | 1.0000 | 1.0000 | **0/52** |
| `golden` | System 1 (Jev) | 201.1 ms | 242.8 ms | **0.0000** | 1.0000 | 0.0029 | 0.0384 | 1.0000 | 1.0000 | **0/25** |
| `golden` | System 2 (DeepSeek) | 4304.7 ms | 9318.1 ms | 0.2887 | 1.0000 | 0.0005 | 0.0198 | 1.0000 | 1.0000 | **0/25** |

Takeaway: DeepSeek keeps a small calibration edge (golden Brier `0.0005` vs. `0.0029`) with equal F1/accuracy, but Jev is ~21× faster (`~0.20 s` vs. `~4.30 s` p50), costs `0` vs. `~0.29 EUR / 100 decisions`, and sits behind a deterministic fail-closed fallback — so Jev is the System 1 gate and DeepSeek remains System 2 for generative synthesis.

### Chaos Harness (`6/6 PASS`)

`uv run chaos` injects six real failure modes and emits `data/outputs/chaos_report.json` (`passed=6`, `failed=0`, `all_passed=true`):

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

All captures above and below come from the running app in `APP_MODE=replay` on the tracked S1–S5 traces, rendered by `Next.js + MapLibre GL JS + Deck.gl` with the live FastAPI backend (`data/contracts` built lazily, real `PyMuPDF` page PNGs, real OR-Tools forks). No mock screenshots.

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

# 6. Validate all 101 dbt data contracts
(cd dbt_project && uv run dbt test --profiles-dir .)

# 7. Run the canonical Poteto verification gate (ruff, format, mypy, proven-red eval test, pytest, web contracts)
make verify
```

### Run the Replay UI (API + 2.5D War-Room)

```bash
# Terminal A — FastAPI SSE backend (Replay mode, snapshot feeds, deterministic gates)
APP_MODE=replay EXTERNAL_FEEDS_MODE=snapshot DECISION_ENGINE=deterministic \
  uv run uvicorn control_tower.api.main:app --host 127.0.0.1 --port 8000

# Terminal B — Next.js 15 frontend
cd web
npm ci
NEXT_PUBLIC_API_URL=http://localhost:8000 npm run build
NEXT_PUBLIC_API_URL=http://localhost:8000 npm run start -- -H 127.0.0.1 -p 3000
```

Open `http://localhost:3000`:
1. **Operations → Inject** runs S1 (`Cartagena 72 h outage + Mediterranean storm`) and streams the closed-loop pipeline.
2. Scrub **`T+0 → T+72 h`** and switch `Sin Acción / v1 / fork-1 / fork-2`.
3. **Evidence** shows rendered contract PDF pages with verified bbox highlights vs. `erp.orders`.
4. **Pareto** shows the 3-axis frontier; click **Apply fork** on Force Majeure clause 11.3 to create a counterfactual branch.
5. **Commit** shows the Git-style SQL diff + Legal Dispatch Packet and `interrupt()` approval gate.
6. **Forensics** shows Medallion lineage, Delta `v0..v2`, quarantine records, 5-feed provenance, ablation charts and Chaos matrix.

### Re-run evals, Chaos and the gate

```bash
# Enforce docs/08 thresholds on dev (30 incidents) + Chaos report
uv run chaos
uv run gate --eval-report data/evals/eval_dev.json --chaos-report data/outputs/chaos_report.json

# Single-shot frozen benchmark (run once; never tune on golden)
uv run eval --split dev
uv run eval --split golden
uv run eval --split dev --ablation decision-engine

# Proven-red CI regressions (contradiction bypass + ADR/capacity relaxation + fake waiver ROI)
uv run pytest -q tests/evals/test_gate_proven_red.py

# Frontend Playwright smoke suite (Operations Theatre + Forensics Workbench, mocked API fixtures)
cd web && npx playwright install chromium && npm run test:e2e
```

### Local Plugin Kit (D25)

```bash
uv run plugins list                 # discover entry-point plugins + enabled flag (ENABLED_PLUGINS)
uv run plugins validate             # validate metadata + Pydantic config for all plugins
ENABLED_PLUGINS=csv_topology_import uv run plugins list
PLUGIN_WEBHOOK_EVENTS_CONFIG='{"max_events_per_batch": 25}' uv run plugins validate
```

Bundled local plugins: `csv_topology_import` (external CSV topology), `webhook_events` (typed proof-verified event batches), `pdf_folder_watcher` (new/modified PDFs and addendums), `mock_erp_odata` (typed ERP reads + HITL write proposals, never applied). No remote code execution or sandboxing: plugins are versioned packages loaded via the `control_tower.plugins` entry-point group.

> `uv run eval` logs to MLflow 3 at `MLFLOW_TRACKING_URI` (`http://localhost:5000`). Add `--no-mlflow` for offline CI runs. Live LLM/Typesafe modes require provider keys in `.env`; Replay and CI never require them.

---

## Repository layout

```text
src/control_tower/
  domain/          # Pure Python + OR-Tools: 72 h MILP, Pareto, dual shadow prices/IIS, Force Majeure, verifier
  db/              # Postgres 16 + pgvector pool, migrations, idempotent ERP seeder, execution ledger
  synthetic/       # Iberian 2-echelon network, seeded generator (45 incidents + GT), ReportLab PDFs + bbox manifest
  external/        # 5 zero-key public feeds (MITECO, Open-Meteo, OSRM, DGT, REData) + SHA-256 snapshot fallback
  lakehouse/       # deltalake v0..v2 writer/Time-Travel, dirty injector, ingest orchestrator, health/quarantine
  rag/             # PyMuPDF clause chunker (bbox + page PNG), embeddings, hybrid BM25 + pgvector RRF
  graph/           # LangGraph closed loop, state, PostgresSaver forking, DecisionEngine (Jev/LLM/deterministic), nodes
  api/             # FastAPI SSE, Replay engine (live OR-Tools forks), contracts PNG/bbox, lakehouse endpoints, security
  plugins/         # Local trusted PluginProtocol, entry-point registry, CLI + 4 core plugins (D25)
  evals/           # MLflow 3 eval runner (10 metrics), Jev vs DeepSeek ablation, Chaos harness, gate
  config.py        # Pydantic Settings (Replay/Live, feeds, DB, MLflow, CORS, rate limits, ENABLED_PLUGINS)
  doctor.py        # `make doctor` infrastructure smoke-check
dbt_project/       # dbt-duckdb staging → silver + quarantine → gold models and 101 data tests
data/
  external/snapshots/  # Versioned SHA-256 fallback snapshots (committed)
  replays/             # Recorded S1–S5 normalized SSE traces (committed)
  raw/delta/duckdb/evals/outputs/contracts/cache  # Generated runtime artifacts (gitignored)
docs/              # Spec, ADRs D1–D26, build plan, eval design, demo script, v2 roadmap, assets, Kanvas snapshot
scripts/verify.sh  # Canonical Poteto verification gate (`make verify`)
web/               # Next.js 15 Technical-Brutalist Obsidian frontend + contract & Playwright tests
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

1. **Runtime artifacts are gitignored.** A clean clone has committed snapshots (`data/external/snapshots/`) and Replay traces (`data/replays/`), but not `data/delta`, `data/contracts`, `data/evals`, `data/outputs` or `data/control_tower.duckdb`. Run `make seed && make pipeline` (and `uv run chaos` / `uv run eval --split dev` for workbench artifacts). Contract PDFs are generated lazily by the API on first run, or via `python -m control_tower.synthetic.pdf_factory`.
2. **The `web` Compose service is a health stub, not the Next.js app.** `docker compose up` starts Postgres + MLflow (`postgres`, `mlflow`) as backing services; the `web` container only runs `docker/web_stub.mjs` for liveness. Use the local `npm run build && npm run start` commands above for the full 2.5D UI.
3. **`docker compose up -d postgres mlflow` must be healthy before `make doctor`.** `make doctor` checks toolchain, PostgreSQL reachability, `pgvector`, required `erp.*`/`rag.*` tables, MLflow 3 `/health` and a Delta write probe.
4. **`golden` is a frozen benchmark, not a tuning set.** Never tune prompts, retrieval settings or optimizer parameters against `golden`; CI and `make verify` gate on `dev` only. Timing metrics (`cost_and_latency`) are wall-clock-sensitive: the frozen runs ran on an isolated host (browser paused); CPU-heavy builds or headless browsers during an eval can fail only the latency threshold.
5. **Golden waiver coverage is vacuous.** Held-out incidents `INC-F5-07..09` yielded 0 `UnlockMove` proposals, so golden `waiver_arbitrage_precision_and_roi = 100%` has a zero denominator. Waiver/Force Majeure ROI evidence comes from the `4/4` solver-verified `dev` proposals and `CH-06`; a future benchmark revision should include a cost-positive golden waiver case.
6. **System 1 vs. System 2 trade-off is deliberate.** DeepSeek has slightly better calibration (Brier/ECE) but costs ~21× latency and ~`0.29 EUR / 100` decisions; Jev is the default System 1 gate with deterministic fail-closed fallback. Set `LLM_API_KEY`/`TYPESAFE_API_KEY` only in `.env` (never commit); `APP_MODE=live` additionally requires `X-Admin-Key` and strong secrets (default placeholders are rejected).
7. **CORS and `NEXT_PUBLIC_API_URL` are explicit.** The API allows `http://localhost:3000` and `http://127.0.0.1:3000` by default; if you serve the frontend elsewhere, set `CORS_ALLOWED_ORIGINS` on the API and rebuild/start Next with matching `NEXT_PUBLIC_API_URL` (it is baked at build time). The API rate-limits requests (`RATE_LIMIT_REQUESTS_PER_MINUTE`, default 120/min).
8. **Sandboxed `node_modules` symlinks break Turbopack.** Do not symlink `web/node_modules` from another checkout: Turbopack rejects symlinks pointing outside the project root (`Symlink node_modules is invalid`). Run `npm ci` inside `web/`. On memory-constrained hosts prefer `next dev` or ensure enough RAM for the webpack production build.
9. **Re-running `make seed` does not erase audit history.** `erp.execution_ledger` and LangGraph checkpoints are append-only; `erp_executor` is idempotent via `idempotency_key`, so duplicate approvals never double-mutate ERP rows. Each UI run uses a fresh `thread_id`.
10. **Synthetic-vs-real data boundary.** Never add real company names, logos, tariffs or confidential figures; external data may only come from the five zero-key public feeds, always with SHA-256 snapshot fallbacks so CI and Replay stay deterministic. Recorded traces are replay-only; `APP_MODE=live` recomputes live and requires an admin key.
