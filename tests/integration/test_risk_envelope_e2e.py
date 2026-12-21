"""E2E SSE contract for the async Monte Carlo risk envelope (D22, V20-02)."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from control_tower.api.main import create_app
from control_tower.api.runtime import ApiRuntime
from control_tower.config import Settings
from control_tower.domain.risk import run_risk_monte_carlo
from control_tower.domain.solver import solve_single
from control_tower.evals.runner import build_incident_problem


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


def _make_client(tmp_path: Path) -> tuple[TestClient, ApiRuntime]:
    settings = Settings(
        delta_root=tmp_path / "delta",
        external_feeds_mode="snapshot",
    )
    runtime = ApiRuntime(settings)
    return TestClient(create_app(settings, runtime=runtime)), runtime


def test_risk_envelope_sse_streams_scenarios_and_p90_under_two_seconds(
    tmp_path: Path,
) -> None:
    client, runtime = _make_client(tmp_path)
    payload = {
        "incident_id": "INC-F1-01",
        "seed": 202701,
        "scenario": "risk-dev",
        "event_rate": 1.0,
        "n_scenarios": 20,
    }
    started = time.perf_counter()
    response = client.post("/risk/envelope", json=payload)
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-cache, no-transform"
    assert elapsed_ms < 2000.0, f"Risk SSE took {elapsed_ms:.1f} ms"

    frames = _parse_sse(response.text)
    scenario_frames = [frame for frame in frames if frame["event"] == "risk_scenario"]
    completed_frames = [frame for frame in frames if frame["event"] == "risk_completed"]
    assert len(scenario_frames) == 20
    assert len(completed_frames) == 1
    assert len(frames) == 21
    stream_id = completed_frames[0]["data"]["stream_id"]
    assert all(frame["data"]["stream_id"] == stream_id for frame in frames)
    assert [frame["data"]["seq"] for frame in frames] == list(range(1, 22))
    assert [frame["id"] for frame in frames] == [
        f"{stream_id}:{seq}" for seq in range(1, 22)
    ]

    envelope = completed_frames[0]["data"]["envelope"]
    assert envelope["incident_id"] == "INC-F1-01"
    assert envelope["n_scenarios"] == 20
    assert len(envelope["scenarios"]) == 20
    for metric in ("cost_eur", "delay_hours", "scope3_tco2e"):
        dist = envelope[metric]
        assert dist["min"] <= dist["p50"] <= dist["p90"] <= dist["max"]
    assert envelope["var_95_eur"] >= envelope["cost_eur"]["p90"]
    assert completed_frames[0]["data"]["total_compute_ms"] >= 0.0

    # Pure-domain parity for the same incident, seed, and N.
    incident = runtime.get_incident("INC-F1-01")
    problem = build_incident_problem(runtime.dataset, incident)
    baseline_plan = solve_single(problem, anchor="MIN_COST")
    assert baseline_plan is not None
    expected = run_risk_monte_carlo(
        problem,
        baseline_plan,
        seed=202701,
        scenario="risk-dev",
        event_rate=1.0,
        n_scenarios=20,
    )
    assert envelope == expected.model_dump(mode="json")

    # Determinism across requests (stream ids differ, envelope is byte-identical).
    second = client.post("/sim/risk", json=payload)
    assert second.status_code == 200
    second_frames = _parse_sse(second.text)
    second_envelope = next(
        frame["data"]["envelope"]
        for frame in second_frames
        if frame["event"] == "risk_completed"
    )
    assert second_envelope == envelope
    assert second_frames[0]["data"]["stream_id"] != stream_id

    invalid = client.post("/risk/envelope", json={**payload, "n_scenarios": 19})
    assert invalid.status_code == 422
    assert (
        client.post("/risk/envelope", json={**payload, "n_scenarios": 31}).status_code
        == 422
    )
