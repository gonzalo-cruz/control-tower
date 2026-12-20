# 03 — Architecture & Design Decisions

Append-only log of engineering decisions. Each entry records what was decided, why, what was rejected, and what would trigger revisiting it. Earlier entries refined by v2.0 (2026-12-19) carry explicit forward pointers to `D16`–`D19`.

---

### D1 — Full-Scope Budget with Mandatory Early Vertical Slice *(Worker routing updated by D19)*
- **Decision:** Target full-scope across `F0`–`F6` with an end-to-end executable vertical slice locked at the end of Phase 2 before building the UI.
- **Why:** Dropping any of the 4 pillars weakens either the Databricks angle (Medallion Delta + MLflow) or the industrial FDE angle (closed-loop MILP + HITL + live 2.5D demo). Building the vertical slice first prevents late integration rework.
- **Rejected:** Scope-cut demo-only build (weakens eval/chaos depth) or UI-first build (high rework risk).
- **Revisit if:** Exam load reduces human Gate bandwidth sharply; in that case, shrink `dev` eval to 20 incidents while preserving S1–S5, Unlock Moves, and all 6 Chaos checks.

### D2 — Medallion Lakehouse via `deltalake` (delta-rs) + `DuckDB` + `dbt-duckdb`
- **Decision:** Store Bronze/Silver/Gold/Quarantine as real Delta Lake tables (`_delta_log` JSON transaction logs + Parquet) written via `deltalake` (Rust-backed) and transformed/tested via `dbt-duckdb` over `DuckDB`, with explicit multi-version commits (`v0`, `v1`, `v2`) inspected via Delta `VERSION AS OF`.
- **Why:** Delivers authentic Delta Lake semantics (ACID versions, schema evolution, Time-Travel inspection) with zero JVM/Spark overhead in local Docker, CI, and PaaS deploy. Directly speaks Databricks' engineering language.
- **Rejected:** Local PySpark (4–6 GB RAM overhead, slow CI cold starts); Postgres-only + dbt (loses Delta Lake protocol credibility).
- **Revisit if:** `dbt-duckdb` Delta write adapter hits version incompatibility with `deltalake`; fallback is `dbt-duckdb` reading Delta via `delta_scan` + `deltalake` Python writer in `lakehouse/ingest.py`.

### D3 — OLTP / OLAP Separation: PostgreSQL 16 + `pgvector` for ERP, Checkpointer, and Forensic RAG
- **Decision:** Use a single `PostgreSQL 16 + pgvector` container for three stateful workloads: operational `erp.*` tables, LangGraph `PostgresSaver` checkpoints, and `rag.contract_chunks` (hybrid `tsvector` BM25 + `pgvector` cosine RRF + `PyMuPDF` normalized `bbox_json` coordinates).
- **Why:** Mirrors real enterprise FDE architectures (OLTP ERP <-> Analytical Lakehouse) while avoiding a 4th stateful database container. Hybrid SQL + vector retrieval in Postgres is fast, transactional, and easy to deploy on Render/Neon.
- **Rejected:** Separate vector DB container (unnecessary ops complexity for ~15–25 contract PDFs).
- **Revisit if:** Corpus exceeds 100k chunks (out of scope).

### D4 — DeepSeek (`deepseek-chat`) via OpenAI-Compatible Adapter
- **Decision:** Default LLM provider is `deepseek-chat` via a thin OpenAI-compatible wrapper configured solely by `LLM_PROVIDER`, `LLM_BASE_URL`, `LLM_MODEL`, `LLM_API_KEY`.
- **Why:** Proven <5 EUR total cost for full development and 45-incident evaluation, while allowing a 1-env-var swap to `gpt-4.1-mini`, Claude, VPC vLLM, or Databricks Foundation Model APIs.
- **Rejected:** Hardcoding OpenAI/Anthropic SDKs directly inside graph nodes.
- **Revisit if:** Tool-calling or JSON schema adherence drops below 92% on `dev`; switch to `gpt-4.1-mini` for live/replay trace generation.

