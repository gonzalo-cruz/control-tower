"""E2E contract tests for ``POST /sim/events`` SSE and Delta Bronze ingestion."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from control_tower.api.main import create_app
from control_tower.api.runtime import ApiRuntime
from control_tower.config import Settings
from control_tower.domain.events import (
    EventType,
    StochasticEvent,
    compute_events_sha256,
    generate_events,
    verify_event_telemetry_proof,
)
from control_tower.lakehouse.delta_io import DeltaVersionError, read_table_version
from control_tower.lakehouse.event_ingest import (
    SIM_EVENTS_BRONZE_TABLE,
    read_sim_events,
    sim_events_table_path,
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


def _make_client(tmp_path: Path) -> tuple[TestClient, Settings]:
    settings = Settings(
        delta_root=tmp_path / "delta",
        external_feeds_mode="snapshot",
    )
    runtime = ApiRuntime(settings)
    return TestClient(create_app(settings, runtime=runtime)), settings


@pytest.fixture
def sim_clients(
    tmp_path: Path,
) -> Iterator[tuple[TestClient, Settings, TestClient, Settings]]:
    first_client, first_settings = _make_client(tmp_path / "first")
    second_client, second_settings = _make_client(tmp_path / "second")
    yield first_client, first_settings, second_client, second_settings


def test_sim_events_sse_is_deterministic_and_ingests_delta_bronze(
    sim_clients: tuple[TestClient, Settings, TestClient, Settings],
) -> None:
    client, settings, second_client, _second_settings = sim_clients
    payload = {"seed": 202701, "scenario": "events-dev", "event_rate": 1.0}

    response = client.post("/sim/events", json=payload)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-cache, no-transform"

    frames = _parse_sse(response.text)
    sim_frames = [frame for frame in frames if frame["event"] == "sim_event"]
    completed = [frame for frame in frames if frame["event"] == "sim_completed"]
    assert len(sim_frames) == 10
    assert len(completed) == 1

    expected = generate_events(202701, "events-dev", 1.0)
    parsed_events = tuple(
        StochasticEvent.model_validate(frame["data"]) for frame in sim_frames
    )
    assert parsed_events == expected
    assert all(verify_event_telemetry_proof(event) for event in parsed_events)
    stream_id = expected[0].stream_id
    assert [frame["id"] for frame in sim_frames] == [
        f"{stream_id}:{sequence}" for sequence in range(1, 11)
    ]
    assert frames[-1]["id"] == f"{stream_id}:11"

    summary = completed[0]["data"]
    assert summary["stream_id"] == stream_id
    assert summary["seed"] == 202701
    assert summary["scenario"] == "events-dev"
    assert summary["event_rate"] == 1.0
    assert summary["event_count"] == 10
    assert summary["event_types"] == [event.event_type.value for event in expected]
    assert summary["events_sha256"] == compute_events_sha256(expected)
    assert summary["persisted"] is True
    assert summary["bronze_table"] == SIM_EVENTS_BRONZE_TABLE
    assert summary["bronze_version"] == 0
    assert summary["rows_written"] == 10

    bronze_dir = settings.delta_bronze_dir
    table_path = sim_events_table_path(bronze_dir)
    assert (table_path / "_delta_log" / f"{0:020d}.json").is_file()
    stored = read_sim_events(bronze_dir)
    assert len(stored) == 10
    assert {event.event_id for event in stored} == {
        event.event_id for event in expected
    }
    assert {event.event_id: event for event in stored} == {
        event.event_id: event for event in expected
    }

    raw = read_table_version(table_path)
    assert raw.num_rows == 10
    first_row = raw.to_pylist()[0]
    assert first_row["event_type"] in {event_type.value for event_type in EventType}
    assert len(first_row["telemetry_proof_sha256"]) == 64
    assert json.loads(first_row["legal_trigger_json"])["clause_id"]
    assert json.loads(first_row["cascades_json"])
    assert json.loads(first_row["severity_curve_json"])
    assert json.loads(first_row["payload_json"])["event_id"] == first_row["event_id"]

    # A fresh app + fresh Bronze directory produces byte-identical SSE output.
    second_response = second_client.post("/sim/events", json=payload)
    assert second_response.status_code == 200
    assert second_response.text == response.text

    # A second batch appends a new Delta version instead of overwriting v0.
    second_batch = {"seed": 202702, "scenario": "events-dev", "event_rate": 1.0}
    next_response = client.post("/sim/events", json=second_batch)
    assert next_response.status_code == 200
    next_frames = _parse_sse(next_response.text)
    next_summary = next_frames[-1]["data"]
    assert next_summary["bronze_version"] == 1
    assert next_summary["rows_written"] == 10
    assert (table_path / "_delta_log" / f"{1:020d}.json").is_file()
    assert len(read_sim_events(bronze_dir, version=0)) == 10
    assert len(read_sim_events(bronze_dir, version=1)) == 20
    assert len(read_sim_events(bronze_dir, stream_id=stream_id)) == 10
    assert len(read_sim_events(bronze_dir, stream_id=next_summary["stream_id"])) == 10

    # A horizon change alters payloads, so it must also alter stream/event ids.
    horizon_batch = {
        "seed": 202701,
        "scenario": "events-dev",
        "event_rate": 1.0,
        "horizon_hours": 24,
    }
    horizon_response = client.post("/sim/events", json=horizon_batch)
    assert horizon_response.status_code == 200
    horizon_frames = _parse_sse(horizon_response.text)
    horizon_summary = horizon_frames[-1]["data"]
    assert horizon_summary["stream_id"] != stream_id
    assert horizon_summary["bronze_version"] == 2
    assert horizon_summary["rows_written"] == 3
    all_stored = read_sim_events(bronze_dir)
    assert len(all_stored) == 23
    assert len({event.event_id for event in all_stored}) == 23
    assert len(read_sim_events(bronze_dir, stream_id=horizon_summary["stream_id"])) == 3


def test_sim_events_validation_and_stream_only_mode(
    tmp_path: Path,
) -> None:
    client, settings = _make_client(tmp_path)
    invalid = client.post(
        "/sim/events",
        json={"seed": 202701, "scenario": "s1", "event_rate": 0.0},
    )
    assert invalid.status_code == 422

    stream_only = client.post(
        "/sim/events",
        json={
            "seed": 202701,
            "scenario": "events-dev",
            "event_rate": 0.5,
            "persist": False,
        },
    )
    assert stream_only.status_code == 200
    frames = _parse_sse(stream_only.text)
    assert len([frame for frame in frames if frame["event"] == "sim_event"]) == 5
    summary = frames[-1]["data"]
    assert summary["persisted"] is False
    assert summary["bronze_table"] is None
    assert summary["bronze_version"] is None
    assert summary["rows_written"] == 0
    assert not sim_events_table_path(settings.delta_bronze_dir).exists()


def test_sim_events_ingestion_version_conflict_maps_to_503(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _settings = _make_client(tmp_path)

    def _conflict(*_args: Any, **_kwargs: Any) -> None:
        raise DeltaVersionError("simulated concurrent Bronze commit")

    monkeypatch.setattr(
        "control_tower.api.routes.ingest_sim_events",
        _conflict,
    )
    response = client.post(
        "/sim/events",
        json={"seed": 202701, "scenario": "events-dev", "event_rate": 1.0},
    )
    assert response.status_code == 503
    assert "Simulation event ingestion failed" in response.json()["detail"]
