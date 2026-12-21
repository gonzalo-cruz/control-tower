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

import control_tower.api.replay as replay_module
from control_tower.api.main import create_app
from control_tower.api.replay import ReplayEngine
from control_tower.api.runtime import DEFAULT_REPLAY_DIR, ApiRuntime
from control_tower.config import Settings
from control_tower.domain.models import SolutionPlan, SolverProblem
from control_tower.domain.solver import (
    solve_pareto_frontier as original_solve_pareto_frontier,
)
from control_tower.graph.llm import OpenAICompatibleLLM

PROJECT_ROOT = Path(__file__).resolve().parents[2]
S1_INCIDENT_ID = "INC-F1-01"
HEADLINE_TRACES: tuple[tuple[str, str, str], ...] = (
    ("S1", "INC-F1-01", "OPTIMAL"),
    ("S2", "INC-F2-01", "OPTIMAL"),
    ("S3", "INC-F4-01", "OPTIMAL"),
    ("S4", "INC-F5-01", "INFEASIBLE"),
    ("S5", "INC-F3-01", "OPTIMAL"),
)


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
    for name in ("s2.jsonl", "s3.jsonl", "s4.jsonl", "s5.jsonl"):
        assert (DEFAULT_REPLAY_DIR / name).is_file()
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


def test_replay_traces_cover_s1_to_s5_with_bbox_and_verified_unlocks() -> None:
    """All five versioned traces carry bbox-grounded citations and verified moves."""
    traces = []
    for code, incident_id, _expected_status in HEADLINE_TRACES:
        path = DEFAULT_REPLAY_DIR / f"{code.lower()}.jsonl"
        assert path.is_file(), f"Missing replay trace {path}"
        lines = [
            json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
        ]
        meta = lines[0]
        events = lines[1:]
        assert meta["kind"] == "trace_meta"
        assert meta["schema_version"] == "1.0"
        assert meta["scenario_code"] == code
        assert meta["incident_id"] == incident_id
        assert meta["llm_calls"] >= 0
        assert meta["state"]["base_solver_problem"]
        event_names = [item["event"] for item in events]
        assert "run_completed" in event_names
        assert "interrupt_waiting" in event_names
        assert "pareto_ready" in event_names
        assert "unlock_moves_ready" in event_names
        assert "error" not in event_names
        assert event_names.count("run_completed") == 1
        assert event_names[-1] == "run_completed"
        assert events[-1]["data"]["outcome"] == "interrupted"
        citations = meta["state"].get("citation_checks") or []
        assert citations, f"{code} trace has no citation_checks"
        assert meta["state"]["contracts_rag"]["citations_verified"] > 0
        for check in citations:
            citation = check.get("citation", check)
            bbox = citation.get("bbox_json")
            assert isinstance(bbox, list) and len(bbox) == 4, (code, citation)
            assert all(isinstance(value, int | float) for value in bbox)
            assert 0.0 <= bbox[0] < bbox[2] <= 1.0
            assert 0.0 <= bbox[1] < bbox[3] <= 1.0
            assert citation.get("page_number", 0) >= 1
            assert citation.get("clause_id")
            assert str(citation.get("verbatim_quote") or "").strip()
        unlock_event = next(
            item for item in events if item["event"] == "unlock_moves_ready"
        )
        for move in unlock_event["data"]["unlock_moves"]:
            bbox = move["bbox_json"]
            assert isinstance(bbox, list) and len(bbox) == 4
            assert 0.0 <= bbox[0] < bbox[2] <= 1.0
            assert 0.0 <= bbox[1] < bbox[3] <= 1.0
            assert move["verified"] is True
            assert move["citation_verified_independently"] is True
            assert move["verification_issues"] == []
            assert move["net_roi_eur"] > 0
            assert str(move["verbatim_quote"]).strip()
            if move["move_type"] == "INVOKE_FORCE_MAJEURE":
                assert len(move["telemetry_sha256"]) == 64
        traces.append((code, meta, events))
    assert {code for code, _meta, _events in traces} == {
        "S1",
        "S2",
        "S3",
        "S4",
        "S5",
    }
    moves_by_code = {
        code: [
            move
            for item in events
            if item["event"] == "unlock_moves_ready"
            for move in item["data"]["unlock_moves"]
        ]
        for code, _meta, events in traces
    }
    assert any(
        move["move_type"] == "INVOKE_FORCE_MAJEURE" for move in moves_by_code["S1"]
    )
    assert any(move["move_type"] == "SPOT_CHARTER" for move in moves_by_code["S4"])