### D5 — Deterministic Google OR-Tools MILP Optimizer *(Expanded by D16 & D17)*
- **Decision:** Use `ortools` (`pywraplp` CBC/HIGHS or CP-SAT) as a strictly deterministic engine inside pure `src/control_tower/domain/`. Originally scoped as single-period 3-plan routing; expanded in `D16` to a Time-Expanded Multi-Period MILP (`T+0..T+72h`) with ADR segregation, stoppage cliffs, Scope 3 `tCO2e`, and 3-axis Pareto frontier, and in `D17` with Dual Shadow Prices / IIS sensitivity extraction.
- **Why:** LLMs hallucinate numerical flow balances and silently violate capacity, temporal stock, ADR, and minimum-lot constraints. Separating semantic extraction (LLM) from mathematical optimization (MILP) is the core architectural thesis.
- **Rejected:** LLM-generated rerouting plans; `SciPy linprog` (clunkier binary route/cliff/min-lot modeling).
- **Revisit if:** Multi-period solve latency exceeds 200 ms per incident (unlikely for 8 nodes / 18 customers / 4 SKUs / 12 buckets; switch solver backend between CBC/HIGHS/CP-SAT if needed).

### D6 — True LangGraph Time-Travel via Checkpoint Forking
- **Decision:** Implement operator Time-Travel and one-click Unlock Move counterfactuals by locating the `PostgresSaver` checkpoint written by `evidence_join`, calling `aupdate_state(..., as_node="evidence_join")`, and resuming execution from `constraint_parser`.
- **Why:** Preserves immutable multi-branch history (`v1`, `fork-1`, `fork-2`), proves 0 re-calls to `impact_sql_agent` and `contracts_rag_agent` in MLflow traces, and demonstrates mastery of LangGraph internals rather than a superficial conditional loop.
- **Rejected:** Looping back from `hitl_approval` to `optimizer_node` via a plain conditional edge (overwrites linear trajectory and destroys branch audit lineage).
- **Revisit if:** Never — core differentiator.

### D7 — MLflow 3 Tracing & Evaluation as Sole AgentOps Stack
- **Decision:** Instrument all runs with `MLflow 3` (`mlflow.langchain.autolog()` + custom span attributes for EUR cost, tokens, latency, `branch_id`, and `unlock_roi_eur`). Do not add Langfuse, Prometheus, or Grafana.
- **Why:** Directly aligns with Databricks' Mosaic AI / MLflow 3 ecosystem and avoids duplicating the Langfuse/OpenTelemetry stack already demonstrated in `neuro-tumor-board`.
- **Rejected:** Adding Langfuse + Prometheus + Grafana (bloat and overlap with `neuro-tumor-board`).
- **Revisit if:** Never.

### D8 — Deterministic Labels-from-Source Ground Truth
- **Decision:** A single seeded synthetic generator produces ERP state, dirty Bronze dumps, multi-document ReportLab PDFs with injected contradictions/waivers/Force-Majeure clauses, and exact `ground_truth.json` (affected orders, VIPs, contradiction tuples, bbox anchors, reference optimal Pareto bounds, valid Unlock Moves).
- **Why:** Eliminates circular LLM-as-a-judge evaluation, enables exact mathematical assertions in CI, and ensures zero `dev`/`golden` leakage.
- **Rejected:** Hand-labeling or LLM-judged ground truth.
- **Revisit if:** Never.

### D9 — Hybrid Replay Deploy (Vercel + Render/Fly) with Live OR-Tools & Waiver Forks
- **Decision:** Deploy Next.js on Vercel and FastAPI + Postgres on Render/Fly with `APP_MODE=replay` by default. Recorded real LLM traces stream over SSE at zero API cost, while Time-Travel constraints and one-click Unlock Moves execute `constraint_parser` + multi-period `OR-Tools` + `sensitivity/waiver` + `dry_run_diff` live on the backend (`<300 ms`). Live LLM execution requires `X-Admin-Key`.
- **Why:** Gives recruiters a zero-friction, zero-cost, unbreakable public link where Time-Travel and Waiver Forks genuinely recompute 72 h schedules, 2.5D map flows, Pareto frontiers, and SQL diffs live, while keeping full live LLM demos one header away for interviews.
- **Rejected:** Public unauthenticated live LLM endpoint (abuse/cost risk); static frontend-only mock (cannot prove real OR-Tools recomputation).
- **Revisit if:** Free-tier Render cold starts hurt demo pacing; upgrade backend tier or switch to Fly.io always-on micro VM during outreach weeks.

