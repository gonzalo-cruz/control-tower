# Iberian Supply Chain Disruption Control Tower (v2.0)

> **Status:** Active build — **Phase 0 (Foundations & Gate 0) complete**, Phase 1 (Medallion Lakehouse) in progress. Full hero README with 2.5D demo captures, frozen `golden` scorecard, and live Replay URL ships in `F6-02`.

> *"Live Iberian telemetry triggers a 72-hour cascade; LLMs audit multi-document contracts; a multi-period MILP exposes binding bottlenecks and unlocks legal waivers with solver-proven ROI; the operator scrubs the counterfactual on a 2.5D map of Spain and approves an atomic SQL diff + legal notice before touching the ERP."*

---

## Architecture (Four Pillars)

1. **Event-Driven Medallion Lakehouse (`deltalake` + `DuckDB` + `dbt-duckdb`):**
   - Real `_delta_log` versioning (`v0 -> v1 -> v2` Time Travel), `silver.quarantine_records` with counterfactual impact accounting, and `gold` dependency/exposure graph.
   - 100% synthetic B2B industrial entities (zero real corporate data or branding) enriched with **5 zero-key public Spanish/EU feeds** (MITECO provincial diesel, Open-Meteo weather/marine, OSRM motorway geometry, DGT DATEX II traffic XML, and REData `apidatos.ree.es` live grid `gCO2/kWh` & spot electricity) backed by SHA-256 cached snapshots for deterministic CI and Replay.
2. **Closed-Loop Neuro-Symbolic Core (`domain/` + `OR-Tools` + `LangGraph`):**
   - Pure deterministic `src/control_tower/domain/` package (import-tested in CI against LLM/LangGraph/DB/HTTP leakage) running a **Time-Expanded Multi-Period MILP (`T+0..T+72 h`, 6 h buckets)** with VIP factory stoppage cliffs, ADR Class 3 hazmat segregation, binary rail minimum lots, and 3-axis Pareto optimization (`Cost EUR x Delay h x Scope 3 tCO2e`).
   - **Dual Shadow Prices / IIS -> Legal Waiver Arbitrage:** solver bottlenecks feed back into `waiver_arbitrage_node` to uncover contractual rail waivers and telemetry-verified Force Majeure clauses with mathematically proven net EUR ROI.
   - Parallel SQL + `PyMuPDF` bbox-grounded Contracts RAG (`deepseek-chat` System 2), calibrated decision gates (`TypeSafe Jev` System 1 behind `DecisionEngine` with LLM/deterministic fallback), dual dry-run artifact (**Git-style Postgres SQL diff + Auto-Drafted Legal Notice Packet**), `interrupt()` HITL, multi-branch `PostgresSaver` Time-Travel forking (`0` SQL/RAG re-calls), and idempotent ACID ERP writes (`idempotency_key`).
3. **AgentOps & Chaos (`MLflow 3`):**
   - Deterministic Labels-from-Source benchmark (`30 dev` / `15 golden`, 10 metrics incl. `bbox_citation_validity` and `waiver_arbitrage_precision_and_roi`), System 1 (`Jev`) vs. System 2 (`DeepSeek`) ablation, 6-scenario Chaos Harness, and a proven-red CI gate.
4. **2.5D Geospatial War-Room (`FastAPI` SSE + `Next.js 15` + `MapLibre GL JS` + `Deck.gl`):**
   - Zero-token 2.5D WebGL Iberian Theatre (`TripsLayer`, `ArcLayer`, `ColumnLayer`, `T+0..T+72 h` Cascade Scrubber, Ghost-vs-Fork Spatial Diff, Financial Bleed HUD), interactive 3-axis Pareto SVG, split-screen highlighted PDF bbox vs. Postgres ERP row, expandable `React Flow` branch tree, and Delta `_delta_log` / MLflow / Chaos workbench.

---

## Local Quickstart (Phase 0 Verified)

Prerequisites: Python 3.12+, [`uv`](https://docs.astral.sh/uv/), Docker + Docker Compose.

```bash
# 1. Install Python dependencies
uv sync

# 2. Configure environment variables (optional for Replay/local checks; never commit .env)
cp .env.example .env

# 3. Start PostgreSQL 16 + pgvector and MLflow 3
docker compose up -d postgres mlflow

# 4. Run smoke-check (toolchain, Postgres, pgvector, erp/rag schema, MLflow 3, Delta write)
make doctor

# 5. Run the canonical Poteto verification gate (ruff, format, mypy strict, domain purity & unit tests)
make verify
```

---

## Repository Layout

```text
src/control_tower/
  domain/          # Pure Python + OR-Tools (0 LLM/HTTP/DB imports, enforced in CI)
  db/              # PostgreSQL 16 + pgvector pool and idempotent SQL migrations
  config.py        # Pydantic Settings (Replay/Live, DeepSeek, Jev, 5 external feeds)
  doctor.py        # `make doctor` infrastructure & Delta write smoke-check
scripts/verify.sh  # Canonical verification gate (`make verify`)
tests/             # Unit, architecture boundary, and Postgres integration tests
docs/              # Spec, ADRs (D1-D19), build plan, evaluation design, 90s demo script
kanvas.json        # Live task board (state, dependencies, worker tiers, human gates)
```

---

## Documentation

- [01 — Project Specification](docs/01-project-spec.md)
- [03 — Architecture & Design Decisions (D1–D19)](docs/03-decisions.md)
- [07 — Build Plan & Gates](docs/07-build-plan.md)
- [08 — Evaluation Design, MLflow 3 & Chaos](docs/08-evaluation-design.md)
- [09 — 90-Second Demo Script & Technical Defense](docs/09-demo-script.md)
