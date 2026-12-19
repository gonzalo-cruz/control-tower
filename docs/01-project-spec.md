# 01 — Project Specification: Iberian Supply Chain Disruption Control Tower (v2.0)

**Status:** Active (v2.0 specification refined 2026-12-19)  
**Target budget:** ~238 h across `F0`–`F6` (52 Kanvas tasks: 32 `worker:tier1`, 8 `worker:tier2`, 5 `Designer`, 7 human `Gates`)

> **One-line story:** *"Live Iberian telemetry triggers a 72-hour cascade; LLMs audit multi-document contracts; a multi-period MILP exposes binding bottlenecks and unlocks legal waivers with solver-proven ROI; the operator scrubs the counterfactual on a 2.5D map of Spain and approves an atomic SQL diff + legal notice before touching the ERP."*

---

## 1. Objective & Portfolio Positioning

This project pairs directly with `neuro-tumor-board` (HealthTech FDE: FHIR R4, DICOMweb, MONAI 3D, LightGBM + MAPIE Conformal, Qwen2.5-3B QLoRA, Azure) with **0% technical overlap**. Its focus is **Open Lakehouse Data Engineering (Delta Lake `_delta_log` Time Travel + DuckDB + dbt-duckdb) + Closed-Loop Neuro-Symbolic Optimization (Time-Expanded MILP + Dual Shadow Prices/IIS <-> Legal Waiver Arbitrage) + Stateful Multi-Agent Systems (LangGraph Checkpoint Forking + TypeSafe Jev System 1 vs. System 2) + AgentOps/Chaos (MLflow 3) + 2.5D WebGL Geospatial Operations UI (`MapLibre GL JS + Deck.gl`)**, targeted at **Forward Deployed Engineer (FDE)** and **AI Engineer** roles (Databricks, Palantir, energy/industrial AI teams).

### Why This Problem Is Non-Trivial
Static single-period rerouting with one scalar PDF discrepancy is a textbook exercise. Real industrial disruptions destroy EUR 100k–1M/day because four heterogeneous systems collide simultaneously:
1. **Temporal cascade & physical cliffs:** A terminal outage drains downstream hub buffers over 12–36 hours until a VIP customer factory hits an irreversible **line-stoppage / furnace-restart cliff** (`+85,000 EUR`), compounded by multimodal lead times (`TRUCK` vs `RAIL` vs storm-closed `SEA`) and **ADR Class 3 hazardous segregation** (`SOLV-IND-90` cannot co-load with food-grade `PP-HOMO-25`).
2. **Real-world Iberian physics & carbon reality:** Provincial diesel spikes (`MITECO`), marine storms closing Mediterranean cabotage (`Open-Meteo Marine`), motorway closures (`DGT DATEX II`), road topography (`OSRM`), and real-time Spanish grid carbon intensity (`REData / apidatos.ree.es` gCO2/kWh) govern BOTH operational feasibility and **Scope 3 CO2e** trade-offs.
3. **Multi-document legal traps:** Master Supply Agreements, Signed Addenda, Carrier Tariffs, and ADR/ESG Charters contradict stale ERP rows — and simultaneously hide **escape hatches** (paid rail minimum-lot waivers, spot-charter riders, and telemetry-triggered **Force Majeure** clauses with 12-hour notice windows).
4. **Closed-loop neuro-symbolic arbitrage:** Neither an LLM alone (hallucinates conservation of flow & cliffs) nor an optimizer alone (cannot read contract waivers or verify Force Majeure eligibility) can solve the crisis. Here, the MILP talks *back* to the RAG agent via **dual shadow prices / IIS (Irreducible Inconsistent Subsystems)** to uncover legal **Unlock Moves** whose net EUR ROI is mathematically proven by counterfactual re-solving.

---

## 2. Synthetic Iberian Network Topology (2-Echelon, NDA-Safe)

100% synthetic B2B industrial/petrochemical distribution network (zero real company names, logos, or tariff figures; enriched strictly with zero-key public Spanish/EU operational telemetry):

