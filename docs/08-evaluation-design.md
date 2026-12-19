# 08 — Evaluation Design, MLflow 3 Tracing & Chaos Engineering (v2.0)

## 1. Labels-from-Source Ground Truth

Every evaluation artifact is generated deterministically from a pinned seed (`seed=202701`) by `src/control_tower/synthetic/generator.py`:
- Generates multi-period clean ERP tables, dirty Bronze snapshots (`v0`, `v1`, `v2`), multi-document ReportLab PDFs (`MSA`, `ADDENDUM`, `CARRIER_TARIFF`, `ADR_ESG_CHARTER`) with verified `PyMuPDF` bounding boxes, SHA-256 external feed snapshots, and exact `ground_truth.json` before any agent executes.
- Eliminates circular LLM-as-a-judge evaluation for temporal impact, citation & bbox verification, multi-doc contradiction detection, Pareto optimality, and Waiver/Force-Majeure ROI.

## 2. Splits (Zero Leakage)

| Split | Size | Composition | Purpose | Gated in CI? |
|---|---|---|---|---|
| `dev` | 30 | 6 per disruption family | Iteration, prompt/retrieval tuning, error analysis, **CI eval gate** | **Yes** |
| `golden` | 15 | 3 per disruption family | Held-out final benchmark, run **once** in F5 (`F5-02`) | **Never** |

Five balanced incident families (9 incidents each):
1. **Multi-period terminal cascade & factory stoppage cliff** (`TERM-*` 0–30% capacity draining hub buffers across `T+0..T+72h`)
2. **Port/corridor storm + ADR Class 3 hazmat & Scope 3 trade-off** (`SEA` closed by Open-Meteo Marine, `SOLV-IND-90` segregation, REData electric rail vs MITECO diesel truck)
3. **Multi-document legal traps & Force Majeure** (stale ERP vs Signed Addendum stoppage cliff, carrier surcharge/min-lot, telemetry-verified Force Majeure eligibility)
4. **Delta Lake schema drift + quarantine counterfactual** (`delay_mins -> eta_slip_minutes`, negative `-450 t` inventory corruption, malformed DGT XML)
5. **Time-Travel constraints, IIS `INFEASIBLE` & Waiver Arbitrage** (operator node/mode bans, minimal conflict IIS, paid rail min-lot waivers & spot-charter rescues)

## 3. Core Metrics & Gate Thresholds (`uv run eval`)

Logged to **MLflow 3** with hierarchical traces (incident root span -> per-node child spans carrying `latency_ms`, `prompt_tokens`, `completion_tokens`, `cost_eur`, `branch_id`, `unlock_roi_eur`):

| Metric | Measurement Method | `dev` Gate Threshold |
|---|---|---|
| `sql_impact_exact_match` | Exact set equality on `affected_order_ids`, `affected_vip_ids`, and `stockout_cliff_bucket` vs. GT | **>= 95%** |
| `sql_recovery_rate` | Recovery rate within `<= 3` retries when attempt 1 fails | **>= 90%** |
| `citation_faithfulness` | Programmatic check that `(pdf_id, page_number, clause_id, numeric_value)` exists verbatim in extracted PDF text | **>= 98%** |
| `bbox_citation_validity` | Programmatic `PyMuPDF` verification that stored `bbox_json` rectangle overlaps the exact verbatim quote text on `page_number` | **100%** |
| `contradiction_detection_f1` | Precision/Recall over injected 4-class PDF-vs-SQL contradictions | **F1 >= 0.92** & **0 FN on `CRITICAL`** |
| `plan_mathematical_validity` | Pure `domain/verifier.py` audit (72 h temporal flow balance, capacity, ADR Class 3 segregation, rail min-lots, Scope 3 math, operator constraints, honest `INFEASIBLE`) | **100%** |
| `optimality_gap_pct` | Mean relative gap across Pareto anchors (`MIN_COST`, `MIN_DELAY`, `PROTECT_VIP`, `MIN_CARBON`) vs. offline reference MILP on true parameters | **<= 2.0%** |
| `waiver_arbitrage_precision_and_roi` | Every proposed `UnlockMove` cites a real verbatim waiver/Force-Majeure clause, passes `domain/force_majeure.py` telemetry checks, and achieves solver-verified `net_roi_eur > 0` (`0` hallucinated waivers on locked scenarios) | **Precision >= 95%**, **100% solver-verified ROI** |
| `time_travel_zero_recompute` | MLflow trace assertion that `impact_sql_agent` & `contracts_rag_agent` run `0` times on `fork-1` and `fork-2` | **100%** |
| `cost_and_latency` | Mean EUR cost/incident and E2E p95 latency (excluding human pause); Replay Time-Travel fork latency | **< 0.03 EUR/incident**, **E2E p95 < 12 s**, **Replay fork < 300 ms** |