### D10 — 100% Open-Lakehouse Portable (No Databricks Free Account Dependency)
- **Decision:** Build purely on Databricks open standards (`Delta Lake` `_delta_log` + `MLflow 3`) runnable locally via `docker compose up` and on standard PaaS, with no runtime dependency on an external Databricks workspace.
- **Why:** Free cloud workspaces pause, expire, or break public links; portable Delta tables + MLflow 3 prove architectural mastery without fragile external credentials.
- **Rejected:** Tying runtime to Databricks Free Edition.
- **Revisit if:** Specifically requested during an interview follow-up (Delta tables mount directly into a Databricks Volume / Unity Catalog as-is).

### D11 — Synthetic Iberian Business Entities + Real Public Telemetry (NDA-Safe)
- **Decision:** Model 5 realistic Iberian industrial coordinates (`Cartagena`, `Tarragona`, `Huelva`, `Puertollano`, `Bilbao`) plus 3 hubs (`Madrid`, `Valencia`, `Zaragoza`) using strictly fictional company names, SKUs, orders, and contracts, enriched with real public Spanish/EU operational telemetry (`D14`, `D16`). Zero real corporate data or branding.
- **Why:** Immediately resonates with Repsol AI and European industrial FDE teams while eliminating the "100% toy synthetic" critique and maintaining 100% NDA/IP compliance.
- **Rejected:** Generic US cities, purely synthetic straight-line distances, or referencing real corporate names/figures.
- **Revisit if:** Never.

### D12 — Industrial SCADA Dark UI (`Leaflet` + `React Flow`) *(Superseded by D18)*
- **Original Decision (2026-12-11):** Dark SCADA aesthetic with `Leaflet` (CartoDB Dark Matter) + `React Flow` + 3 Pareto cards + 4 tabs, rejecting `Deck.gl` under the mistaken assumption that it required Mapbox tokens.
- **Status:** **Superseded by `D18` (2026-12-19).** `MapLibre GL JS + Deck.gl` requires zero Mapbox tokens using free Carto Dark Matter GL vector tiles, delivers a 10x visual leap (2.5D tilted Iberia, animated `TripsLayer`, draining 3D inventory towers, Ghost-vs-Fork spatial diff), and replacing "3 identical cards" with an interactive 3-axis Pareto SVG + `PyMuPDF` bbox PDF inspector resolves a direct conflict with `frontend-design-taste`.

### D13 — Kanvas State vs. Docs Rationale Split
- **Decision:** `kanvas.json` is the single source of truth for task state, worker tiers, dependencies, and review notes; `docs/` is the single source of truth for architecture, decisions, and evaluation rationale. Gates live in the human-owned `Gates` group.
- **Why:** Prevents divergent plans and preserves the human review gate across parallel worker execution.
- **Rejected:** Tracking progress inside markdown tables alongside Kanvas.
- **Revisit if:** Never.

### D14 — Real Iberian Public Data Feeds with SHA-256 Bronze Snapshot Fallback *(Extended by D16 with 5th feed REData)*
- **Decision:** Ingest free, zero-API-key public Spanish/EU data sources into Bronze Delta via `src/control_tower/external/`:
  1. **MITECO (Carburantes Espana):** provincial Gasoleo A prices -> real `TRUCK` diesel EUR/km surcharge.
  2. **Open-Meteo (Weather + Marine):** live wind gusts, rain, and significant wave height at all 8 terminal/hub coordinates -> `SEA`/`TRUCK` closures/penalties AND Force Majeure trigger verification.
  3. **OSRM (OpenStreetMap):** real road distances (km), driving durations (h), and Spanish motorway GeoJSON polylines (`AP-7`, `A-3`, `A-4`, `A-2`, `AP-68`) for MILP and Deck.gl `TripsLayer`.
  4. **DGT (DATEX II XML, `nap.dgt.es`):** live Spanish highway traffic incidents/closures mapped geospatially to network corridors (including Nivel Negro/Rojo Force Majeure triggers), with malformed/unmappable XML records routed to `silver.quarantine_records`.
  5. **REData (`apidatos.ree.es`, added in D16):** live Iberian grid carbon intensity (`gCO2/kWh`) & real-time spot electricity price (`EUR/MWh`) grounding electric `RAIL` vs diesel `TRUCK` Scope 3 `tCO2e`.
  All 5 clients persist SHA-256-hashed fallback snapshots under `data/external/snapshots/` so CI, the 45 evaluation incidents, and Replay remain 100% deterministic AND Force Majeure notices carry verifiable telemetry proof hashes.
