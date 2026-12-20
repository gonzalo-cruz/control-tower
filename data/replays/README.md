# Replay traces (`data/replays/*.jsonl`)

Recorded normalized SSE traces consumed by `src/control_tower/api/replay.py`
when `APP_MODE=replay` (D9). JSONL format: one JSON object per line.

1. `trace_meta`: incident/scenario identity plus the compact upstream graph
   state (`incident`, `base_solver_problem`, `sql_impact`, `contracts_rag`,
   `citation_checks`, `force_majeure_evaluations`, `telemetry_proofs`, ...).
2. `sse_event` lines (`kind`, `event`, `data`): recorded typed SSE event
   payloads with envelope identity stripped.

On replay, baseline runs stream recorded events with **zero LLM calls** and
rehydrate state from the header + events. Time-Travel constraints and Unlock
Moves execute `constraint_parser` + live multi-period OR-Tools MILP +
sensitivity/waiver + `dry_run_diff` without re-running `impact_sql_agent` or
`contracts_rag_agent`. Recorded Unlock Move counterfactuals are pre-warmed on
session open so one-click forks stay below 300 ms.

Versioned traces cover all five headline scenarios:
`s1.jsonl` (INC-F1-01, Force Majeure 11.3 unlock), `s2.jsonl`
(INC-F2-01, Tarragona storm/ADR), `s3.jsonl` (INC-F4-01, Madrid
bottleneck/quarantine), `s4.jsonl` (INC-F5-01, Huelva IIS + Spot Charter
rescues), and `s5.jsonl` (INC-F3-01, Bilbao delay/Scope 3). Every trace stores
the upstream state plus bbox-grounded `citation_checks`, Pareto/sensitivity,
Unlock Moves (with verified bbox citations) and the HITL interrupt payload.

Record traces with the reproducible graph recorder:

```bash
uv run record-replays                       # S1-S5
uv run record-replays --scenarios S2 S3 S4 S5
```

The recorder runs the isolated lakehouse/PDF/RAG workspace and the real
LangGraph closed loop, persisting via `control_tower.api.replay.write_replay_trace`.
With `LLM_API_KEY` configured it uses the live adapter and records call counts
(`source="llm-recorded"`); without credentials it falls back to the
deterministic decision engine (`source="deterministic-recorded"`, `llm_calls=0`)
so CI, offline demos and Replay remain 100% deterministic. Without
`LLM_API_KEY`, the recorder preserves the canonical `s1.jsonl` fixture with its
verified Clause 11.3 Force Majeure Unlock Move and records S2-S5.