- **Tier 1 — 5 Industrial Terminals / Plants (`node_type = 'terminal'`):**
  1. `TERM-CAR` Cartagena (`37.605, -0.986`)
  2. `TERM-TAR` Tarragona (`41.118, 1.245`)
  3. `TERM-HUE` Huelva (`37.261, -6.944`)
  4. `TERM-PUE` Puertollano (`38.687, -4.107`)
  5. `TERM-BIL` Bilbao (`43.263, -2.935`)
- **Tier 2 — 3 Logistics Hubs (`node_type = 'hub'`):**
  6. `HUB-MAD` Madrid-Coslada (`40.423, -3.561`)
  7. `HUB-VAL` Valencia-Sagunto (`39.654, -0.228`)
  8. `HUB-ZAR` Zaragoza-Plaza (`41.648, -0.889`)
- **Tier 3 — 18 B2B Customers:** 5 `VIP` (strict hourly SLAs 1,500–4,500 EUR/h + step-function **factory line-stoppage / furnace-restart cliffs** of 55,000–95,000 EUR after 24–36 h stockout), 8 `STANDARD`, 5 `SPOT`.
- **4 Industrial SKUs:** `PP-HOMO-25` (food-grade polymer), `HDPE-BLOW-10`, `SOLV-IND-90` (**ADR Class 3 hazardous solvent — non-co-loadable with `PP-HOMO-25`**), `ADD-LUB-40`.
- **3 Transport Modes:** `TRUCK` (OSRM road hours + MITECO provincial Gasoleo A EUR/km + diesel Scope 3), `RAIL` (binary minimum lot sizes + electric traction Scope 3 governed by REData `gCO2/kWh`), `SEA` (coastal cabotage closed automatically when Open-Meteo Marine wave height exceeds threshold).

---

## 3. Pillar 1 — Event-Driven Medallion Lakehouse & OLTP Separation

- **Analytical Lakehouse (`deltalake` delta-rs + `DuckDB` + `dbt-duckdb`):**
  - **Bronze (`data/delta/bronze/`):** `erp_orders_raw`, `erp_inventory_raw`, `erp_shipments_raw`, `telemetry_events_raw`, `contracts_manifest_raw`, plus **5 real external zero-key public Iberian feeds**:
    1. `external_fuel_prices_raw` (**MITECO** provincial Gasoleo A EUR/L)
    2. `external_weather_raw` (**Open-Meteo** weather & marine significant wave height / wind gusts)
    3. `external_osrm_routes_raw` (**OSRM** real Spanish highway distances, durations & GeoJSON polylines)
    4. `external_dgt_incidents_raw` (**DGT DATEX II** XML live Spanish highway incidents/closures)
    5. `external_grid_carbon_raw` (**REData `apidatos.ree.es`** live Iberian grid `gCO2/kWh` carbon intensity & real-time spot electricity `EUR/MWh`)
    All 5 clients persist SHA-256-hashed fallback snapshots under `data/external/snapshots/` so CI, evals, and Replay remain 100% deterministic AND Force Majeure notices embed verifiable raw telemetry hashes.
  - **Explicit Versioned Delta Commits (`_delta_log` Time Travel):** `v0` (clean initial baseline) -> `v1` (live/cached 5 external Iberian feeds ingested) -> `v2` (injected JSON schema drift `delay_mins -> eta_slip_minutes`, negative `-450 t` inventory corruption, duplicate orders, and malformed DGT XML records).
  - **Silver (`data/delta/silver/`):** Typed, deduplicated `orders`, `inventory`, `shipments`, `telemetry_events`, `fuel_prices`, `weather_conditions`, `dgt_incidents`, `grid_carbon`, plus **`quarantine_records`** (`quarantine_id`, `source_table`, `record_pk`, `rejection_rule`, `raw_payload_json`, `detected_at`). `lakehouse/health.py` computes both **`VERSION AS OF` diffs** (`v0` vs `v1` vs `v2`) and **Counterfactual Quarantine Impact** (proving the exact phantom `INFEASIBLE` / EUR misallocation prevented by isolating corrupt rows).
  - **Gold (`data/delta/gold/`):** `network_edges` (enriched with OSRM km/hours/GeoJSON, MITECO diesel EUR/km, Open-Meteo marine/wind risk, active DGT corridor incidents, and REData rail `gCO2/t-km`), `dependency_graph` (`source_node_id -> hub_id -> shipment_id -> order_id -> customer_id`, `hop_distance`, `hours_to_buffer_depletion`, `is_single_point_of_failure`), `order_exposure`, `lakehouse_health_metrics`.
