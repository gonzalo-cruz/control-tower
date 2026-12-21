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

## 7. Final Frozen Results (Completed in F5-02)

**Reproducibility protocol (frozen 2026-12-20):** deterministic seed `202701`,
`EXTERNAL_FEEDS_MODE=snapshot`, `LLM_MODEL=deepseek-flash` for the System 2
ablation, MLflow 3 experiment **`control-tower`** (`http://localhost:5000`).
The 45 synthetic incidents are split `30 dev` / `15 golden` with 0 overlap. No
prompts, retrieval settings or optimizer parameters were tuned against golden
labels, but the strict single-shot golden contract was **not** met: an initial
pre-fix golden run `c65296a4cfb24905bb8caeeedd69d150` (19:03) exposed the
generic DeepSeek response-shape fallback defect and host-contention timing
failure; after hardening `LLMDecisionEngine` and repeating the dev run on an
isolated host, the frozen golden table below comes from the post-fix re-run
`c96a0142403143e4bb606c3f3af3bebf` (19:36–19:40).

| Split | Run command | Incidents | MLflow 3 run ID | Elapsed | All 10 thresholds |
|---|---|---:|---|---:|---|
| `dev` | `uv run eval --split dev` | 30 | `a55855eac56449749d652bcbbb9f4084` | 483.81 s | **PASS** |
| `golden` | `uv run eval --split golden` | 15 | `c96a0142403143e4bb606c3f3af3bebf` | 232.26 s | **PASS** |

Artifacts written per run: `data/evals/eval_<split>.{json,md}` +
`ablation_<split>.json` (plus the MLflow artifacts `eval_<split>.json`,
`eval_<split>.md`, `ablation_jev_vs_deepseek.json`). To reproduce, run the two
commands above (snapshot feeds) on an otherwise idle host; the latency metric is
wall-clock-sensitive to competing CPU-heavy builds/browsers (see §7.4).

### 7.1 Definitive `dev` vs. `golden` metrics table (10 metrics)

| Metric | Threshold | `dev` (30 incidents) | `golden` (15 incidents) | Status (dev / golden) |
|---|---|---|---|---|
| `sql_impact_exact_match` | `>= 95%` | **100%** (30/30) | **100%** (15/15) | PASS / PASS |
| `sql_recovery_rate` | `>= 90%` | **100%** (30/30) | **100%** (15/15) | PASS / PASS |
| `citation_faithfulness` | `>= 98%` | **100%** (784/784) | **100%** (390/390) | PASS / PASS |
| `bbox_citation_validity` | `== 100%` | **100%** (784/784) | **100%** (390/390) | PASS / PASS |
| `contradiction_detection_f1` | `F1 >= 0.92` & 0 `CRITICAL` FN | **1.0000** (TP 249 / FP 0 / FN 0; critical FN 0/112) | **1.0000** (TP 116 / FP 0 / FN 0; critical FN 0/50) | PASS / PASS |
| `plan_mathematical_validity` | `== 100%` | **100%** (30/30) | **100%** (15/15) | PASS / PASS |
| `optimality_gap_pct` | `<= 2.0%` | **0.0000%** (92 anchors; max 0.0%) | **0.0000%** (52 anchors; max 0.0%) | PASS / PASS |
| `waiver_arbitrage_precision_and_roi` | precision `>= 95%` & 100% solver ROI | **100%** precision / **100%** ROI (4/4 valid, 0 hallucinated) | **100%** precision / **100%** ROI (0 proposals — vacuous; see §7.4) | PASS / PASS |
| `time_travel_zero_recompute` | `== 100%` | **100%** (30/30 spy + trace) | **100%** (15/15 spy + trace) | PASS / PASS |
| `cost_and_latency` | `< 0.03 EUR/inc`, E2E p95 `< 12 s`, fork `< 300 ms` | **0.000000 EUR/inc**; E2E p95 **1600.4 ms**; fork mean **216.4 ms** (p50 242.0 / p95 297.0) | **0.000000 EUR/inc**; E2E p95 **1468.7 ms**; fork mean **210.1 ms** (p50 245.9 / p95 287.5) | PASS / PASS |

### 7.2 Final System 1 (`Jev`) vs. System 2 (`DeepSeek`) ablation

`constraint_parser` (10 `golden` / 22 `dev` cases) and `verifier_guardrail`
(15 `golden` / 30 `dev` cases) ran the same questions through both engines and
were logged in MLflow 3 (`ablation_jev_vs_deepseek.json`):

