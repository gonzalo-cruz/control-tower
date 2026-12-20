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

`s1.jsonl` is the deterministic S1 acceptance fixture shipped with F4-02.
F5-01 replaces/records the final real LLM S1-S5 traces using
`control_tower.api.replay.write_replay_trace`.
