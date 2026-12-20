# Iberian Supply Chain Disruption Control Tower (v2.0)

> **Status:** Active build — **Phase 0 (Gate 0), Phase 1 (Medallion Lakehouse · Gate 1) & Phase 2 (Closed-Loop Neuro-Symbolic Core · Gate 2) complete**, Phase 3 (AgentOps, MLflow 3 & Chaos) starting. Full hero README with 2.5D demo captures, frozen `golden` scorecard, and live Replay URL ships in `F6-02`.

> *"Live Iberian telemetry triggers a 72-hour cascade; LLMs audit multi-document contracts; a multi-period MILP exposes binding bottlenecks and unlocks legal waivers with solver-proven ROI; the operator scrubs the counterfactual on a 2.5D map of Spain and approves an atomic SQL diff + legal notice before touching the ERP."*

---

## Architecture (Four Pillars)

1. **Event-Driven Medallion Lakehouse (`deltalake` + `DuckDB` + `dbt-duckdb`) — *Verified in Phase 1*:**
   - Real `_delta_log` versioning (`v0 -> v1 -> v2` Time Travel across 10 Bronze tables), `silver.quarantine_records` (`100%` injected corruption & malformed XML capture with counterfactual impact accounting), and `gold` dependency/exposure graph validated by `101/101` dbt tests.
   - 100% synthetic B2B industrial entities (zero real corporate data or branding) enriched with **5 zero-key public Spanish/EU feeds** (MITECO provincial diesel, Open-Meteo weather/marine, OSRM motorway geometry, DGT DATEX II traffic XML, and REData `apidatos.ree.es` live grid `gCO2/kWh` & spot electricity) backed by SHA-256 cached snapshots for deterministic CI and Replay.
2. **Closed-Loop Neuro-Symbolic Core (`domain/` + `OR-Tools` + `LangGraph`) — *Verified in Phase 2*:**
   - Pure deterministic `src/control_tower/domain/` package (import-tested in CI against LLM/LangGraph/DB/HTTP leakage) running a **Time-Expanded Multi-Period MILP (`T+0..T+72 h`, 6 h buckets)** with VIP factory stoppage cliffs, ADR Class 3 hazmat segregation, binary rail minimum lots, and 3-axis Pareto optimization (`Cost EUR x Delay h x Scope 3 tCO2e`).
   - **Dual Shadow Prices / IIS -> Legal Waiver Arbitrage:** solver bottlenecks feed back into `waiver_arbitrage` to uncover contractual rail waivers and telemetry-verified Force Majeure clauses with mathematically proven net EUR ROI.
   - Parallel SQL + `PyMuPDF` bbox-grounded Contracts RAG (`deepseek-chat` System 2), calibrated decision gates (`TypeSafe Jev` System 1 behind `DecisionEngine` with LLM/deterministic fallback), dual dry-run artifact (**Git-style Postgres SQL diff + Auto-Drafted Legal Notice Packet**), `interrupt()` HITL, multi-branch `PostgresSaver` Time-Travel forking (`0` SQL/RAG re-calls), and idempotent ACID ERP writes (`idempotency_key`).
3. **AgentOps & Chaos (`MLflow 3`) — *Phase 3*:**
   - Deterministic Labels-from-Source benchmark (`30 dev` / `15 golden`, 10 metrics incl. `bbox_citation_validity` and `waiver_arbitrage_precision_and_roi`), System 1 (`Jev`) vs. System 2 (`DeepSeek`) ablation, 6-scenario Chaos Harness, and a proven-red CI gate.
4. **2.5D Geospatial War-Room (`FastAPI` SSE + `Next.js 15` + `MapLibre GL JS` + `Deck.gl`) — *Phase 4*:**
   - Zero-token 2.5D WebGL Iberian Theatre (`TripsLayer`, `ArcLayer`, `ColumnLayer`, `T+0..T+72 h` Cascade Scrubber, Ghost-vs-Fork Spatial Diff, Financial Bleed HUD), interactive 3-axis Pareto SVG, split-screen highlighted PDF bbox vs. Postgres ERP row, expandable `React Flow` branch tree, and Delta `_delta_log` / MLflow / Chaos workbench.

---

## Medallion Lakehouse Architecture (Phase 1 Verified)