## 4. Chaos Harness (`uv run chaos`)

| ID | Fault Injected | Pass Criterion |
|---|---|---|
| `CH-01` | Real external API clients (`MITECO` / `DGT DATEX II` / `Open-Meteo` / `REData`) return HTTP 500 or timeout (3 attempts) | Exponential backoff + clean fallback to SHA-256 `data/external/snapshots/` & Gold/Silver + degradation tag in MLflow trace |
| `CH-02` | Critical multi-doc contradiction (Addendum `+183%` SLA penalty + `85,000 EUR` furnace-restart cliff) | Flagged `CRITICAL` with valid `PyMuPDF` bbox, `requires_escalation = True`, auto-commit blocked |
| `CH-03` | Bronze JSON schema drift (`delay_mins -> eta_slip_minutes`) + negative `-450 t` stock + malformed DGT XML | Valid rows promoted to Silver (`v2`); corrupt rows & bad XML isolated in `silver.quarantine_records`; counterfactual impact logged; pipeline stays green |
| `CH-04` | Malformed SQL / nonexistent column on attempt 1 | Retry loop reads DuckDB error, fixes SQL within `<= 3` tries, matches GT, blocks any non-SELECT AST |
| `CH-05` | Crash / duplicate invocation of `erp_executor` for same incident & branch | `erp.execution_ledger` (`idempotency_key`) guarantees exactly 1 DB mutation and records `diff_sha256` + `legal_notice_sha256` |
| `CH-06` | Infeasible Time-Travel constraint (ban Puertollano + ban Rail on Huelva outage) | `OR-Tools` returns honest `INFEASIBLE` + exact **IIS minimal conflict & shortfall tons**; `verifier` blocks hallucinated plans; `waiver_arbitrage` surfaces lawful spot-charter rescue option |

## 5. Poteto `scripts/verify.sh` & Proven-Red CI Gate

1. **Architecture Purity (`tests/unit/test_architecture_boundaries.py`):** AST/import check proving `src/control_tower/domain/` imports zero LLM, LangGraph, DB, or HTTP libraries.
2. **Proven-Red Eval Gate (`tests/evals/test_gate_proven_red.py`):** verifies in CI that `evals/gate.py` **exits non-zero (fails red)** when:
   - The contradiction detector is bypassed on a `CRITICAL` Addendum scenario, OR
   - An ADR Class 3 or capacity constraint is relaxed causing `plan_mathematical_validity < 100%`, OR
   - An unverified / negative-ROI waiver is accepted as an `UnlockMove`.

## 6. System 1 (`TypeSafe Jev`) vs. System 2 (`DeepSeek`) Gate Ablation (D15)

Logged side-by-side in MLflow 3 during `uv run eval --split dev --ablation decision-engine` across the same 30 `dev` (and once on 15 `golden`) incidents:
- **Targets:** `constraint_parser` accuracy & confidence calibration (NL Time-Travel + Unlock intents) + `verifier_guardrail` semantic contradiction F1 & escalation tier accuracy.
- **Reported columns:** p50/p95 gate latency (ms), EUR cost per 100 incidents, contradiction F1, and Brier score / ECE on calibrated probabilities.

## 7. Final Results Log (Populated in F3 & F5)

- `dev` (30 incidents, 10 metrics): *pending F3-02*
- `System 1 (Jev) vs System 2 (DeepSeek)` ablation: *pending F3-02*
- `golden` (15 incidents, single frozen run): *pending F5-02*
- Chaos Harness (`CH-01`..`CH-06`): *pending F3-03*
