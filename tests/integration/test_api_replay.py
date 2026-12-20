"""E2E contract tests for the Replay SSE engine with live OR-Tools forks (F4-02)."""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from control_tower.api.main import create_app
from control_tower.api.replay import ReplayEngine
from control_tower.api.runtime import DEFAULT_REPLAY_DIR, ApiRuntime
from control_tower.config import Settings
from control_tower.domain.models import SolverProblem
from control_tower.graph.llm import OpenAICompatibleLLM

PROJECT_ROOT = Path(__file__).resolve().parents[2]
S1_INCIDENT_ID = "INC-F1-01"


def _parse_sse(text: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    current: dict[str, Any] = {}
    for line in text.splitlines():
        if not line:
            if current:
                events.append(current)
                current = {}
            continue
        if line.startswith("id: "):
            current["id"] = line[4:]
        elif line.startswith("event: "):
            current["event"] = line[7:]
        elif line.startswith("data: "):
            current["data"] = json.loads(line[6:])
    if current:
        events.append(current)
    return events


def _by_type(events: list[dict[str, Any]], name: str) -> list[dict[str, Any]]:
    return [item["data"] for item in events if item["event"] == name]


@pytest.fixture(scope="module")
def replay_env() -> Iterator[dict[str, Any]]:
    database_url = Settings().database_url
    try:
        with psycopg.connect(database_url, connect_timeout=2):
            pass
    except psycopg.OperationalError as exc:
        pytest.skip(f"PostgreSQL unavailable at {database_url}: {exc}")
    assert (DEFAULT_REPLAY_DIR / "s1.jsonl").is_file()
    # Configure a present LLM key in Replay mode: the replay engine must ignore it.
    settings = Settings(
        app_mode="replay",
        decision_engine="llm",
        llm_api_key=SecretStr("sk-replay-integration-key-0123456789"),
    )
    runtime = ApiRuntime(settings)
    app = create_app(settings, runtime=runtime)
    yield {
        "client": TestClient(app),
        "runtime": runtime,
        "database_url": database_url,
    }


def test_replay_s1_baseline_valencia_and_force_majeure_under_300ms(
    replay_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client: TestClient = replay_env["client"]
    runtime: ApiRuntime = replay_env["runtime"]
    assert runtime.llm is None

    def _forbidden_complete(self: Any, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("Replay mode must make 0 LLM calls")

    monkeypatch.setattr(OpenAICompatibleLLM, "complete", _forbidden_complete)
    thread_id = f"replay-f402-{uuid.uuid4().hex[:10]}"

    # --- Recorded S1 baseline: zero LLM, SSE contract + interrupt ----------
    started = time.perf_counter()
    run_response = client.post(
        f"/incidents/{S1_INCIDENT_ID}/run",
        json={"thread_id": thread_id},
    )
    run_ms = (time.perf_counter() - started) * 1000.0
    assert run_response.status_code == 200
    assert run_ms < 1000.0
    run_events = _parse_sse(run_response.text)
    stream_id = run_events[0]["data"]["stream_id"]
    assert all(item["data"]["stream_id"] == stream_id for item in run_events)
    assert [item["data"]["seq"] for item in run_events] == list(
        range(1, len(run_events) + 1)
    )
    assert [item["id"] for item in run_events] == [
        f"{stream_id}:{item['data']['seq']}" for item in run_events
    ]
    baseline_pareto = _by_type(run_events, "pareto_ready")[0]
    assert baseline_pareto["plan_status"] == "OPTIMAL"
    assert baseline_pareto["pareto_frontier"]["plans"]
    assert baseline_pareto["pareto_frontier"]["plans"][0]["inventory_trajectory"]
    baseline_unlocks = _by_type(run_events, "unlock_moves_ready")[0]["unlock_moves"]
    fm_move = next(
        move
        for move in baseline_unlocks
        if move["move_type"] == "INVOKE_FORCE_MAJEURE" and move["clause_id"] == "11.3"
    )
    baseline_interrupt = _by_type(run_events, "interrupt_waiting")[0]["payload"]
    assert baseline_interrupt["idempotency_key"]
    assert baseline_interrupt["dry_run_diff"]["diff_sha256"]
    assert _by_type(run_events, "run_completed")[-1]["outcome"] == "interrupted"
    baseline_nodes = [item["node"] for item in _by_type(run_events, "node_started")]
    assert "impact_sql_agent" in baseline_nodes
    assert "contracts_rag_agent" in baseline_nodes
    pending = client.get(f"/incidents/{S1_INCIDENT_ID}/hitl/{thread_id}")
    assert pending.status_code == 200
    assert (
        pending.json()["payload"]["idempotency_key"]
        == baseline_interrupt["idempotency_key"]
    )

    # --- Time-Travel Valencia: live INFEASIBLE + IIS under 300 ms ---------
    started = time.perf_counter()
    valencia_response = client.post(
        f"/incidents/{S1_INCIDENT_ID}/time-travel",
        json={
            "thread_id": thread_id,
            "nl_command": "No uses el almacen de Valencia",
        },
    )
    valencia_ms = (time.perf_counter() - started) * 1000.0
    assert valencia_response.status_code == 200
    assert valencia_ms < 300.0, f"Valencia fork took {valencia_ms:.1f} ms"
    valencia_events = _parse_sse(valencia_response.text)
    fork1 = _by_type(valencia_events, "fork_created")[0]
    assert fork1["branch_id"] == "fork-1"
    assert fork1["parent_branch_id"] == "v1"
    assert fork1["branch_kind"] == "nl_constraint"
    assert fork1["zero_recompute"] is True
    valencia_nodes = [
        item["node"] for item in _by_type(valencia_events, "node_started")
    ]
    assert "constraint_parser" in valencia_nodes
    assert "optimizer" in valencia_nodes
    assert "impact_sql_agent" not in valencia_nodes
    assert "contracts_rag_agent" not in valencia_nodes
    valencia_pareto = _by_type(valencia_events, "pareto_ready")[0]
    assert valencia_pareto["pareto_frontier"]["status"] == "INFEASIBLE"
    assert valencia_pareto["sensitivity_report"]["iis"] is not None
    valencia_completed = {
        item["node"]: item for item in _by_type(valencia_events, "node_completed")
    }
    valencia_state = client.get(
        f"/incidents/{S1_INCIDENT_ID}/state/{thread_id}",
        params={"branch_id": "fork-1"},
    ).json()["state"]
    dry_log = [
        item
        for item in valencia_state["execution_log"]
        if item["node"] == "dry_run_diff" and item["branch_id"] == "fork-1"
    ]
    assert valencia_completed["dry_run_diff"]["status"] == dry_log[-1]["status"]
    assert _by_type(valencia_events, "interrupt_waiting")
    assert _by_type(valencia_events, "run_completed")[-1]["outcome"] == "interrupted"

    # --- Unlock Force Majeure: live Pareto/72h/sensitivity/diff <300 ms ----
    started = time.perf_counter()
    fm_response = client.post(
        f"/incidents/{S1_INCIDENT_ID}/time-travel",
        json={
            "thread_id": thread_id,
            "structured_unlock_action": {
                "move_type": "INVOKE_FORCE_MAJEURE",
                "unlock_id": fm_move["unlock_id"],
                "clause_id": "11.3",
            },
        },
    )
    fm_ms = (time.perf_counter() - started) * 1000.0
    assert fm_response.status_code == 200
    fm_events = _parse_sse(fm_response.text)
    fm_node_times = [
        (item["node"], round(item["duration_ms"], 1))
        for item in _by_type(fm_events, "node_completed")
    ]
    assert fm_ms < 300.0, (
        f"Force Majeure fork took {fm_ms:.1f} ms; nodes={fm_node_times}"
    )
    fork2 = _by_type(fm_events, "fork_created")[0]
    assert fork2["branch_id"] == "fork-2"
    assert fork2["parent_branch_id"] == "v1"
    assert fork2["branch_kind"] == "unlock_move"
    assert fork2["zero_recompute"] is True
    fm_nodes = [item["node"] for item in _by_type(fm_events, "node_started")]
    assert "constraint_parser" in fm_nodes
    assert "optimizer" in fm_nodes
    assert "impact_sql_agent" not in fm_nodes
    assert "contracts_rag_agent" not in fm_nodes
    fm_pareto = _by_type(fm_events, "pareto_ready")[0]
    assert fm_pareto["pareto_frontier"]["status"] in {"OPTIMAL", "FEASIBLE"}
    fm_plans = fm_pareto["pareto_frontier"]["plans"]
    assert fm_plans
    trajectories = fm_plans[0]["inventory_trajectory"]
    assert trajectories
    assert max(point["bucket_index"] for point in trajectories) == 11
    assert fm_pareto["sensitivity_report"]["status"] == "FEASIBLE"
    assert fm_pareto["sensitivity_report"]["binding_bottlenecks"]
    fm_unlocks = _by_type(fm_events, "unlock_moves_ready")[0]["unlock_moves"]
    assert any(
        item["move_type"] == "INVOKE_FORCE_MAJEURE" and item["clause_id"] == "11.3"
        for item in fm_unlocks
    )
    fm_interrupt = _by_type(fm_events, "interrupt_waiting")[0]["payload"]
    legal_packet = fm_interrupt["legal_notice_packet"]
    assert legal_packet["notice_type"] == "INVOKE_FORCE_MAJEURE"
    assert legal_packet["unlock_id"] == fm_move["unlock_id"]
    assert legal_packet["citations"][0]["clause_id"] == "11.3"
    assert legal_packet["legal_notice_sha256"]
    assert fm_interrupt["dry_run_diff"]["diff_sha256"]
    assert fm_interrupt["idempotency_key"].endswith(fm_pareto["selected_plan_id"])

    # --- Branch/state contracts mirror the graph checkpointer ------------
    branches_response = client.get(f"/incidents/{S1_INCIDENT_ID}/branches/{thread_id}")
    assert branches_response.status_code == 200
    branch_map = {
        item["branch_id"]: item for item in branches_response.json()["branches"]
    }
    assert {"v1", "fork-1", "fork-2"} <= set(branch_map)
    assert branch_map["fork-2"]["sql_executions"] == 1
    assert branch_map["fork-2"]["rag_executions"] == 1
    state_fork2 = client.get(
        f"/incidents/{S1_INCIDENT_ID}/state/{thread_id}",
        params={"branch_id": "fork-2"},
    ).json()["state"]
    assert state_fork2["constraint_parse"]["engine"] == "deterministic"
    assert state_fork2["applied_waivers"]
    assert state_fork2["node_execution_counts"]["impact_sql_agent"] == 1
    assert state_fork2["node_execution_counts"]["contracts_rag_agent"] == 1

    # --- Replay HITL reject is side-effect free; second resume is 409 ----
    reject = client.post(
        f"/incidents/{S1_INCIDENT_ID}/hitl/{thread_id}/resume",
        json={
            "decision": "REJECTED",
            "actor": "ops-reviewer",
            "branch_id": "fork-1",
        },
    )
    assert reject.status_code == 200
    reject_events = _parse_sse(reject.text)
    assert not _by_type(reject_events, "erp_committed")
    assert _by_type(reject_events, "run_completed")[-1]["outcome"] == "rejected"
    again = client.post(
        f"/incidents/{S1_INCIDENT_ID}/hitl/{thread_id}/resume",
        json={
            "decision": "APPROVED",
            "actor": "ops-lead",
            "branch_id": "fork-1",
        },
    )
    assert again.status_code == 409


def test_replay_time_travel_inherits_parent_nl_constraints(
    replay_env: dict[str, Any],
) -> None:
    """Replay forks honor inherit_nl_constraints like the graph path."""
    client: TestClient = replay_env["client"]
    thread_id = f"replay-inherit-{uuid.uuid4().hex[:10]}"
    assert (
        client.post(
            f"/incidents/{S1_INCIDENT_ID}/run",
            json={"thread_id": thread_id},
        ).status_code
        == 200
    )
    valencia = client.post(
        f"/incidents/{S1_INCIDENT_ID}/time-travel",
        json={
            "thread_id": thread_id,
            "nl_command": "No uses el almacen de Valencia",
        },
    )
    assert valencia.status_code == 200
    inherited = client.post(
        f"/incidents/{S1_INCIDENT_ID}/time-travel",
        json={
            "thread_id": thread_id,
            "parent_branch_id": "fork-1",
            "inherit_nl_constraints": True,
        },
    )
    assert inherited.status_code == 200
    events = _parse_sse(inherited.text)
    created = _by_type(events, "fork_created")[0]
    assert created["branch_id"] == "fork-2"
    assert created["parent_branch_id"] == "fork-1"
    assert created["zero_recompute"] is True
    assert _by_type(events, "pareto_ready")[0]["pareto_frontier"]["status"] == (
        "INFEASIBLE"
    )
    nodes = [item["node"] for item in _by_type(events, "node_started")]
    assert "impact_sql_agent" not in nodes
    assert "contracts_rag_agent" not in nodes
    fork1_state = client.get(
        f"/incidents/{S1_INCIDENT_ID}/state/{thread_id}",
        params={"branch_id": "fork-1"},
    ).json()["state"]
    fork2_state = client.get(
        f"/incidents/{S1_INCIDENT_ID}/state/{thread_id}",
        params={"branch_id": "fork-2"},
    ).json()["state"]
    assert (
        fork2_state["pending_nl_constraints"] == (fork1_state["pending_nl_constraints"])
    )
    assert fork2_state["operator_constraints"] == (fork1_state["operator_constraints"])
    assert fork1_state["pending_nl_constraints"]


def test_replay_sessions_and_solver_cache_are_bounded() -> None:
    """Replay evicts oldest sessions and completed solver entries."""
    settings = Settings(app_mode="replay", decision_engine="deterministic")
    runtime = ApiRuntime(settings)
    runtime.replay.max_sessions = 1
    client = TestClient(create_app(settings, runtime=runtime))
    first = f"replay-bound-a-{uuid.uuid4().hex[:8]}"
    second = f"replay-bound-b-{uuid.uuid4().hex[:8]}"
    assert (
        client.post(
            f"/incidents/{S1_INCIDENT_ID}/run",
            json={"thread_id": first},
        ).status_code
        == 200
    )
    assert runtime.replay.session_exists(first)
    assert (
        client.post(
            f"/incidents/{S1_INCIDENT_ID}/run",
            json={"thread_id": second},
        ).status_code
        == 200
    )
    assert not runtime.replay.session_exists(first)
    assert runtime.replay.session_exists(second)
    cache_engine = ReplayEngine(DEFAULT_REPLAY_DIR, max_solver_cache_entries=1)
    trace = cache_engine.get_trace(S1_INCIDENT_ID)
    assert trace is not None
    base = SolverProblem.model_validate(trace.meta.state["base_solver_problem"])
    for suffix in ("A", "B"):
        variant = base.model_copy(update={"incident_id": f"INC-CACHE-{suffix}"})
        cache_engine.solve_problem(variant)
    assert len(cache_engine._solver_cache) == 1


def test_replay_trace_index_resolves_incident_and_scenario(
    replay_env: dict[str, Any],
) -> None:
    """Replay trace index resolves S1 by incident id and scenario code."""
    runtime: ApiRuntime = replay_env["runtime"]
    by_incident = runtime.replay.get_trace(S1_INCIDENT_ID)
    by_scenario = runtime.replay.get_trace("INC-UNKNOWN", "S1")
    assert by_incident is not None
    assert by_scenario is not None
    assert by_scenario.meta.incident_id == S1_INCIDENT_ID
    assert by_scenario.meta.scenario_code == "S1"
    assert by_scenario.meta.llm_calls == 0
    assert any(event.event == "pareto_ready" for event in by_scenario.events)