```text
  [Synthetic Sources · seed=202701]          [5 Real Zero-Key Iberian Feeds + SHA-256 Snapshots]
   · synthetic/network.py                     · external/miteco.py      (Gasoleo A EUR/L)
   · synthetic/generator.py (ERP + 45 inc.)   · external/open_meteo.py  (Weather + Marine wave m)
   · synthetic/pdf_factory.py (PDF + bbox)    · external/osrm.py        (km, h, motorway GeoJSON)
   · lakehouse/dirty_injector.py              · external/dgt_datex2.py  (DGT Spain XML traffic)
                │                             · external/ree_redata.py  (REData gCO2/kWh + EUR/MWh)
                └──────────────┬──────────────┘
                               ▼
  ┌─────────────────────────────────────────────────────────────────────┐
  │  BRONZE · Real Delta Lake (`deltalake` delta-rs, `data/delta/bronze`)│
  │  10 tables with explicit `_delta_log` commits (`000000..000002`):   │
  │    v0 (clean baseline) -> v1 (+5 real feeds) -> v2 (+drift/corrupt) │
  │  · erp_{orders,inventory,shipments}_raw  · telemetry_events_raw     │
  │  · contracts_manifest_raw                · external_{5 feeds}_raw   │
  └────────────────────────────┬────────────────────────────────────────┘
                               ▼  delta_scan() via DuckDB + dbt-duckdb
  ┌─────────────────────────────────────────────────────────────────────┐
  │  STAGING (9 views `stg_*`) -> SILVER (`dbt_project/models/silver`)  │
  │  · Typed, deduplicated, schema-drift normalized                     │
  │    (`delay_mins -> eta_slip_minutes`):                              │
  │    orders, inventory, shipments, telemetry_events,                  │
  │    fuel_prices, weather_conditions, dgt_incidents, grid_carbon      │
  │  · `silver.quarantine_records` (100% coverage: 6/6 corrupt ERP +    │
  │    2/2 malformed DGT XML + unmapped off-corridor alerts)            │
  └────────────────────────────┬────────────────────────────────────────┘
                               ▼
  ┌─────────────────────────────────────────────────────────────────────┐
  │  GOLD (`dbt_project/models/gold` — queried read-only by DuckDB)     │
  │  · `gold.network_edges`          (OSRM + MITECO + weather + DGT + REE)│
  │  · `gold.dependency_graph`       (terminal->hub->order + depletion) │
  │  · `gold.hub_buffer_depletion`   (temporal depletion T+0..T+72 h)   │
  │  · `gold.order_exposure`         (EUR/h SLA & VIP stoppage cliffs)  │
  │  · `gold.lakehouse_health_metrics` (quality + 5-feed freshness)     │
  └────────────────────────────┬────────────────────────────────────────┘
                               │
     ┌─────────────────────────┴──────────────────────────┐
     ▼                                                    ▼
  OLAP / Forensics (`lakehouse/health.py`)         OLTP Operational (`PostgreSQL 16 + pgvector`)
  · `_delta_log` v0..v2 diff (`VERSION AS OF`)     · `db/seed.py` -> `erp.{customers,orders,
  · Counterfactual Quarantine Impact                 shipments,allocations,inventory}`
    (`-450 t` corrupt stock -> prevents false      · `erp.execution_ledger` (`idempotency_key`)
     `INFEASIBLE` crisis)                          · `rag.contract_chunks` (`tsvector`+`pgvector`+`bbox`)
```

---

## Closed-Loop Neuro-Symbolic Graph (Phase 2 Verified)

```text
                                 __start__
                                     │
                                  intake
                        ┌────────────┴────────────┐
                        ▼  PARALLEL SUPER-STEP    ▼
               impact_sql_agent          contracts_rag_agent
             (DuckDB Gold · AST         (BM25 + pgvector RRF ·
              whitelist · retry<=3)      PyMuPDF bbox · 4-class)
                        └────────────┬────────────┘
                                     ▼
                              evidence_join  ◄─── PostgresSaver Anchor (v1)
                                     │       ───► Time-Travel fork-1 / fork-2
                                     ▼            (0 SQL/RAG re-executions)
                             constraint_parser
                       (System 1 Jev / LLM / Replay)
                                     │
                                     ▼
                                 optimizer
                 (Pure domain/ MILP 72h · 3D Pareto · IIS/Duals)
                                     │
                                     ▼
                             waiver_arbitrage
                (IIS/Duals -> RAG Waivers/FM -> Counterfactual ROI)
                                     │
                                     ▼
                            verifier_guardrail
              (Pure domain/ physics+bbox + Jev Noul/Choice/Score)
                                     │
                                     ▼
                               dry_run_diff
                (Git SQL Diff erp.* + Legal Notice SHA-256)
                                     │
                                     ▼
                              hitl_approval
                          (LangGraph interrupt())
                       ┌─────────────┴─────────────┐
                  approve                        reject
                       ▼                           ▼
                 erp_executor                   __end__
           (ACID · idempotency_key)
                       │
                       ▼
                    __end__
```