- **Operational OLTP + Checkpointer + Forensic RAG (`PostgreSQL 16 + pgvector`):**
  - `erp.customers`, `erp.orders`, `erp.shipments`, `erp.allocations`, `erp.inventory` (live transactional target for Dry-Run Diff and idempotent writes).
  - `erp.execution_ledger` (`idempotency_key PRIMARY KEY`, `incident_id`, `thread_id`, `branch_id`, `selected_plan`, `diff_sha256`, `legal_notice_sha256`, `rows_affected`, `executed_by`, `executed_at`).
  - `rag.contract_chunks` (`chunk_id`, `pdf_id`, `doc_type`, `entity_id`, `page_number`, `clause_id`, `section_title`, `content`, `char_start`, `char_end`, **`bbox_json` normalized `[x0, y0, x1, y1]`**, `fts tsvector`, `embedding vector(384)`).
  - LangGraph `PostgresSaver` tables (`checkpoints`, `checkpoint_blobs`, `checkpoint_writes`).

---

## 4. Pillar 2 — Pure Symbolic `domain/` Core & Closed-Loop LangGraph

### Poteto Architectural Boundary (`src/control_tower/domain/`)
`domain/` is strictly pure Python + `OR-Tools`, enforced in CI by `tests/unit/test_architecture_boundaries.py` (**0 imports** from `langchain`, `langgraph`, `openai`, `httpx`, `psycopg`, or `typesafe`):
- `domain/solver.py`: **Time-Expanded Multi-Period Multi-Commodity MILP** (`t in {0, 6, 12, ..., 72} h`) enforcing temporal inventory balance, step-function factory stoppage cliffs, ADR Class 3 segregation, binary rail minimum lots, modal lead times, and Scope 3 `tCO2e`. Emits a **3-axis Pareto frontier (`Cost EUR x Delay h x Scope 3 tCO2e`)** (5–7 non-dominated points anchored by `MIN_COST`, `MIN_DELAY`, `PROTECT_VIP`, `MIN_CARBON`) plus full `T+0..T+72h` node inventory & corridor flow trajectories in `<150 ms`.
- `domain/sensitivity.py`: **Dual Shadow Prices & IIS Extractor** outputting ranked binding bottlenecks (`shadow_price_eur_per_unit`) on feasible plans and minimal conflicting constraint sets (**IIS**) + shortfall tonnage per `(SKU, time_bucket)` on `INFEASIBLE` plans.
- `domain/force_majeure.py`: Pure deterministic threshold verifier checking timestamped DGT/Open-Meteo telemetry against contractual Force Majeure triggers and notice filing windows.
- `domain/verifier.py`: Independent mathematical verifier auditing flow conservation, capacity, ADR segregation, rail min-lots, operator constraints, Scope 3 math, Unlock Move ROI, and verbatim PDF citation + bbox integrity.

### Closed-Loop Execution Topology (`src/control_tower/graph/`)
1. `intake_node`: normalizes incident payload + active external telemetry SHA-256 hashes; starts MLflow parent trace.
2. **Parallel super-step:**
   - `impact_sql_agent`: read-only DuckDB SQL over Gold Delta with SQL AST whitelist (single `SELECT` over `gold.*`, zero DDL/DML) and bounded retry loop (`<= 3`), calculating temporal cascade exposure over `T+0..T+72h`.
   - `contracts_rag_agent`: hybrid BM25 (`tsvector`) + `pgvector` cosine RRF across multi-document chains (`MSA` + `ADDENDUM` + `CARRIER_TARIFF` + `ADR_ESG_CHARTER`). Emits bbox-grounded verbatim citations `(pdf_id, page_number, clause_id, bbox, verbatim_quote)` and detects **4 legal trap classes**: (a) stale ERP vs. Addendum stoppage cliff, (b) hidden carrier surcharge / min-lot / ADR ban, (c) Force Majeure clause eligibility vs. telemetry, (d) Scope 3 carbon excess penalty.
