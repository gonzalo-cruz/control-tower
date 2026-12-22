# Executive One-Pager — Iberia Polymers Control Tower

> **0% proprietary data — 100% synthetic entities + public APIs.**
> Inspired by multimodal industrial/energy logistics patterns observed during an internship at Repsol (road/rail/sea handoffs, PDF contract addendums, hidden stoppage-cliff costs). All company names, contracts, SKUs, and figures below are fictional and generated deterministically (`seed=202701`) alongside zero-key public Spanish/EU telemetry.

## The Problem

When a coastal petrochemical terminal or rail corridor goes down during a Mediterranean storm, operations teams lose hours stitching together three disconnected worlds:
1. **Stale ERP state** that hides signed PDF addendum penalties (e.g., an €85,000 furnace-restart cliff triggered at T+36 h vs. the €1,200/h penalty stored in ERP).
2. **Manual spreadsheet rerouting** that breaks under ADR Class 3 hazmat segregation, rail minimum-lot thresholds, and multi-period buffer depletion across hubs.
3. **Unproven legal escape hatches** — missing telemetry-verified Force Majeure windows or paid rail waivers that mathematically unlock feasible, cheaper plans.

## The Solution: Closed-Loop Neuro-Symbolic Control Tower

Instead of wrapping a chatbot around an ERP dump, Control Tower separates **semantic synthesis**, **calibrated routing gates**, and **mathematical optimization**:

- **Medallion Lakehouse (`deltalake` + `DuckDB` + `dbt-duckdb`):** real `_delta_log` versions (`v0 → v1 → v2`), schema-drift handling, and `silver.quarantine_records` preventing corrupted stock (e.g., `-450 t`) from causing phantom infeasibilities.
- **Parallel Evidence Gathering (`LangGraph` + `PostgresSaver`):** DuckDB Gold SQL impact (AST-guarded, retry ≤ 3) runs in parallel with hybrid BM25 + `pgvector` contract RAG grounded to exact `PyMuPDF` bounding boxes.
- **Time-Expanded Multi-Period MILP (`OR-Tools`, pure `domain/`):** optimizes `T+0..T+72 h` across 6 h buckets, enforcing inventory conservation, VIP stoppage cliffs, ADR Class 3 segregation, rail min-lots, and Scope 3 `tCO2e` (live `REData` grid carbon + `MITECO` diesel).
- **Bidirectional Waiver Arbitrage (`MILP → Legal RAG → MILP`):** extracts binding dual shadow prices (or exact IIS conflict sets on `INFEASIBLE`), queries contract PDFs for waivers/Force Majeure clauses tied to those exact bottlenecks, and re-solves with exact clause fees. Only solver-proven positive/rescuing moves surface.
- **Human-in-the-Loop & ACID Auditability:** `interrupt()` approval gate reviews a Git-style Postgres SQL dry-run diff alongside a legal notice packet carrying SHA-256 telemetry proof hashes. Commits execute once via `erp.execution_ledger` (`idempotency_key`).

## Verified Benchmark Snapshot (Frozen, Seed `202701`)

| Metric | `dev` (30 inc.) | `golden` (15 held-out) | `events_dev` (30 seeded) |
|---|---:|---:|---:|
| SQL impact exact match / recovery | **100%** / **100%** | **100%** / **100%** | n/a |
| Citation faithfulness & `PyMuPDF` bbox validity | **100%** (784/784) | **100%** (390/390) | n/a |
| Contradiction detection F1 (critical FN) | **1.0000** (0/112) | **1.0000** (0/50) | n/a |
| Plan mathematical validity / optimality gap | **100%** / **0.00%** | **100%** / **0.00%** | n/a |
| Time-Travel `0`-recompute forks | **100%** (30/30) | **100%** (15/15) | **100%** (30/30) |
| Fork latency (`p95` SLA `< 300 ms`) | **297.0 ms** | **287.5 ms** | **170.0 ms** |
| Chaos resilience (`CH-01`..`CH-06`) | **6/6 PASS** | — | — |
| LLM cost in Replay mode | **€0.00 / run** | **€0.00 / run** | **€0.00 / event** |

*Honesty note:* Frozen `golden` waiver coverage is vacuous (`0` proposals in `INC-F5-07..09`); waiver ROI evidence rests on `dev` (`4/4` solver-verified) and Chaos `CH-06`. Raw ablation and sanitized JSON live in [`web/public/evals.json`](../../web/public/evals.json) — MLflow is never exposed publicly.

## Three-Stage Rollout (No Rip-and-Replace)

| Stage | Duration | Scope | Exit Gate |
|---|---|---|---|
| **1. Shadow Read-Only** | Weeks 1–3 | Read-only ERP/TMS extracts + PDF corpus + public feeds (`APP_MODE=replay` / shadow alerts). Zero ERP writes. | Discrepancy recall ≥ 95% on historical incidents; signed KPI baseline. |
| **2. Co-Pilot HITL** | Weeks 4–7 | Live operator theatre, What-If Time-Travel forks, dry-run SQL diff + Legal Notice Packet reviewed by Ops/Legal. | `fork_p95 < 300 ms`; ≥ 80% recommendation usefulness; audit sign-off. |
| **3. Guarded Execution** | Weeks 8–12 | Scoped write-back behind `interrupt()` approval + `execution_ledger` idempotency + automated rollback & key rotation. | Zero double commits, zero unapproved mutations, live runbook drill passed. |

## Security & Cost Controls

- Zero-key `APP_MODE=replay` default (`€0.00` LLM spend); `APP_MODE=live` locked behind constant-time `X-Admin-Key`.
- Hard kill switch (`LLM_DISABLED=true`), per-run cap (`€0.05`), daily cap (`€1.00`), and content-addressed cache.
- Strict CORS (explicit origins, no wildcards/credentials), sliding-window rate limiting, and baseline security headers on both Vercel and FastAPI.