def test_replay_all_headline_scenarios_s1_to_s5_e2e(
    replay_env: dict[str, Any],
) -> None:
    """Every headline scenario streams baseline + live Time-Travel forks cleanly."""
    client: TestClient = replay_env["client"]
    runtime: ApiRuntime = replay_env["runtime"]

    for code, incident_id, expected_status in HEADLINE_TRACES:
        trace = runtime.replay.get_trace(incident_id, code)
        assert trace is not None, f"Replay trace missing for {code}"
        assert trace.meta.scenario_code == code
        assert trace.meta.incident_id == incident_id
        expected_moves = [
            move
            for event in trace.events
            if event.event == "unlock_moves_ready"
            for move in event.data.get("unlock_moves", [])
        ]
        thread_id = f"replay-f501-{code.lower()}-{uuid.uuid4().hex[:8]}"

        run_response = client.post(
            f"/incidents/{incident_id}/run",
            json={"thread_id": thread_id},
        )
        assert run_response.status_code == 200, (code, run_response.text[:300])
        events = _parse_sse(run_response.text)
        stream_id = events[0]["data"]["stream_id"]
        assert all(item["data"]["stream_id"] == stream_id for item in events)
        assert [item["data"]["seq"] for item in events] == list(
            range(1, len(events) + 1)
        )
        assert not _by_type(events, "error")
        pareto = _by_type(events, "pareto_ready")[0]
        assert pareto["plan_status"] == expected_status
        if expected_status == "INFEASIBLE":
            assert pareto["sensitivity_report"]["iis"] is not None
        else:
            assert pareto["pareto_frontier"]["plans"]
            assert pareto["pareto_frontier"]["plans"][0]["inventory_trajectory"]
        assert len(_by_type(events, "contradiction_detected")) > 0
        baseline_moves = _by_type(events, "unlock_moves_ready")[0]["unlock_moves"]
        assert len(baseline_moves) == len(expected_moves)
        interrupt = _by_type(events, "interrupt_waiting")[0]["payload"]
        assert interrupt["idempotency_key"]
        assert interrupt["dry_run_diff"]["diff_sha256"]
        assert _by_type(events, "run_completed")[-1]["outcome"] == "interrupted"
        nodes = [item["node"] for item in _by_type(events, "node_started")]
        assert "impact_sql_agent" in nodes
        assert "contracts_rag_agent" in nodes
        pending = client.get(f"/incidents/{incident_id}/hitl/{thread_id}")
        assert pending.status_code == 200
        branches = client.get(f"/incidents/{incident_id}/branches/{thread_id}")
        assert branches.status_code == 200
        assert branches.json()["branches"][0]["branch_id"] == "v1"

        fork_response = client.post(
            f"/incidents/{incident_id}/time-travel",
            json={
                "thread_id": thread_id,
                "nl_command": "No uses el almacen de Valencia",
            },
        )
        assert fork_response.status_code == 200, (code, fork_response.text[:300])
        fork_events = _parse_sse(fork_response.text)
        fork_created = _by_type(fork_events, "fork_created")[0]
        assert fork_created["branch_id"] == "fork-1"
        assert fork_created["parent_branch_id"] == "v1"
        assert fork_created["zero_recompute"] is True
        fork_nodes = [item["node"] for item in _by_type(fork_events, "node_started")]
        assert "impact_sql_agent" not in fork_nodes
        assert "contracts_rag_agent" not in fork_nodes
        assert not _by_type(fork_events, "error")
        assert _by_type(fork_events, "run_completed")[-1]["outcome"] == ("interrupted")

        if baseline_moves:
            first_move = baseline_moves[0]
            unlock_response = client.post(
                f"/incidents/{incident_id}/time-travel",
                json={
                    "thread_id": thread_id,
                    "structured_unlock_action": {
                        "move_type": first_move["move_type"],
                        "unlock_id": first_move["unlock_id"],
                        "clause_id": first_move["clause_id"],
                    },
                },
            )
            assert unlock_response.status_code == 200, (
                code,
                unlock_response.text[:300],
            )
            unlock_events = _parse_sse(unlock_response.text)
            created = _by_type(unlock_events, "fork_created")[0]
            assert created["branch_id"] == "fork-2"
            assert created["branch_kind"] == "unlock_move"
            assert created["zero_recompute"] is True
            unlock_pareto = _by_type(unlock_events, "pareto_ready")[0]
            assert unlock_pareto["plan_status"] in {"OPTIMAL", "FEASIBLE"}
            unlock_interrupt = _by_type(unlock_events, "interrupt_waiting")[0][
                "payload"
            ]
            assert unlock_interrupt["legal_notice_packet"]["notice_type"] in {
                "APPLY_WAIVER",
                "INVOKE_FORCE_MAJEURE",
            }
            assert unlock_interrupt["dry_run_diff"]["diff_sha256"]
            assert not _by_type(unlock_events, "error")


def test_replay_fork_propagates_parent_plan_warm_start(
    replay_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Production replay wiring passes the parent plan as warm_start to forks."""
    client: TestClient = replay_env["client"]
    captured: list[tuple[Any, Any]] = []

    def _spy(problem: Any, *args: Any, **kwargs: Any) -> Any:
        captured.append((kwargs.get("warm_start"), kwargs.get("warm_starts")))
        return original_solve_pareto_frontier(problem, *args, **kwargs)

    monkeypatch.setattr(replay_module, "solve_pareto_frontier", _spy)
    thread_id = f"replay-warm-{uuid.uuid4().hex[:10]}"
    run_response = client.post(
        f"/incidents/{S1_INCIDENT_ID}/run",
        json={"thread_id": thread_id},
    )
    assert run_response.status_code == 200
    # Background pre-warm solves use no parent plan; clear before the fork.
    captured.clear()

    bad_branch = client.post(
        "/risk/envelope",
        json={
            "incident_id": S1_INCIDENT_ID,
            "thread_id": thread_id,
            "branch_id": "fork-missing",
            "n_scenarios": 20,
        },
    )
    assert bad_branch.status_code == 404

    fork_response = client.post(
        f"/incidents/{S1_INCIDENT_ID}/time-travel",
        json={
            "thread_id": thread_id,
            "nl_command": "No uses ferrocarril",
        },
    )
    assert fork_response.status_code == 200
    fork_events = _parse_sse(fork_response.text)
    assert not _by_type(fork_events, "error")
    warm_plans = [item for item in captured if item[0] is not None]
    assert warm_plans
    assert isinstance(warm_plans[-1][0], SolutionPlan)
    assert warm_plans[-1][0].flows
    assert warm_plans[-1][0].metrics.total_cost_eur > 0.0
    assert any(item[1] for item in captured)