3. `evidence_join`: fan-in barrier and **canonical `PostgresSaver` checkpoint anchor for Time-Travel**.
4. `constraint_parser`: maps NL Time-Travel instructions (`"No uses el almacen de Valencia"`) or structured Unlock actions (`APPLY_WAIVER`, `INVOKE_FORCE_MAJEURE`) to validated `OperatorConstraint` via `DecisionEngine` (`TypeSafe Jev` `Choice` + calibrated confidence in Live mode; LLM/deterministic fallback in CI/Replay).
5. `optimizer_node`: invokes `domain/solver.py` (3-axis Pareto frontier + 72 h trajectories) and `domain/sensitivity.py` (binding bottlenecks / shadow prices / IIS).
6. **`waiver_arbitrage_node` (Closed-Loop Neuro-Symbolic Feedback):** queries `rag.contract_chunks` targeted exclusively at the top mathematically binding bottlenecks / IIS and deterministic `domain/force_majeure.py` signals, then deterministically re-solves counterfactual relaxations via `domain/solver.py` (charging the exact clause fee) to emit ranked **`UnlockMove` proposals with solver-proven net EUR ROI**.
7. `verifier_guardrail`: two-layer guardrail combining (a) pure deterministic `domain/verifier.py` and (b) `DecisionEngine` (`Jev` parallel `Noul` + `Choice` + `Score` with calibrated probabilities) for semantic contradiction confirmation, escalation tiering (`AUTO_SAFE` / `HUMAN_REVIEW` / `CRITICAL_BLOCK`), and operational risk scoring.
8. `dry_run_diff`: computes BOTH (a) unified **Git-style Postgres SQL Diff** of exact `erp.*` mutations (`diff_sha256`), and (b) **Auto-Drafted Legal Dispatch Packet** (Force Majeure notice or Waiver invocation embedding verbatim citations + raw DGT/Open-Meteo SHA-256 proof, `legal_notice_sha256`) without mutating DB state.
9. `hitl_approval`: calls LangGraph `interrupt()` exposing the Pareto frontier, 72 h cascade trajectories, bbox-highlighted contradictions, ranked `UnlockMove`s, SQL diff, and Legal Dispatch Packet.
10. `erp_executor`: atomic PostgreSQL transaction guarded by `INSERT INTO erp.execution_ledger ... ON CONFLICT (idempotency_key) DO NOTHING`.

### Multi-Branch Counterfactual Time-Travel (`v1 -> fork-1 -> fork-2`)
`POST /incidents/{id}/time-travel` locates the `PostgresSaver` checkpoint at `evidence_join`, calls `aupdate_state(checkpoint_config, {"pending_nl_constraints": ..., "branch_id": "fork-N"}, as_node="evidence_join")`, and streams from `constraint_parser`. Supports both operator NL bans (`fork-1`) and one-click `UnlockMove` activation (`fork-2`), preserving every branch immutably and guaranteeing **0 re-executions of `impact_sql_agent` and `contracts_rag_agent`**.

---

## 5. Pillar 3 — AgentOps, MLflow 3, Ablations & Chaos