- **Why:** Makes public Spanish telemetry legally and mathematically causal inside optimization, carbon accounting, Force Majeure verification, and Chaos `CH-01`.
- **Rejected:** Live-only calls without cached fallback (flaky CI/demos); key-gated APIs like ESIOS (breaks zero-friction reproducibility).
- **Revisit if:** Any public endpoint URL or schema changes; snapshot fallback keeps CI/demos green while the adapter updates.

### D15 — System One Decision Model (`TypeSafe Jev`) Behind `DecisionEngine` Adapter
- **Decision:** Maintain a thin `DecisionEngine` protocol (`src/control_tower/graph/decision_engine.py`) with three interchangeable backends (`JevDecisionEngine` via `typesafe-sdk`, `LLMDecisionEngine` via DeepSeek, and `DeterministicDecisionEngine` for offline CI/Replay), used exclusively in two typed decision gates:
  1. `constraint_parser`: fast parallel `Choice` classification (`kind`, `target_id`) with calibrated confidence for Time-Travel NL constraints & Unlock actions.
  2. `verifier_guardrail`: parallel `Noul` (semantic contradiction confirmation), `Choice` (`AUTO_SAFE` / `HUMAN_REVIEW` / `CRITICAL_BLOCK`), and `Score` (1–10 operational risk) layered alongside pure deterministic physics checks.
  Benchmark **System 1 (Jev)** vs. **System 2 (DeepSeek)** on the same `dev`/`golden` gates in MLflow 3 (p95 latency, EUR cost, contradiction F1, Brier/ECE calibration).
- **Why:** Establishes a crisp 3-tier cognitive architecture (System 2 generative LLM + System 1 calibrated decision model + pure symbolic `domain/` MILP/IIS) at negligible cost while keeping a strict fallback so vendor downtime never breaks CI or Replay.
- **Rejected:** Hard-coding Jev without a fallback adapter; using Jev for generative SQL or legal drafting.
- **Revisit if:** `typesafe-sdk` API changes or drops reliability; `DECISION_ENGINE=llm` swaps cleanly via one env var.

### D16 — Time-Expanded Multi-Period MILP (`T+0..T+72h`), ADR Segregation & Live Scope 3 via REData
- **Decision:** Upgrade the mathematical core (`src/control_tower/domain/solver.py`) from single-period static rerouting to a **Time-Expanded Multi-Period Multi-Commodity MILP** (`t in {0, 6, 12, ..., 72} h`, 12 buckets) incorporating:
  1. Temporal inventory conservation across terminals and hubs (capturing dynamic buffer depletion).
  2. Non-linear step-function **factory line-stoppage / furnace-restart cliffs** (e.g., `+85,000 EUR` if VIP stockout exceeds 24–36 h).
  3. **ADR Class 3 hazmat segregation** (`SOLV-IND-90` cannot share consignments with food-grade `PP-HOMO-25`).
  4. Binary rail minimum-lot constraints & modal transit lead times.
  5. **3-Axis Pareto Frontier (`Cost EUR x SLA Delay h x Scope 3 tCO2e`)** grounded in MITECO diesel + **REData (`apidatos.ree.es`) live Spanish grid `gCO2/kWh`** (zero API key, cached snapshot fallback).
- **Why:** Transforms the problem from a toy transport LP into a realistic industrial disruption cascade while staying tiny enough (~2.5k–4k variables) for `OR-Tools` to solve to global optimality in `<150 ms` — preserving the `<300 ms` live Time-Travel guarantee in Replay mode.
- **Rejected:** Single-period static routing (too simplistic for FDE/OR scrutiny); full continuous-time VRP (unnecessary solver latency).
- **Revisit if:** Multi-period solve time approaches 250 ms on constrained PaaS CPUs; coarsen time buckets from 6 h to 12 h only if needed.

