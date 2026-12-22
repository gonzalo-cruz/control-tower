# Executive FDE Demo Script — 5 to 8 Minutes (Iberia Polymers)

> **0% proprietary data — 100% synthetic entities + public APIs.**
> Designed for live technical + executive demos with Operations, Planning, Legal, and Engineering leaders. Uses zero API keys in `APP_MODE=replay` while running **real OR-Tools MILP forks, sensitivity/IIS extraction, and `PyMuPDF` bbox rendering** on the backend. (For the 90-second LinkedIn cut, see [`docs/09-demo-script.md`](../09-demo-script.md).)

---

## Pre-Flight Checklist (2 Minutes Before Joining)

- [ ] Open Replay URL (or local `http://localhost:3000`) with browser zoom at 100% on a ≥ 1440 px viewport.
- [ ] Confirm `/health` returns `app_mode: "replay"` and `live_admin_key_required: false`.
- [ ] Keep `docs/fde/03-objection-guide.md` and `web/public/evals.json` open in a background tab for Q&A.
- [ ] Reset to clean **S1 Cartagena 72 h Outage + Marine Storm** baseline before sharing screen.

---

## Minute-by-Minute Beat Sheet (Target: 6:30 min, Buffer to 8:00 min)

### 0:00 – 0:45 · Framing & NDA Boundary
- **On screen:** Full-bleed 2.5D Iberian Operations Theatre (Carto Dark Matter vector tiles, OSRM convoys on `AP-7`/`A-3`/`A-4`, 3D inventory towers, public telemetry strip showing `MITECO`, `Open-Meteo`, `DGT`, `REData`).
- **Say:** *"Before we click anything, one boundary: everything here is **0% proprietary data — 100% synthetic entities plus 5 zero-key public Spanish/EU APIs**. The operational problem is modeled on patterns typical of European energy and industrial logistics — multimodal terminals, signed PDF addendums, and hidden outage cliffs. Watch what happens when a Mediterranean storm knocks out Cartagena for 72 hours."*

### 0:45 – 1:45 · The 72-Hour Cascade (Physics Over Chatbots)
- **Action:** Click **Inject Disruption: S1**. Scrub `T+0 h → T+36 h → T+72 h`.
- **Highlight:** Cartagena turns crimson, the coastal sea arc breaks, `HUB-VAL` 3D buffer drains empty around `T+18 h`, and the Financial Bleed HUD spikes past **`€184,200`** as VIP `IberPlast` hits its furnace-restart cliff.
- **Say:** *"Static spreadsheets and generic chatbots miss the time dimension. Here the disruption propagates in 6-hour buckets across real road geometry and coastal cabotage — showing the exact hour a buffer runs dry and the non-linear penalty cliff turns a logistics delay into a factory shutdown."*

### 1:45 – 2:45 · Parallel Audit & Forensic PDF BBox Proof
- **Action:** Open the **Evidence** panel and click `CONTRADICTION_CRITICAL` (`CTR-IBERPLAST-2026-ADD`, p. 4, Clause 7.2).
- **Highlight:** Side-by-side split-screen showing the **actual rendered PDF page PNG** with a `PyMuPDF` bounding box over `3,400 EUR/h + €85,000 cliff` vs. the stale Postgres `erp.orders` row (`1,200 EUR/h`).
- **Say:** *"DuckDB Gold SQL and hybrid BM25 + `pgvector` contract RAG ran in parallel. The ERP thought delay penalties were €1,200/h; a signed PDF addendum changed it to €3,400/h plus an €85,000 furnace cliff. Every citation carries exact bounding-box coordinates verified against the real PDF — zero hand-waving JSON quotes."*

### 2:45 – 4:00 · Closed-Loop Neuro-Symbolic Arbitrage & Time-Travel Fork
- **Action:** Switch to **Pareto**, hover anchors (`MIN_COST`, `MIN_DELAY`, `PROTECT_VIP`, `MIN_CARBON`) to morph map corridors live. Click the **Force Majeure Clause 11.3 Unlock Move** banner (`Open-Meteo wave 3.8 m > 3.5 m`, SHA-256 verified) → spawns `fork-2`. Then type `"No uses el almacén de Valencia"` in the Time-Travel bar → spawns `fork-1` (honest `INFEASIBLE` + exact IIS conflict set).
- **Highlight:** Expanded **React Flow Branch Tree** showing frosted `impact_sql_agent` & `contracts_rag_agent` (`0 ms · CACHED CHECKPOINT`), Ghost `v1` vs. vivid `fork-N` spatial diff on the map, and `< 300 ms` compute badge.
- **Say:** *"LLMs never touch optimization math. Our pure `domain/` OR-Tools MILP feeds binding dual shadow prices — or minimal IIS conflicts when infeasible — **back** to legal retrieval to uncover waivers and telemetry-verified Force Majeure escape hatches. Each fork resumes from the Postgres checkpoint with zero repeated SQL or RAG calls."*

### 4:00 – 5:00 · HITL Approval, ACID Execution & Post-Mortem
- **Action:** Open **Commit / Diff**: show the side-by-side **Git-style Postgres SQL dry-run diff** and **Auto-Drafted Legal Dispatch Packet** (with telemetry SHA-256). Explain `interrupt()` and `erp.execution_ledger` (`idempotency_key`).
- **Say:** *"Nothing mutates the ERP until a human approves. Double-clicks or worker crashes hit `idempotency_key` inside one ACID transaction — one mutation, immutable audit lineage, and a deterministic signed Post-mortem PDF."*

### 5:00 – 6:30 · Forensics, "Why Not Just an LLM?" & Rollout Close
- **Action:** Switch to **Forensics Workbench** (Delta `_delta_log` `v0 → v2` + quarantined `-450 t` stock + **6/6 Chaos matrix** + **Jev vs. DeepSeek ablation**). Optionally show `docs/fde/04-roi-model.md` (**SIMULATED** label visible).
- **Say:** *"Under the hood: real Delta Lake Time-Travel, Silver quarantine preventing a phantom `INFEASIBLE`, and a proven-red eval gate across 30 `dev`, 15 frozen `golden`, and 30 isolated `events_dev` cases. In our MLflow ablation, raw DeepSeek fell back on 61.5% of gate calls at 15.3 s p95 before parser hardening (72× slower than Jev at 212.3 ms p95) — and even post-fix stays 21–39× slower than System 1 Jev (200–201 ms p50 / 237–243 ms p95, €0.00/100). If we pilot this with your team, Stage 1 is read-only shadow mode over 3 historical incidents with zero ERP write risk."*
- **Handoff question:** *"Which 3 historical disruptions from the past year would be the best test of whether this catches real penalty exposure on your network?"*

---

## Live Demo Fallback Plan

| Failure Mode | Immediate Recovery (< 5 s) |
|---|---|
| Public API cold start / slow remote RTT | Switch narration to the architecture slide/Forensics tab while `/health` warms; use Replay mode (never flip to Live unasked). |
| Headless WebGL stutter on presenter laptop | Toggle deterministic 2D fallback map (`?fallback=1`) and keep scrubbing `T+0..T+72 h`. |
| Audience asks to see MLflow live | Open the static sanitized [`web/public/evals.json`](../../web/public/evals.json) (explain MLflow stays private by design). |
| Live LLM outage or cost spike | Demonstrate `LLM_DISABLED=true` kill switch in [`docs/12-operations-runbook.md`](../12-operations-runbook.md). |
