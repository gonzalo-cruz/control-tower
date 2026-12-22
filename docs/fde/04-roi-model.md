# Editable ROI Model — Iberia Polymers (**SIMULATED / ILLUSTRATIVE**)

> **IMPORTANT — SIMULATED DATA:** **0% proprietary data — 100% synthetic entities + public APIs.**
> All euro figures, disruption counts, hourly rates, and savings percentages below are **illustrative planning assumptions** anchored to the synthetic `Iberia Polymers` `S1` scenario (`€184,200` exposure). They are **not** real Repsol, customer, or vendor benchmarks. Replace the yellow/input columns in [`04-roi-model.csv`](04-roi-model.csv) with customer-validated discovery figures before presenting a commercial business case.

---

## 1. Fixed Investment Assumptions (Editable)

| Input Parameter | Default Value | Unit | Notes |
|---|---:|---|---|
| One-time FDE discovery, integration & shadow pilot | `€65,000` | EUR (Year 1) | Read-only connectors, PDF corpus ingestion, eval baseline |
| Annual run cost (hosting, monitoring, capped AI budget) | `€24,000` | EUR / year | Includes Replay + strictly capped Live LLM/Jev budget |
| **Total Year 1 Investment** | **`€89,000`** | EUR | `pilot_cost + annual_run_cost` |

## 2. Value Drivers & Formulas

```text
penalty_savings = disruptions_per_year × avg_exposure_eur × avoidable_loss_pct
waiver_savings  = waiver_hits_per_year × avg_waiver_net_roi_eur
labor_savings   = disruptions_per_year × analyst_hours_saved_per_incident × analyst_rate_eur_per_hr
gross_benefit   = penalty_savings + waiver_savings + labor_savings
yr1_net_benefit = gross_benefit - total_yr1_investment
yr1_roi_pct     = (yr1_net_benefit / total_yr1_investment) × 100
payback_months  = (total_yr1_investment / gross_benefit) × 12
```

> Why keep labor savings small? In heavy industrial/petrochemical supply chains, avoiding a single furnace-stoppage cliff (`€85,000` in our synthetic `S1` scenario) or unlocking a lawful Force Majeure / rail waiver dwarfs analyst hours saved.

## 3. Scenario Comparison (SIMULATED)

| Metric | Conservative | Base (Synthetic S1 Anchor) | Upside |
|---|---:|---:|---:|
| Disruptions / year | 12 | 18 | 24 |
| Avg. exposure / disruption | €120,000 | €184,200 | €240,000 |
| Avoidable loss capture (%) | 10% | 15% | 20% |
| Waiver / FM rescues / year | 2 | 4 | 6 |
| Avg. net ROI / waiver rescue | €25,000 | €42,000 | €55,000 |
| Analyst hours saved / incident | 6 h | 10 h | 14 h |
| Fully loaded analyst rate | €65 / h | €65 / h | €65 / h |
| **Avoided penalty / cliff bleed** | **€144,000** | **€497,340** | **€1,152,000** |
| **Unlocked waiver / FM ROI** | **€50,000** | **€168,000** | **€330,000** |
| **Analyst time saved** | **€4,680** | **€11,700** | **€21,840** |
| **Gross Annual Benefit** | **€198,680** | **€677,040** | **€1,503,840** |
| Total Year 1 Cost | €89,000 | €89,000 | €89,000 |
| **Year 1 Net Benefit** | **€109,680** | **€588,040** | **€1,414,840** |
| **Year 1 ROI (%)** | **123.2%** | **660.7%** | **1,589.7%** |
| **Simple Payback** | **5.38 months** | **1.58 months** | **0.71 months** |

## 4. How to Edit & Recompute

Open [`04-roi-model.csv`](04-roi-model.csv) in Excel, Google Sheets, or LibreOffice Calc (or edit it directly in Git) and adjust the assumption rows for your discovery partner's verified numbers. Because the CSV uses plain, auditable columns, every formula maps 1:1 to §2 above.

**Sensitivity reminder (Conservative floor):** Even with **zero** waiver/FM rescues (`waiver_hits_per_year = 0`), the Conservative case still generates `€148,680` gross benefit vs. `€89,000` Year 1 cost (`€59,680` net, `67.1%` ROI, `7.2` months payback).