### D17 — Closed-Loop Neuro-Symbolic Arbitrage: Dual Shadow Prices / IIS -> Legal Waivers & Telemetry-Verified Force Majeure
- **Decision:** Add a deterministic `domain/sensitivity.py` + `domain/force_majeure.py` layer and a `waiver_arbitrage_node` directly after `optimizer_node`:
  1. Extract binding constraints (`shadow_price_eur_per_unit`) on feasible plans or the **Irreducible Inconsistent Subsystem (IIS)** via elastic slack relaxation on `INFEASIBLE` plans.
  2. Query `rag.contract_chunks` specifically for legal escape hatches (paid rail min-lot waivers, spot charters, Force Majeure clauses) targeting those exact mathematical bottlenecks.
  3. Deterministically re-solve each candidate relaxation via `domain/solver.py` (charging the exact contractual fee) to emit ranked **`UnlockMove` proposals with mathematically proven net EUR ROI**.
  4. Pair the Git-style SQL Dry-Run Diff with an **Auto-Drafted Legal Dispatch Packet** embedding verbatim PDF clause quotes + the **SHA-256 hash of raw DGT / Open-Meteo telemetry** proving Force Majeure eligibility.
- **Why:** Closes the loop bidirectionally (`SQL/RAG -> MILP -> Shadow Prices/IIS -> Legal Waiver RAG -> Counterfactual MILP Fork -> Atomic ERP + Legal Execution`). Almost no portfolio project demonstrates optimization guiding targeted legal retrieval with solver-proven financial ROI.
- **Rejected:** One-way `LLM -> Solver` pipeline that merely reports `INFEASIBLE` or stops at baseline routing.
- **Revisit if:** Waiver counterfactual re-solves exceed budget latency; cap automated arbitrage re-solves to top-3 binding bottlenecks (`<3 x 80 ms` total, cached per branch).

### D18 — 2.5D WebGL Iberian Theatre (`MapLibre GL JS + Deck.gl`), PyMuPDF BBox Forensics & Technical-Brutalist UI
- **Decision:** Supersede `D12` with a unified high-craft visual architecture following `~/.agents/skills/frontend-design-taste/SKILL.md` (**Technical / Functional** mode with brutalist-precision structural rules):
  1. **Zero-Token 2.5D WebGL Map:** `maplibre-gl` + `@deck.gl/mapbox` (`MapboxOverlay`) over free Carto Dark Matter GL vector tiles (`pitch: 46 deg`), rendering `TripsLayer` (animated OSRM freight convoys), `ArcLayer` (3D coastal SEA cabotage fracturing on storms), `ColumnLayer` (extruded 3D inventory towers draining across the `T+0..T+72h` Cascade Scrubber), DGT incident pins, and **Ghost `v1` vs Live `fork-N` Spatial Diff**.
  2. **Zero Generic SaaS Cards:** Replace "3 Pareto cards" with an **Interactive 3-Axis Pareto Frontier SVG Plot (`Cost EUR x Delay h x tCO2e`)** whose hover/click morphs the 2.5D map and SQL diff live, plus an oversized **Financial Bleed HUD** (scale-jump typography, `tabular-nums`, `#07090D / #0D1117` obsidian grid with 1 px rules).
  3. **Forensic PDF Bounding-Box Split:** Record normalized `PyMuPDF` `bbox_json` coordinates during ingestion (`F2-01`) and serve crisp page PNGs from `GET /contracts/{pdf_id}/page/{n}` so clicking any contradiction highlights the exact clause inside the rendered PDF beside the live Postgres ERP row (zero heavy PDF.js worker stack).
  4. **Two Unified Surfaces:** Operations Theatre (62%/38% split keeping the 2.5D map always live, compact execution rail expandable to full React Flow Branch Tree) + Lakehouse & AgentOps Forensics Workbench (Delta `_delta_log` `v0..v2` Time-Travel diff, Quarantine Counterfactual Impact, 5-feed monitors, Jev vs DeepSeek ablation, Chaos 6/6).
