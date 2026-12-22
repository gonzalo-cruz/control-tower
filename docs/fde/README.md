# Iberia Polymers — FDE Customer Package

> **Disclaimer:** **0% proprietary data — 100% synthetic entities + public APIs.**
> `Iberia Polymers Distribution S.A.` is a strictly fictional reference customer created to showcase Forward Deployed Engineering (FDE) discovery, architecture, empirical verification, and operational hardening.

## Narrative Framing

The operational pattern behind this package is inspired by recurring challenges in European energy and industrial supply chains — including multimodal logistics (road, rail, coastal cabotage), dense PDF contract clauses (addendums, minimum lots, Force Majeure), and the hidden financial bleed of multi-period disruptions — observed during an internship at Repsol. Zero proprietary systems, figures, trademarks, customer names, tariffs, or confidential workflows are used anywhere in this repository. All business entities (`Iberia Polymers`, `IberPlast`, `Polisur`, `Tecnopack`), SKUs, contracts, and ground truth are generated deterministically from `seed=202701`; all external telemetry comes exclusively from 5 zero-key public Spanish/EU APIs (`MITECO`, `Open-Meteo`, `OSRM`, `DGT DATEX II`, `REData`) with SHA-256 snapshot fallbacks.

## Package Contents

| Artifact | Audience | Purpose |
|---|---|---|
| [01-executive-one-pager.md](01-executive-one-pager.md) | VP Operations / COO / Sponsor | 1-page pitch: problem, closed-loop architecture, verified benchmarks, 3-stage rollout |
| [02-discovery-guide.md](02-discovery-guide.md) | FDE / Solutions Architect | 12 structured discovery questions across physics, legal traps, data readiness, and HITL governance |
| [03-objection-guide.md](03-objection-guide.md) | Technical Lead / CISO / Legal | Tough buyer objections including the empirical **"Why Not Just an LLM?"** MLflow ablation section |
| [04-roi-model.md](04-roi-model.md) + [04-roi-model.csv](04-roi-model.csv) | Finance / Operations | Editable spreadsheet model (**SIMULATED / ILLUSTRATIVE**) with Conservative / Base / Upside cases |
| [05-demo-script-5-8min.md](05-demo-script-5-8min.md) | FDE / Presenter | Minute-by-minute 5–8 min executive live demo script + fallback cues |
| [../12-operations-runbook.md](../12-operations-runbook.md) | Platform / SRE / Security | Rollback, Postgres backup/restore, key rotation, LLM kill switch, headers/CORS/rate-limit, clean-clone verification |
| [../../web/public/evals.json](../../web/public/evals.json) | Public `/evals` UI (`UI-03`) | Static, MLflow-free JSON export of `v1 dev`, `v1 golden`, `v2 events_dev`, ablations, and 6/6 Chaos |

> Note: Architecture rationale for the `Iberia Polymers` FDE story lives in [`docs/03-decisions.md`](../03-decisions.md) (`D26`; plugin/copilot boundary in `D25`).