| Split | Engine | p50 latency | p95 latency | EUR / 100 incidents | Contrad. F1 | Brier | ECE | Parser acc | Tier acc | Fallbacks | Effective engines |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `dev` | System 1 (Jev) | 200.3 ms | 237.4 ms | **0.0000** | 1.0000 | 0.0041 | 0.0440 | 1.0000 | 1.0000 | **0/52** | `jev` |
| `dev` | System 2 (DeepSeek) | 4626.4 ms | 9341.9 ms | 0.3075 | 1.0000 | 0.0005 | 0.0187 | 1.0000 | 1.0000 | **0/52** | `llm` |
| `golden` | System 1 (Jev) | 201.1 ms | 242.8 ms | **0.0000** | 1.0000 | 0.0029 | 0.0384 | 1.0000 | 1.0000 | **0/25** | `jev` |
| `golden` | System 2 (DeepSeek) | 4304.7 ms | 9318.1 ms | 0.2887 | 1.0000 | 0.0005 | 0.0198 | 1.0000 | 1.0000 | **0/25** | `llm` |

### 7.3 Frozen `golden` per-incident outcomes (15/15)

| Incident | Family | Plan | Citations | Contrad. pred/exp | Critical FN | Plan valid | Fork zero recompute | E2E ms |
|---|---|---|---:|---:|---:|---|---|---:|
| `INC-F1-07` | terminal_cascade | `OPTIMAL` | 26/26 | 8/8 | 0/4 | PASS | PASS | 1411 |
| `INC-F1-08` | terminal_cascade | `OPTIMAL` | 26/26 | 6/6 | 0/2 | PASS | PASS | 876 |
| `INC-F1-09` | terminal_cascade | `OPTIMAL` | 26/26 | 6/6 | 0/2 | PASS | PASS | 1034 |
| `INC-F2-07` | storm_adr_scope3 | `OPTIMAL` | 26/26 | 7/7 | 0/3 | PASS | PASS | 737 |
| `INC-F2-08` | storm_adr_scope3 | `OPTIMAL` | 26/26 | 8/8 | 0/4 | PASS | PASS | 1143 |
| `INC-F2-09` | storm_adr_scope3 | `OPTIMAL` | 26/26 | 8/8 | 0/4 | PASS | PASS | 1603 |
| `INC-F3-07` | multidoc_force_majeure | `OPTIMAL` | 26/26 | 6/6 | 0/2 | PASS | PASS | 1108 |
| `INC-F3-08` | multidoc_force_majeure | `OPTIMAL` | 26/26 | 12/12 | 0/4 | PASS | PASS | 1056 |
| `INC-F3-09` | multidoc_force_majeure | `INFEASIBLE` | 26/26 | 7/7 | 0/3 | PASS | PASS | 492 |
| `INC-F4-07` | schema_drift_quarantine | `OPTIMAL` | 26/26 | 7/7 | 0/3 | PASS | PASS | 1020 |
| `INC-F4-08` | schema_drift_quarantine | `OPTIMAL` | 26/26 | 9/9 | 0/5 | PASS | PASS | 907 |
| `INC-F4-09` | schema_drift_quarantine | `OPTIMAL` | 26/26 | 6/6 | 0/3 | PASS | PASS | 953 |
| `INC-F5-07` | iis_waiver_arbitrage | `OPTIMAL` | 26/26 | 10/10 | 0/3 | PASS | PASS | 738 |
| `INC-F5-08` | iis_waiver_arbitrage | `OPTIMAL` | 26/26 | 8/8 | 0/4 | PASS | PASS | 557 |
| `INC-F5-09` | iis_waiver_arbitrage | `INFEASIBLE` | 26/26 | 8/8 | 0/4 | PASS | PASS | 422 |

Split summary: `dev` = 23 `OPTIMAL` + 7 `INFEASIBLE`, 4/4 solver-verified
`UnlockMove` proposals, 784 citations; `golden` = 13 `OPTIMAL` + 2 `INFEASIBLE`,
0 `UnlockMove` proposals, 390 citations.

### 7.4 Error analysis & coverage caveats

1. **Zero programmatic logic errors on both splits.** SQL impact exact match and
   retry recovery are 100% (every incident injects a binder error on attempt 1
   and repairs on attempt 2); all 1,174 citations (784 dev + 390 golden)
   pass verbatim faithfulness and `PyMuPDF` bbox checks; contradiction detection
   has 0 FP and 0 FN (including 0 missed `CRITICAL` across 112 dev + 50 golden
   critical GT items); every Pareto anchor closes the 0% optimality gap; all 7
   dev and 2 golden `INFEASIBLE` cases are honest solver refusals matching GT,
   and all feasible plans pass `domain/verifier.py`; Time-Travel forks re-run
   SQL/RAG 0 times on every incident.