- **Why:** Creates an unmistakable 3-second visual hook comparable to Palantir Foundry / SpaceX Flight Control while remaining 100% free (zero Mapbox keys), lightweight, and faithful to personal design taste.
- **Rejected:** Flat 2D Leaflet polylines; 3 identical feature cards; client-side PDF.js bundle bloat; Mapbox paid tiles.
- **Revisit if:** Headless WebGL fails on low-end GPUs in automated Playwright tests; provide a graceful 2D MapLibre fallback layer toggle for CI screenshot testing without degrading browser WebGL UX.

### D19 — Poteto Pure `domain/` Boundary Standard & Kanvas Worker Tiers
- **Decision:** Enforce the Poteto standard from `F0-01`: canonical `scripts/verify.sh` (`make verify`) running ruff (incl. banned API rules), format check, mypy, `tests/unit/test_architecture_boundaries.py` (verifying `src/control_tower/domain/` imports zero LLM, LangGraph, DB, or HTTP libraries), and core tests before every Kanvas review. Route all 45 non-Gate Kanvas tasks explicitly: `worker:tier1` (32 standard backend/data/eval tasks -> DeepSeek V4.1 Flash), `worker:tier2` (8 high-complexity domain/graph & UI state/integration tasks: `F2-02`, `F2-07`, `F2-08`, `F2-10`, `F4-05`, `F4-07`, `F4-09`, `F4-10` -> Gemini Helium high), and `Designer` profile in `Design [UI]` (5 visual/iterative UI tasks without `worker:tier*`: `F4-03`, `F4-04`, `F4-06`, `F4-08`, `F5-04` -> Gemini Neon high), keeping `Gates` (`GT-01`..`GT-07`) human-owned and untiered.
- **Why:** Aligns `control-tower` with `~/.agents/AGENTS.md`, `kanvas-dispatch.json`, and `neuro-tumor-board`, ensuring reviewers never waste context on lint/typing/boundary regressions and complex geometry/optimization/WebGL cards automatically get `tier2` reasoning.
- **Rejected:** Prose-only architectural rules; untiered Kanvas cards relying on generic `Design` profile routing (`deepseek-v4.1-flash`).
- **Revisit if:** Any `tier1` card fails twice; the dispatcher automatically escalates to `worker:tier3`.

### D20 — API Security Hardening (Strict CORS, Rate Limiting, Secret Scan) & Playwright Smoke E2E
- **Decision:** Close Gate 5 security and frontend smoke gaps without adding runtime dependencies:
  1. **Strict CORS:** `Settings` validates `CORS_ALLOWED_ORIGINS` as explicit `http(s)://host[:port]` origins (wildcards, credentials, paths and queries rejected); FastAPI mounts explicit methods/headers, `allow_credentials=False`, and exposes only PDF forensic/rate-limit response headers.
  2. **Rate limiting:** dependency-free ASGI `RateLimitMiddleware` with a thread-safe per-client sliding window (`RATE_LIMIT_REQUESTS_PER_MINUTE`, default `120`) returning HTTP `429` + `Retry-After`/`X-RateLimit-*`; `OPTIONS` preflight is not charged and `X-Forwarded-For` is never trusted for bypass.
  3. **Guardrail tests:** `tests/unit/test_security_audit.py` covers CORS, rate limiting, constant-time `X-Admin-Key` behavior and a tracked-file secret scan (including a non-vacuous scanner self-test); `test_impact_sql_sql_guard.py` expands SQL injection/exfiltration payload coverage; `impact_sql.py` blocks `load_extension` and `write_*` functions.
  4. **Playwright smoke suite:** `web/e2e/smoke.spec.ts` mocks typed API fixtures and asserts the Operations Theatre (normal + deterministic `?fallback=1` / `NEXT_PUBLIC_MAP_FALLBACK=1` schematic CI fallback) and every Forensics Workbench panel, run by the `e2e-smoke` CI job.
- **Why:** Zero critical findings and green smoke tests on both surfaces while keeping Replay zero-key, CI deterministic, and the runtime stack unchanged.
- **Rejected:** `allow_origins=["*"]`, Redis/Celery rate-limit infrastructure for a single-worker demo, and committed/network-dependent E2E fixtures.
- **Revisit if:** Live mode is deployed across multiple workers behind a proxy; move the sliding window to a shared store and derive client identity from trusted proxy configuration.
