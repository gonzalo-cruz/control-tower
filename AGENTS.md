# AGENTS.md — control-tower

Project-local operational rules for AI agents. Global defaults live in `~/.agents/AGENTS.md`; this file defines domain context, commands, and non-negotiables for **Iberian Supply Chain Disruption Control Tower (v2.0)**.

## What this is

A closed-loop neuro-symbolic operations control tower for simulated B2B industrial/petrochemical supply chain disruptions across the Iberian Peninsula, built on four pillars:
1. **Event-Driven Medallion Lakehouse:** `deltalake` (delta-rs, real `_delta_log` with `v0 -> v1 -> v2` Time Travel) + `DuckDB` + `dbt-duckdb` (Bronze -> Silver + Quarantine + Counterfactual Impact -> Gold dependency graph), ingesting synthetic ERP/multi-doc PDF data and **5 real zero-key public Iberian feeds** (MITECO fuel prices, Open-Meteo weather/marine, OSRM road geometry, DGT DATEX II traffic XML, **REData `apidatos.ree.es` live grid carbon intensity & electricity prices**) with deterministic SHA-256 cached snapshot fallbacks.
2. **Closed-Loop Neuro-Symbolic Core (`domain/` + `LangGraph`):** pure deterministic `domain/` package (import-tested against LLM/HTTP/DB leakage) running a **Time-Expanded Multi-Period MILP** (`OR-Tools`, `T+0..T+72h` in 6 h buckets: inventory depletion, VIP factory stoppage cliffs, ADR Class 3 hazmat segregation, rail min-lots, 3-axis Pareto `Cost EUR x Delay h x Scope 3 tCO2e`) + **Dual Shadow Prices / IIS extractor** that feeds back into a **`waiver_arbitrage` loop** (discovering exact-ROI contractual rail waivers & telemetry-verified Force Majeure escape hatches). Orchestrated by `LangGraph` (`PostgresSaver`), parallel SQL Impact + bbox-grounded Contracts RAG (System 2 LLM), `TypeSafe Jev` System One calibrated decision gates behind `DecisionEngine` (with LLM/deterministic fallback), independent verifier, dual dry-run artifact (**Git-style Postgres SQL diff + Auto-Drafted Legal Notice Packet**), `interrupt()` HITL, multi-branch checkpoint-fork Time-Travel (`v1 -> fork-1 -> fork-2`), and idempotent ACID ERP writes (`idempotency_key`).
3. **AgentOps & Chaos:** `MLflow 3` tracing + deterministic Labels-from-Source evaluation (30 `dev` / 15 `golden`, 10 metrics incl. waiver arbitrage ROI & PDF bbox validity + System 1 Jev vs System 2 DeepSeek ablation) + 6-scenario Chaos Harness + Poteto `scripts/verify.sh` & proven-red CI gate.
4. **2.5D Geospatial War-Room UI:** `FastAPI` SSE backend (Replay default with live `OR-Tools` + `sensitivity/waiver` Time-Travel in `<300 ms`; Live mode behind `X-Admin-Key`; `PyMuPDF` contract page PNG + bbox endpoint) + Technical-Brutalist Obsidian `Next.js 15` frontend (**`MapLibre GL JS + Deck.gl`** 2.5D WebGL Iberian Theatre with `TripsLayer`/`ArcLayer`/`ColumnLayer` + `T+0..T+72h` Cascade Scrubber + Ghost-vs-Fork Spatial Diff, interactive 3-axis Pareto SVG, split-screen highlighted PDF bbox vs ERP SQL, expandable `React Flow` branch tree, and Delta `_delta_log` / MLflow / Chaos workbench).

Read `docs/01-project-spec.md` for architecture, `docs/03-decisions.md` for rationale (D1–D19), `docs/07-build-plan.md` for execution phases and gates, `docs/08-evaluation-design.md` for evals/chaos, and `docs/09-demo-script.md` for the 90 s demo. Live task state, worker tiers, and dependencies live exclusively in `kanvas.json` (follow `.agents/skills/kanvas/SKILL.md`).

## Non-negotiable rules