See `docs/08-evaluation-design.md` for full specifications:
- **45 deterministic synthetic incidents** (`30 dev` / `15 golden`), Labels-from-Source ground truth, 0 leakage.
- **10 quantitative metrics** (including `waiver_arbitrage_precision_and_roi` and `bbox_citation_validity = 100%`) + **System 1 (`TypeSafe Jev`) vs. System 2 (`DeepSeek`)** latency/cost/calibration ablation logged in **MLflow 3**.
- **6 Chaos scenarios (`uv run chaos`):** live API HTTP 500 fallback across MITECO/DGT/Open-Meteo/REData, critical Addendum stoppage-cliff contradiction, Bronze schema drift + quarantine counterfactual proof, SQL syntax retry recovery, duplicate ERP commit idempotency, and IIS-guided `INFEASIBLE` escalation + waiver rescue.
- **Poteto `scripts/verify.sh` + Proven-Red CI gate:** ruff strict + banned APIs, mypy, `domain/` import boundary test, unit/graph suite, and proven-red eval gate test.

---

## 6. Pillar 4 — 2.5D Control Tower War-Room & Replay Mode

- **Backend (`FastAPI`):** typed SSE stream (`node_started`, `node_completed`, `contradiction_detected`, `pareto_ready`, `unlock_moves_ready`, `interrupt_waiting`, `fork_created`, `erp_committed`, `error`) + `GET /contracts/{pdf_id}/page/{page_num}` returning crisp `PyMuPDF` rendered PNG + normalized bbox metadata + `GET /lakehouse/delta-diff` (`v0..v2`).
- **Default Deployed Mode (`APP_MODE=replay`):** Zero LLM API keys required. Streams recorded real LLM traces (`data/replays/*.jsonl`) over SSE while executing **`constraint_parser` + multi-period `OR-Tools` + `sensitivity/waiver` + `dry_run_diff` live on the server** (`<300 ms`) whenever a visitor enters a Time-Travel constraint or clicks an `UnlockMove`. Live LLM mode unlocked via `X-Admin-Key`.
- **Frontend (`Next.js 15 + Tailwind`, Technical-Brutalist Obsidian aesthetic per `frontend-design-taste`):**
  - Palette: `#07090D` canvas, `#0D1117` structural surfaces, `1px solid #1E2633` visible grid rules, `#EDF2F7` ink, `#8B98A9` muted ink; restrained semantic telemetry (`#F59E0B` amber, `#EF4444` crimson, `#10B981` emerald, `#38BDF8` ice cyan). Zero purple gradients, zero default shadcn rounded-card clutter, zero "3 identical cards".
  - Typography: `IBM Plex Sans` (deliberate scale jumps for live exposure telemetry + body) + `JetBrains Mono` (`tabular-nums` for metadata, diffs, coordinates, Delta versions).
  - **Two Unified Views (Top 44 px Command Rail with live 5-feed Iberian pulse tickers):**
    1. **Operations Theatre (Full-Bleed 62% / 38% Asymmetric Split):**
       - **Left 62% — 2.5D Iberian WebGL Theatre (`MapLibre GL JS + Deck.gl`, zero API keys, `pitch: 46 deg`):** `TripsLayer` animated freight convoys on real OSRM highways, 3D coastal `ArcLayer` fracturing under Open-Meteo storms, extruded 3D `ColumnLayer` inventory towers draining over time, DGT incident markers, **Ghost `v1` vs Live `fork-N` Spatial Diff**, bottom-docked **`T+0h -> T+72h` Cascade Timeline Scrubber** (`DO NOTHING` vs `v1` vs `fork-1` vs `fork-2`), and oversized **Live Financial Bleed HUD**.
       - **Right 38% — Precision Docked Inspector:** Compact **Live Agent Execution Rail** (expandable into full **React Flow Git-like Branch Tree** with `0 ms · CACHED CHECKPOINT` badges) + 3 docked modes:
         - **`PARETO & UNLOCKS`:** Interactive **3-Axis Pareto Frontier SVG Plot (`Cost EUR x Delay h x tCO2e`)** morphing the 2.5D map on hover/click + ranked **Unlock Move** one-click fork banners + NL Time-Travel command bar & chips.
         - **`FORENSIC EVIDENCE`:** **Split-Screen Rendered Legal PDF Page (`PyMuPDF` PNG + crisp bbox highlight) <-> Contradictory Postgres ERP Row** + **Force Majeure Telemetry Proof Certificate** (SHA-256 + deadline countdown).
         - **`DIFF & COMMIT`:** **Git-Style Unified SQL Diff** + **Auto-Drafted Legal Dispatch Notice** + `idempotency_key` & Approve/Reject control.
    2. **Lakehouse & AgentOps Forensics Workbench:** Medallion flow funnel, **Interactive Delta `_delta_log` Time-Travel Inspector (`v0..v2`)**, `silver.quarantine_records` + **Counterfactual Quarantine Impact** card, 5 Iberian API feed health monitors, **System 1 (Jev) vs System 2 (DeepSeek) MLflow ablation charts**, and **6/6 Chaos Resilience Matrix**.