**Gate 1 & Gate 2 Verified Snapshot:**
- `make seed && make pipeline` completes in `~12 s` offline (`EXTERNAL_FEEDS_MODE=snapshot`) · `101/101` dbt data tests passing (`0` warnings/errors) · `30 dev / 15 golden` splits byte-identical with `0` overlap.
- `make verify`: `ruff check` OK · `83` files formatted · `mypy strict` `0` issues across `75` source files · **`119/119` tests passing** (`0` warnings), including `domain/` AST import purity, `ControlTowerState` writer contract, and S1–S5 E2E runs on real `PostgresSaver` (`0` SQL/RAG recompute on `fork-1`/`fork-2`, solver-proven Unlock Move ROI, ACID `idempotency_key`).
- Live `TypeSafe Jev` (`typesafe-sdk 0.7.6`) smoke test verified (`127–154 ms` warm, `0.98` confidence on Valencia ban, `CRITICAL_BLOCK` on S1 contradiction).

---

## Local Quickstart (Phases 0–2 Verified)

Prerequisites: Python 3.12+, [`uv`](https://docs.astral.sh/uv/), Docker + Docker Compose.

```bash
# 1. Install Python dependencies
uv sync

# 2. Configure environment variables (optional for Replay/snapshot mode; never commit .env)
cp .env.example .env

# 3. Start PostgreSQL 16 + pgvector and MLflow 3
docker compose up -d postgres mlflow

# 4. Run smoke-check (toolchain, Postgres, pgvector, erp/rag schema, MLflow 3, Delta write)
make doctor

# 5. Seed transactional ERP + run full Medallion Lakehouse pipeline (Bronze v0..v2 -> Silver -> Gold)
EXTERNAL_FEEDS_MODE=snapshot make seed
EXTERNAL_FEEDS_MODE=snapshot make pipeline

# 6. Validate all 101 dbt Silver/Quarantine/Gold data contracts
(cd dbt_project && uv run dbt test --profiles-dir .)

# 7. Run the canonical Poteto verification gate (ruff, format, mypy strict, domain purity & E2E tests)
make verify

# 8. Run Playwright frontend smoke tests (Operations Theatre incl. CI fallback + Forensics Workbench)
(cd web && npm run test:e2e)
```

---

## Repository Layout

```text
src/control_tower/
  domain/          # Pure Python + OR-Tools: MILP 72h, Dual Shadow Prices/IIS, Force Majeure, Verifier (0 LLM/DB/HTTP)
  db/              # PostgreSQL 16 + pgvector pool, idempotent migrations & ERP seeder
  synthetic/       # 2-echelon Iberian network, seeded generator (45 inc.), ReportLab PDF + PyMuPDF bbox
  external/        # 5 real zero-key Spanish/EU API connectors + SHA-256 snapshot fallback
  lakehouse/       # deltalake v0..v2 writer/Time-Travel, dirty injector, ingest orchestrator & health report
  rag/             # Forensic PDF chunker (PyMuPDF bbox + PNG page renderer), embeddings & hybrid BM25+pgvector RRF
  graph/           # LangGraph closed-loop builder, state, PostgresSaver Time-Travel forking, DecisionEngine (Jev/LLM), nodes
  config.py        # Pydantic Settings (Replay/Live, DeepSeek, Jev, 5 external feeds)
  doctor.py        # `make doctor` infrastructure & Delta write smoke-check
dbt_project/       # dbt-duckdb Medallion models (staging, silver, quarantine, gold) + 101 data tests
data/external/snapshots/  # Versioned SHA-256 fallback snapshots for MITECO, Open-Meteo, OSRM, DGT, REData
scripts/verify.sh  # Canonical verification gate (`make verify`)
tests/             # E2E contract tests + Poteto architecture & graph state guardrails
docs/              # Spec, ADRs (D1-D19), build plan, evaluation design, 90s demo script
kanvas.json        # Live task board (state, dependencies, worker tiers, human gates)
```

---

## Documentation

- [01 — Project Specification](docs/01-project-spec.md)
- [03 — Architecture & Design Decisions (D1–D20)](docs/03-decisions.md)
- [07 — Build Plan & Gates](docs/07-build-plan.md)
- [08 — Evaluation Design, MLflow 3 & Chaos](docs/08-evaluation-design.md)
- [09 — 90-Second Demo Script & Technical Defense](docs/09-demo-script.md)
