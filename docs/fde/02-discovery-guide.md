# FDE Discovery Guide — Iberia Polymers (12 Questions)

> **0% proprietary data — 100% synthetic entities + public APIs.**
> Designed for a 45–60 minute FDE discovery call with Operations, Supply Chain Planning, Legal/Contracts, and Data/IT leads in European energy or industrial logistics. Framing draws on general multimodal patterns observed during an internship at Repsol; zero proprietary questions or client data are included.

Use these **12 questions** to separate a real closed-loop optimization opportunity from a generic chatbot brief. Record answers verbatim before proposing scope.

---

### A. Operational Physics & Disruption Economics (Questions 1–3)

1. **Multi-period cascade window:** *"Walk me through your last major terminal or corridor outage. At what hour did a downstream hub run dry, and which customer line hit a step-function shutdown or furnace-restart cliff?"*
   - **Why ask:** Confirms whether a static single-period rerouter misses the real loss driver (`T+0..T+72 h` buffer depletion + cliffs).
   - **Signal to capture:** Buffer hours by hub, shutdown cliff EUR, priority/VIP customer list.
   - **Red flag:** Team only tracks average weekly OTIF and cannot name a single cliff threshold.

2. **Modal constraints & hazmat rules:** *"Which SKUs cannot share a truck, barge, or rail wagon (e.g., ADR Class 3 solvents vs. food-grade pellets), and what are your minimum lot sizes or fixed departure windows for rail and coastal cabotage?"*
   - **Why ask:** Identifies the exact binary and non-co-loading constraints that break naive LLM or LP suggestions.
   - **Signal to capture:** Incompatibility matrix, rail min-lot tonnes, transit lead times.
   - **Red flag:** Planners assume "any carrier can haul any SKU" until dispatch rejects the load.

3. **Unwritten operational overrides:** *"During a crisis, what constraints do dispatchers enforce verbally that never appear in the TMS/ERP (e.g., 'don't route through Valencia during port strikes', 'keep reserve buffer at Zaragoza')?"*
   - **Why ask:** Validates demand for natural-language Time-Travel What-If constraints (`fork-1`, `fork-2`) with honest `INFEASIBLE` + IIS feedback.
   - **Signal to capture:** Top 5 recurring ad-hoc bans during disruptions.

### B. Contracts, Addendums & Hidden Legal Traps (Questions 4–6)

4. **ERP-to-PDF drift:** *"Where do executed contract terms live today — and how often does a signed PDF addendum (updated SLA penalty, stoppage cliff, surcharge) lag behind the rate card stored in ERP?"*
   - **Why ask:** Quantifies the hidden exposure surfaced by forensic RAG vs. ERP cross-checks (`CONTRA-*`).
   - **Signal to capture:** Addendum ingestion lag (days/weeks), % of VIP contracts with non-standard PDFs, recent penalty surprise.

5. **Escape hatches & waiver fees:** *"Which contractual levers can unlock capacity when the baseline network is infeasible — paid rail min-lot waivers, spot-charter riders, alternative delivery ports — and who owns the approval threshold?"*
   - **Why ask:** Maps directly to bidirectional `waiver_arbitrage` (`MILP → Legal RAG → counterfactual MILP`).
   - **Signal to capture:** Clause types, fixed/variable fees, net-ROI approval limit.

6. **Force Majeure evidence standard:** *"When you invoke Force Majeure on marine storms or highway closures, what timestamped proof does Legal accept, and how short is the formal notification window?"*
   - **Why ask:** Determines whether public telemetry (`Open-Meteo` marine wave height, `DGT DATEX II` Nivel Negro/Rojo) with SHA-256 snapshot hashes satisfies Legal's evidentiary bar.
   - **Signal to capture:** Threshold values (wind, wave height, road alert level), notice window (e.g., 12 h).

### C. Data Readiness & Lakehouse Hygiene (Questions 7–9)

7. **Dirty feeds & silent failures:** *"In the last 6 months, what schema changes, negative/duplicate stock records, or malformed carrier XML/EDI messages slipped into planning reports?"*
   - **Why ask:** Frames Medallion Bronze → Silver quarantine (`silver.quarantine_records`) and counterfactual impact reporting as concrete operational insurance.
   - **Signal to capture:** Frequency of bad drops, manual reconciliation hours per week.

8. **Scope 3 & fuel pass-through accounting:** *"How do you currently price diesel surcharges and Scope 3 `tCO2e` trade-offs when deciding between electric rail, coastal shipping, and emergency diesel trucks?"*
   - **Why ask:** Connects live public feeds (`MITECO` diesel, `REData` Spanish grid `gCO2/kWh`) to the 3-axis Pareto frontier (`Cost EUR × Delay h × Scope 3 tCO2e`).
   - **Signal to capture:** Carbon price EUR/tCO2e (shadow or regulated), modal emission methodology.

9. **Read-only integration seam:** *"If we start in Stage 1 shadow mode with zero write access to ERP, what is the lowest-friction export (read-only Postgres/DuckDB view, CSV drop, or OData endpoint) and who signs off on data access?"*
   - **Why ask:** Protects time-to-value by avoiding multi-quarter SAP/Oracle write-API approvals during discovery.
   - **Signal to capture:** Data owner, refresh cadence, PII/NDA exclusion rules.

### D. Governance, Human-in-the-Loop & Success Metrics (Questions 10–12)

10. **Audit & idempotency requirements:** *"If an operator approves a reroute and Legal dispatches a notice, what audit trail must survive a crash, retry, or double-click — and who is allowed to push execute?"*
    - **Why ask:** Aligns on `interrupt()` HITL gates, `erp.execution_ledger` (`idempotency_key`, `diff_sha256`, `legal_notice_sha256`), and live `X-Admin-Key` boundaries.
    - **Signal to capture:** Required retention, approver roles, post-mortem template.

11. **Evaluation baseline:** *"How will we prove after 30 days in shadow mode that this beat status-quo spreadsheets without relying on vibes or cherry-picked incidents?"*
    - **Why ask:** Anchors the engagement on deterministic ground truth, held-out replay evaluation, and a fail-closed gate (e.g., 0 missed `CRITICAL` cliffs, 0 infeasible plans, measured ROI deltas).
    - **Signal to capture:** 3–5 historical incidents for shadow replay, target precision/recall, sign-off stakeholder.

12. **Kill switch & budget tolerance:** *"If an external LLM provider degrades or spikes in latency/cost during a live incident, what fallback behavior do Operations and InfoSec expect?"*
    - **Why ask:** Positions `LLM_DISABLED=true`, daily EUR budget caps, SHA-256 snapshot fallbacks, and pure deterministic `OR-Tools` execution as Day-1 operational requirements.
    - **Signal to capture:** Acceptable p95 interactive latency (default target `< 300 ms` fork), monthly AI spend ceiling, on-call owner.

---

## Discovery Exit Criteria (Before Writing Code)

- [ ] 1 named sponsor + 1 Ops lead + 1 Legal reviewer + 1 Data owner.
- [ ] At least 3 historical disruption incidents agreed for shadow replay.
- [ ] Contract PDF sample set (redacted or synthetic) confirming addendum/waiver/FM clause patterns.
- [ ] Explicit agreement on Stage 1 **read-only** boundary and Stage 3 **HITL-only** write gate.