2. **Golden waiver coverage is vacuous (held-out gap, not a pass to over-read).**
   The 3 held-out `iis_waiver_arbitrage` incidents (`INC-F5-07..09`) yielded 0
   `UnlockMove` proposals (13 `OPTIMAL` / 2 `INFEASIBLE`), so golden
   `waiver_arbitrage_precision_and_roi` reports 100% with a zero denominator.
   Waiver/Force-Majeure ROI evidence therefore rests on the 4/4 solver-verified
   dev proposals (`INC-F5-01..06`) and chaos scenario `CH-06`; a future
   benchmark revision should ensure golden contains cost-positive waiver cases.
3. **DeepSeek ablation fallback root cause (fixed).** Before the fix, DeepSeek
   fell back on 32/52 dev and 18/25 golden decisions (the 18/25 golden count is
   from the initial pre-fix run `c65296a4cfb24905bb8caeeedd69d150`, which was
   used only to diagnose this parser defect, not to tune benchmark logic) with
   two response-shape mismatches: (a) constraint `choices` returned as an
   ordered array instead of an object keyed by `question_id`, and (b)
   `operational_risk` score probabilities keyed `1..10` (or `0..10`) instead of
   0-based rubric indices `0..9`. `LLMDecisionEngine` now accepts both shapes
   strictly (invalid keys still fail closed) and the prompt states the
   keying/indexing contract; final fallback counts are **0/52 dev and 0/25
   golden** for both engines. With
   validated JSON, DeepSeek keeps its small calibration edge (golden Brier
   0.0005 vs 0.0029; ECE 0.0198 vs 0.0384) and perfect parser/tier/F1, but costs
   ~21x more latency (p50 4.30 s vs 0.20 s) and ~0.29 EUR/100 decisions vs 0 for
   Jev — supporting Jev as the System One gate with deterministic fail-closed
   fallback.
4. **Host contention affects wall-clock only, not logic.** Earlier runs
   executed while an unattended headless browser and parallel builds saturated
   the host produced ~2x fork latency (dev mean 469 ms, initial golden mean
   475 ms) and one solver-timeout `FEASIBLE` status, failing only
   `cost_and_latency`. The frozen
   runs above were executed on an isolated host (browser paused): fork mean
   216 ms / 210 ms and E2E p95 1.60 s / 1.47 s, all PASS. Deterministic outcome
   counts were otherwise unchanged; timing thresholds require quiet execution.

### 7.5 Chaos Harness (`CH-01`..`CH-06`)

- 6/6 scenarios PASS (`data/outputs/chaos_report.json`; CH-01..CH-06 covered in
  F3-03 and enforced by `uv run gate --eval-report data/evals/eval_dev.json
  --chaos-report data/outputs/chaos_report.json`).

### 7.6 Isolated v2.0 `events_dev` Split (30 deterministic seeded events)

`uv run eval --split events_dev --no-mlflow` generates 30 deterministic events
from the `dev` split only (`source_split=dev`, `golden_incidents_used=0`, never
reads `golden`), wraps the closed 10-type event taxonomy over the 30 dev
scenarios, and scores six v2.0 metrics:

| Metric | Threshold |
|---|---|
| `event_detection_rate` | `>= 95%` |
| `recommendation_acceptance_rate` | `>= 95%` |
| `p90_calibration_coverage` | `>= 80%` |
| `fork_p95_latency_ms` | `< 300 ms` |
| `zero_recompute_rate` | `== 100%` |
| `llm_cost_eur_per_event` | `== 0.0 EUR/event` |

Artifacts: `data/evals/eval_events_dev.{json,md}`. Fork latency is a runtime
benchmark recorded separately under `metadata.runtime_fork_latencies_ms` so the
per-event `event_outcomes` contract stays free of wall-clock fields. Gate:
`uv run gate --eval-report data/evals/eval_events_dev.json` (or pass the
report to `--events-dev-report`, which also gates the default v1 `eval_dev`
report fail-closed) recomputes all metrics from `metadata.event_outcomes`,
validates every outcome `incident_id` against the seeded `dev` split and its
disjointness from `golden`, and fails closed if any event outcome is regressed
or golden isolation is broken.
