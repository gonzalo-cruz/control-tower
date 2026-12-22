# Objection Handling Guide — Iberia Polymers Control Tower

> **0% proprietary data — 100% synthetic entities + public APIs.**
> Built from real engineering trade-offs and empirical MLflow 3 measurements on `seed=202701`. Framing reflects general multimodal industrial/energy patterns observed during an internship at Repsol; no proprietary figures or corporate data are referenced.

---

## 1. "Why Not Just an LLM?" (Empirical MLflow 3 Ablation)

**Short answer:** LLMs are strong at semantic synthesis (SQL drafting, reading messy PDF clauses, drafting legal notices) and **unsuitable as the math solver or unguarded real-time decision gate**. Every constraint violation in a hazmat or furnace-stoppage schedule silently burns tens of thousands of euros.

We benchmarked **System 1 (`TypeSafe Jev`)** vs. **System 2 (`DeepSeek`)** on the exact same typed decision gates (`constraint_parser` + `verifier_guardrail`) inside MLflow 3, alongside pure deterministic **`OR-Tools` MILP**:

### Empirical Comparison (Real MLflow 3 Runs, Seed `202701`)

| Run / Stage | Engine | Decisions | Fallbacks (rate) | Gate `p50` | Gate `p95` | Cost / 100 inc. | Contrad. F1 | Brier | ECE |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **Pre-fix raw schema** (`bd14b082`, `data/evals/ablation_dev.json`) | System 2 (`DeepSeek`) | 52 | **32/52 (61.5%)** | 5,782.4 ms | **15,322.4 ms (15.3 s)** | €0.0938 | 1.0000* | 0.0007 | 0.0240 |
| **Pre-fix raw schema** (`bd14b082`, `data/evals/ablation_dev.json`) | System 1 (`Jev`) | 52 | **0/52 (0.0%)** | 164.1 ms | **212.3 ms** | **€0.0000** | 1.0000 | 0.0040 | 0.0437 |
| **Post-fix hardened parser** (`a55855ea`, `dev` frozen) | System 2 (`DeepSeek`) | 52 | 0/52 (0.0%) | 4,626.4 ms | **9,341.9 ms (9.3 s)** | €0.3075 | 1.0000 | 0.0005 | 0.0187 |
| **Post-fix hardened parser** (`a55855ea`, `dev` frozen) | System 1 (`Jev`) | 52 | **0/52 (0.0%)** | 200.3 ms | **237.4 ms** | **€0.0000** | 1.0000 | 0.0041 | 0.0440 |
| **Post-fix hardened parser** (`c96a0142`, `golden` frozen) | System 2 (`DeepSeek`) | 25 | 0/25 (0.0%) | 4,304.7 ms | **9,318.1 ms (9.3 s)** | €0.2887 | 1.0000 | 0.0005 | 0.0198 |
| **Post-fix hardened parser** (`c96a0142`, `golden` frozen) | System 1 (`Jev`) | 25 | **0/25 (0.0%)** | 201.1 ms | **242.8 ms** | **€0.0000** | 1.0000 | 0.0029 | 0.0384 |

*\*In the pre-fix run, `effective_engines` was `["deterministic", "llm"]`: the high F1 held only because our fail-closed deterministic guardrail caught all 32 malformed DeepSeek responses (61.5%) where the LLM returned array-indexed `choices` or 1-based rubric keys instead of the requested JSON contract.*

### Why This Closes the Objection (3 Concrete Proof Points)

1. **Fragile structured outputs in production:** Even with an explicit prompt, raw System 2 JSON responses broke schema contracts **61.5% of the time (32/52)** before defensive response-shape parsing was added. Without a fail-closed deterministic fallback, an LLM-only router would silently crash or drop guardrails mid-crisis.
2. **21×–39× post-fix latency penalty (72× p95 pre-fix) breaks interactive Time-Travel:** Even *after* hardening the parser (`0%` fallbacks), DeepSeek still takes **4.3–4.6 s p50 / 9.3 s p95** (and **15.3 s p95** pre-fix) per gate decision vs. **164–201 ms p50 / 212–243 ms p95** for Jev — making a `< 300 ms` interactive What-If fork impossible with an LLM in the hot path.
3. **LLMs cannot guarantee feasibility or optimality:** Pure `src/control_tower/domain/` + **`OR-Tools` MILP** (AST-tested against LLM/DB/HTTP imports) delivers **100% mathematical validity** (flow conservation, ADR Class 3 segregation, rail min-lots, stoppage cliffs), **0.0000% optimality gap** across 144 Pareto anchors (`92 dev + 52 golden`), and **honest `INFEASIBLE` + exact IIS conflict sets** (`CH-06`). An LLM asked for a reroute plan hallucinates feasible-sounding flows with zero dual shadow price proof.