1. **Synthetic business entities + public real telemetry only.** Zero real company data, logos, tariffs, or confidential figures (explicitly no real Repsol data or branding). Real external data comes strictly from zero-key public Spanish/EU APIs (MITECO, Open-Meteo, OSRM, DGT DATEX II, REData `apidatos.ree.es`) with SHA-256 cached snapshot fallbacks so CI, evals, and Replay remain 100% deterministic.
2. **LLMs do not do optimization or legal-threshold math (Poteto boundary).** All multi-period scheduling, ADR segregation, Scope 3 carbon math, dual shadow prices/IIS, Force Majeure threshold evaluation, and Unlock Move ROI verification live in pure deterministic `src/control_tower/domain/` (tested against LLM/LangGraph/HTTP/DB imports) + `OR-Tools` MILP and pass `domain/verifier.py`.
3. **Zero re-computation on Time-Travel & Unlock Forks.** Forking via `PostgresSaver` checkpoint at `evidence_join` must invoke `impact_sql_agent` and `contracts_rag_agent` 0 times across `fork-1`, `fork-2`, etc.
4. **Idempotent ERP writes only.** Never mutate `erp.*` without an ACID `erp.execution_ledger` (`idempotency_key`, `diff_sha256`, `legal_notice_sha256`) guard and prior `interrupt()` approval.
5. **Evaluation discipline.** Never tune on `golden` (15 incidents, run once in F5); CI gates run on `dev` (30 incidents) and must be proven-red tested.
6. **Poteto verification gate.** Constraints live in code, ruff banned APIs, mypy types, architecture boundary tests, and `scripts/verify.sh` (`make verify`) — never in prose alone.
7. **E2E-first testing policy (anti-test-bloat).** Prefer **2–6 concise E2E / public-boundary contract tests** per task over dozens of mocked unit tests.
   - **Unit tests** are reserved strictly for pure deterministic invariants in `src/control_tower/domain/` (MILP flow balance, ADR segregation, stoppage cliffs, IIS/shadow prices, Force Majeure thresholds), SQL AST injection guards, and real regressions.
   - **Never** write hundreds of lines of mock-heavy unit tests for config, CLI wrappers, HTTP clients, LangGraph glue, or FastAPI routes — test them via real end-to-end flows (`make seed && make pipeline`, Postgres/DuckDB integration, S1–S5 graph runs, FastAPI TestClient SSE/Replay).
   - Reviewers must **not** request trivial unit-test padding; flag only missing E2E/contract coverage or broken invariants.
8. **Never commit secrets or `.env`.** Never auto-approve Kanvas proposals or mark Kanvas tasks `done`.

## Stack

Python 3.12 · `uv` · `deltalake` · `DuckDB` · `dbt-duckdb` · `PostgreSQL 16 + pgvector` · `psycopg` (v3) · `LangGraph` + `langgraph-checkpoint-postgres` · `OR-Tools` · `PyMuPDF` + `ReportLab` · `MLflow 3` · `FastAPI` (SSE) · `Next.js 15` + `React` + `Tailwind` + `MapLibre GL JS` + `Deck.gl` + `React Flow` · `Docker Compose`.

## Commands (once scaffolded in F0)

```bash
uv sync                                     # install Python deps
make verify                                 # canonical Poteto gate (scripts/verify.sh)
uv run pytest                               # run test suite
uv run ruff check .                         # lint + banned APIs
uv run ruff format --check .                # format check
uv run mypy src/                            # strict type check
docker compose up -d postgres mlflow        # start local backing services
make seed && make pipeline                  # generate synthetic data + Bronze->Silver->Gold (v0..v2)
(cd dbt_project && uv run dbt test)         # validate Silver/Gold data contracts
uv run eval --split dev                     # run 30-incident dev eval + MLflow traces
uv run eval --split dev --ablation decision-engine  # System 1 (Jev) vs System 2 (DeepSeek)
uv run chaos                                # run 6-scenario Chaos Harness
uv run uvicorn control_tower.api.main:app --reload
(cd web && npm run lint && npm run build)   # frontend checks
```

## Layout

`src/control_tower/{domain,db,synthetic,external,lakehouse,rag,graph,api,evals}` · `scripts/verify.sh` · `dbt_project/` · `web/` · `data/{raw,delta,external/snapshots,replays}` (`raw` & `delta` gitignored; `external/snapshots` & `replays` versioned) · `docs/` · `tests/{unit,graph,integration,evals}` · `.github/workflows/`.

## Env vars (names only — never values)

`DATABASE_URL` · `POSTGRES_USER` · `POSTGRES_PASSWORD` · `POSTGRES_DB` · `DELTA_ROOT` · `MLFLOW_TRACKING_URI` · `LLM_PROVIDER` · `LLM_BASE_URL` · `LLM_MODEL` · `LLM_API_KEY` · `DECISION_ENGINE` (`jev` | `llm` | `deterministic`) · `TYPESAFE_API_KEY` · `EXTERNAL_FEEDS_MODE` (`live` | `snapshot`) · `APP_MODE` (`replay` | `live`) · `ADMIN_API_KEY` · `NEXT_PUBLIC_API_URL`

## Conventions

- Follow `~/.agents/AGENTS.md`: type hints, Google-style docstrings, 88-char lines, `pathlib.Path`, Pydantic/TypedDict contracts, no mutable defaults, no bare `except`, `logging` over `print()`.
- Keep `src/control_tower/domain/` 100% pure Python + `OR-Tools` (no LLM, LangGraph, DB, or network imports).
- Keep LangGraph state strictly JSON/msgpack-serializable (no DB pools or HTTP clients in state).
- Every LLM output must validate against a Pydantic schema; every PDF citation must carry `(pdf_id, page_number, clause_id, bbox, verbatim_quote)` verified against `PyMuPDF` extracted text and coordinates.
- Frontend must honor `~/.agents/skills/frontend-design-taste/SKILL.md` (Technical-Brutalist Obsidian mode, visible 1px grid rules, tabular numerals, scale jumps, zero generic SaaS cards or purple gradients).
- Document architectural decisions in `docs/03-decisions.md` before changing contracts.