---

## 7. Five Headline Scenarios (S1–S5)

- **S1 (90 s Hero Demo — Cartagena Cascade + Addendum Cliff + Force Majeure + Valencia Fork):** `TERM-CAR` 72 h outage + `Open-Meteo Marine` 3.8 m wave storm. Without intervention, `HUB-VAL` depletes at `T+18h` and VIP `IberPlast` triggers an `85,000 EUR` furnace-restart cliff at `T+36h`. ERP lists `1,200 EUR/h`, contradicted by `CTR-IBERPLAST-2026-ADD.pdf` p. 4 Clause 7.2 (`3,400 EUR/h + 85k cliff`, `CONTRADICTION_CRITICAL`, highlighted by `PyMuPDF` bbox). `waiver_arbitrage_node` surfaces **Clause 11.3 Force Majeure** (verified by Open-Meteo 3.8 m SHA-256, saving `64,000 EUR` within 12 h window). Time-Travel `"No uses el almacen de Valencia"` creates `fork-1` (0 SQL/RAG calls, `<300 ms`, ghost `v1` vs live `fork-1` on 2.5D map); one-click **Apply Unlock: Force Majeure 11.3** creates `fork-2` shifting the Pareto frontier and generating both atomic SQL diff and Legal Notice Packet.
- **S2 (Tarragona Port Strike + ADR Hazmat + Rail Waiver Arbitrage):** `TERM-TAR` strike (`SEA` closed, `TRUCK` 35%) + `SOLV-IND-90` (ADR Class 3) blocked from co-loading with `PP-HOMO-25`. `CTR-TRANSIBERIA.pdf` p. 2 Clause 3.4 imposes +28% surcharge & 60 t rail min-lot absent in ERP. `domain/sensitivity.py` identifies the 60 t min-lot as top shadow-price bottleneck; `waiver_arbitrage_node` uncovers **Clause 4.1 Rail Min-Lot Waiver (`4,200 EUR` fee -> `118,400 EUR` saved, `28.2x` ROI)**.
- **S3 (Madrid Hub Bottleneck + Delta Time-Travel + Quarantine Counterfactual):** `HUB-MAD` bottleneck + Bronze JSON schema drift (`delay_mins -> eta_slip_minutes`) + 6 corrupted rows (incl. negative `-450 t` inventory at `TERM-PUE`) + malformed DGT XML routed to `silver.quarantine_records`. Delta `v0 -> v2` diff proves quarantine prevented a phantom `INFEASIBLE` crisis.
- **S4 (Huelva Outage + IIS Minimal Conflict + Waiver Rescue):** `TERM-HUE` outage + Time-Travel `"No uses Puertollano ni transporte por ferrocarril"` -> honest `INFEASIBLE` + **IIS minimal conflict set & shortfall tons by `(SKU, time_bucket)`**, escalating cleanly while surfacing an emergency spot-charter waiver option if the operator lifts one constraint.
- **S5 (Bilbao Delay + Scope 3 Carbon Trade-Off + Chaos API 500 + Idempotency):** `TERM-BIL` delay showcasing live `REData` low-carbon rail vs MITECO diesel truck on the 3-axis Pareto frontier + Chaos HTTP 500 fallback (`CH-01`) + duplicate ERP commit guarded by `idempotency_key` (`CH-05`).