**Honest trade-off disclosure:** Once JSON shapes are hardened, DeepSeek retains a small probability calibration edge (`golden` Brier `0.0005` vs. `0.0029`, ECE `0.0198` vs. `0.0384`). We keep DeepSeek strictly for offline/non-hot-path **System 2 generative synthesis** (SQL repair, multi-doc clause extraction, legal drafting) while Jev + deterministic `domain/` handle real-time gates and all math.

---

## 2. "We Already Have SAP / Oracle / a TMS."

- **Response:** This is not an ERP or TMS replacement. ERPs record transactions and planned inventory; they do not cross-check signed PDF addendums against stale tables, ingest live Spanish public storm/grid feeds, compute dual shadow prices, or execute checkpointed `0`-recompute counterfactual forks.
- **Proof:** Stage 1 connects **read-only** via exports/views (`erp.*` mirror or Delta Bronze). Stage 3 writes back only approved diffs via an idempotent ledger (`idempotency_key`), leaving the ERP as system of record.

## 3. "Our Legal Team Will Never Let AI Send a Force Majeure Notice."

- **Response:** Neither would we. The system **never** sends notices autonomously and **never** lets an LLM compute Force Majeure eligibility.
- **Proof:**
  - Pure `domain/force_majeure.py` evaluates deterministic numeric thresholds against raw public telemetry (`Open-Meteo` wave height, `DGT DATEX II` alerts) and embeds the **SHA-256 hash** of the snapshot.
  - Every cited clause links to the **actual rendered PDF page PNG with `PyMuPDF` bbox coordinates** (`100%` validity across 1,174 citations: `784 dev + 390 golden`).
  - Execution stops at LangGraph `interrupt()` HITL approval; Legal edits or signs off before dispatch.

## 4. "What Happens When an External API or LLM Provider Goes Down Mid-Crisis?"

- **Response:** Graceful, tested degradation — not a blank screen or runaway retry bill.
- **Proof:**
  - **Chaos `CH-01` (PASS):** All 5 public feed clients retry with exponential backoff (3 attempts) and fall back cleanly to SHA-256-verified snapshots under `data/external/snapshots/` with MLflow degradation tags.
  - **Kill switch & Budget Guard (`D24`):** `LLM_DISABLED=true` routes cleanly to deterministic fallback in one env var. Hard limits cap live spend (`LLM_MAX_CALLS_PER_RUN=6`, `LLM_MAX_COST_PER_RUN_EUR=0.05`, `LLM_DAILY_BUDGET_EUR=1.00`), and `APP_MODE=replay` costs **€0.00**.

## 5. "How Do You Prevent Runaway API Costs or Unauthenticated Public Abuse?"

- **Response:** Secure-by-default deployment architecture verified by automated tests (`tests/unit/test_security_audit.py`).
- **Proof:** Public deploys run `APP_MODE=replay` (zero LLM keys, zero provider calls). `APP_MODE=live` refuses to boot without a non-placeholder `ADMIN_API_KEY` (≥ 16 chars) and strong DB credentials, guards every non-`/health` route via constant-time `hmac.compare_digest`, enforces strict CORS (no wildcards/credentials), and applies sliding-window rate limiting returning `429` + `Retry-After`.

## 6. "Isn't Your Golden Waiver Metric 100% on Zero Proposals?"

- **Response:** Yes — we explicitly flag that gap in `docs/08-evaluation-design.md` §7.4 and `/evals.json`. The 3 held-out `golden` waiver incidents (`INC-F5-07..09`) resolved without emitting `UnlockMove` proposals (`0` denominator). Waiver/Force-Majeure ROI verification currently rests on **`4/4` solver-verified `dev` proposals** (`INC-F5-01..06`) and **Chaos `CH-06`**. Any enterprise pilot must seed customer-specific held-out waiver cases into its acceptance split before Stage 3.

## 7. "Can This Run Without Exposing MLflow or Sending Proprietary Data to a Third-Party Cloud?"

- **Response:** Yes. MLflow is strictly internal — the public `/evals` UI reads a static, sanitized export (`web/public/evals.json`) with **zero tracking URIs, zero secrets, and zero internal paths**. The OpenAI-compatible LLM adapter swaps providers via 4 env vars (`LLM_PROVIDER`, `LLM_BASE_URL`, `LLM_MODEL`, `LLM_API_KEY`), including VPC-hosted vLLM or private Foundation Model endpoints, and `deltalake` `_delta_log` tables stay inside customer-controlled storage.
