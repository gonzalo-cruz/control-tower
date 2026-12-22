"""E2E contract: proactive watchdog -> recommendation -> approve/reject (D23)."""

from __future__ import annotations

import json
import re
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from control_tower.api.main import create_app
from control_tower.api.runtime import ApiRuntime
from control_tower.config import Settings
from control_tower.db.postgres import apply_migrations, connect
from control_tower.db.seed import seed_erp_postgres
from control_tower.domain.recommendation import (
    RecommendationCard,
    compute_card_sha256,
)
from control_tower.evals.runner import contract_specs_from_ground_truth
from control_tower.lakehouse.ingest import run_pipeline
from control_tower.synthetic.generator import generate_dataset
from control_tower.synthetic.pdf_factory import build_contract_corpus
from control_tower.watchdog import service as watchdog_service_module
from control_tower.watchdog.service import WatchdogService

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SNAPSHOT_DIR = PROJECT_ROOT / "data" / "external" / "snapshots"
_HEX64 = re.compile(r"^[0-9a-f]{64}$")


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
def watchdog_env(tmp_path_factory: pytest.TempPathFactory) -> Iterator[dict[str, Any]]:
    database_url = Settings().database_url
    try:
        with psycopg.connect(database_url, connect_timeout=2):
            pass
    except psycopg.OperationalError as exc:
        pytest.skip(f"PostgreSQL unavailable at {database_url}: {exc}")

    with connect(database_url) as conn:
        apply_migrations(conn)
        conn.commit()
        order_row = conn.execute("SELECT count(*) FROM erp.orders").fetchone()
    dataset = generate_dataset()
    if order_row is None or int(order_row[0]) == 0:
        seed_erp_postgres(dataset=dataset, database_url=database_url)
    _cleanup_watchdog(database_url)

    tmp = tmp_path_factory.mktemp("v2003_watchdog")
    settings = Settings(
        delta_root=tmp / "delta",
        external_feeds_mode="snapshot",
    )
    warehouse_path = tmp / "control_tower.duckdb"
    report = run_pipeline(
        settings,
        dataset=dataset,
        snapshot_dir=SNAPSHOT_DIR,
        warehouse_path=warehouse_path,
        write_report=False,
    )
    assert report.healthy
    corpus_dir = tmp / "contracts"
    build_contract_corpus(
        corpus_dir,
        contract_specs_from_ground_truth(dataset.ground_truth.contract_documents),
    )
    runtime = ApiRuntime(
        settings,
        dataset=dataset,
        warehouse_path=warehouse_path,
        pdf_dir=corpus_dir,
        snapshot_dir=SNAPSHOT_DIR,
        cache_dir=tmp / "cache",
        eval_output_dir=tmp / "evals",
        chaos_report_path=tmp / "outputs" / "chaos_report.json",
        database_url=database_url,
    )
    app = create_app(settings, runtime=runtime)
    try:
        yield {
            "client": TestClient(app),
            "runtime": runtime,
            "database_url": database_url,
            "settings": settings,
            "dataset": dataset,
            "warehouse_path": warehouse_path,
            "corpus_dir": corpus_dir,
            "tmp": tmp,
        }
    finally:
        _cleanup_watchdog(database_url)


def _cleanup_watchdog(database_url: str) -> None:
    with connect(database_url) as conn:
        conn.execute(
            "TRUNCATE TABLE watchdog.recommendations, watchdog.queue_items, "
            "watchdog.ewma_state RESTART IDENTITY"
        )
        conn.execute("DELETE FROM audit.events WHERE node_name = 'watchdog'")
        conn.commit()


def test_watchdog_detection_recommendation_approve_and_reject_e2e(
    watchdog_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client: TestClient = watchdog_env["client"]
    database_url: str = watchdog_env["database_url"]
    runtime: ApiRuntime = watchdog_env["runtime"]
    _cleanup_watchdog(database_url)

    # --- Detection -> typed Recommendation Cards under 2 s ----------------
    started = time.perf_counter()
    scan_response = client.post("/watchdog/scan")
    scan_elapsed_ms = (time.perf_counter() - started) * 1000.0
    assert scan_response.status_code == 200, scan_response.text
    scan = scan_response.json()
    assert scan_elapsed_ms < 2000.0, f"watchdog scan took {scan_elapsed_ms:.1f} ms"
    assert scan["duration_ms"] < 2000.0
    assert set(scan["sources"]) == {
        "miteco_fuel_prices",
        "open_meteo_weather",
        "osrm_routes",
        "dgt_datex2",
        "ree_redata_grid",
        "erp.inventory",
        "erp.orders",
    }
    assert scan["observations_evaluated"] >= 9
    assert scan["alerts_detected"] >= 4
    assert scan["queue_inserted"] == scan["recommendations_created"] >= 4

    cards = scan["recommendations"]
    card = next(item for item in cards if item["trigger"]["source"] == "dgt_datex2")
    assert card["action"]["move_type"] == "INVOKE_FORCE_MAJEURE"
    assert card["action"]["clause_id"] == "11.3"
    assert card["net_roi_eur"] == 64000.0
    expected = card["expected_impact"]
    assert expected["baseline_cost_eur"] > expected["expected_cost_eur"]
    assert expected["expected_savings_eur"] > 0.0
    assert expected["expected_cost_delta_eur"] < 0.0
    assert expected["expected_delay_hours"] >= 0.0
    assert expected["expected_scope3_tco2e"] >= 0.0
    assert expected["solver_status"] in {"OPTIMAL", "FEASIBLE"}
    shadow = card["shadow_price"]
    assert shadow["shadow_price_eur_per_unit"] > 0.0
    assert shadow["constraint_id"]
    assert shadow["matched_unlock_source_ids"]
    citation = card["citation"]
    assert citation["pdf_id"] == "CTR-IBERPLAST-2026-ADD"
    assert citation["clause_id"] == "11.3"
    assert citation["page_number"] >= 1
    assert citation["verbatim_quote"].strip()
    x0, y0, x1, y1 = citation["bbox_json"]
    assert 0.0 <= x0 < x1 <= 1.0
    assert 0.0 <= y0 < y1 <= 1.0
    hashes = card["evidence_hashes"]
    for key in (
        "alert_sha256",
        "trigger_evidence_sha256",
        "solver_evidence_sha256",
        "citation_sha256",
        "telemetry_proof_sha256",
        "dry_run_diff_sha256",
        "legal_notice_sha256",
        "evidence_sha256",
    ):
        assert _HEX64.match(hashes[key]), key
    assert _HEX64.match(card["card_sha256"])
    parsed_card = RecommendationCard.model_validate(card)
    assert compute_card_sha256(parsed_card) == card["card_sha256"]

    # --- Persistent Postgres queue + recommendation records ---------------
    queue_response = client.get("/watchdog/queue")
    assert queue_response.status_code == 200
    queue_before = queue_response.json()
    assert queue_before["count"] == len(cards)
    assert {item["status"] for item in queue_before["items"]} == {"recommended"}
    listed = client.get("/watchdog/recommendations", params={"status": "pending"})
    assert listed.status_code == 200
    assert listed.json()["count"] == len(cards)
    detail = client.get(f"/watchdog/recommendations/{card['recommendation_id']}")
    assert detail.status_code == 200
    assert detail.json()["recommendation"]["status"] == "pending"

    # --- Dedupe + cooldown: immediate rescan inserts nothing -------------
    second = client.post("/watchdog/scan").json()
    assert second["queue_inserted"] == 0
    assert second["queue_deduped"] >= len(cards)
    assert second["recommendations_created"] == 0
    assert second["alerts_detected"] >= len(cards)
    queue_after = client.get("/watchdog/queue").json()
    assert queue_after["count"] == queue_before["count"]
    assert max(item["occurrences"] for item in queue_after["items"]) >= 2

    # --- Reject stores a traceable operator reason + audit event ---------
    reject_card = next(
        item for item in cards if item["recommendation_id"] != card["recommendation_id"]
    )
    reject_reason = "Duplicate closure drill; keep human review"
    reject_response = client.post(
        f"/watchdog/recommendations/{reject_card['recommendation_id']}/reject",
        json={"actor": "ops-reviewer", "reason": reject_reason},
    )
    assert reject_response.status_code == 200, reject_response.text
    rejected = reject_response.json()
    assert rejected["status"] == "rejected"
    assert rejected["actor"] == "ops-reviewer"
    assert rejected["reason"] == reject_reason
    assert rejected["audit_event_id"] is not None
    rejected_detail = client.get(
        f"/watchdog/recommendations/{reject_card['recommendation_id']}"
    ).json()["recommendation"]
    assert rejected_detail["status"] == "rejected"
    assert rejected_detail["reason"] == reject_reason
    assert rejected_detail["actor"] == "ops-reviewer"
    assert rejected_detail["decided_at"]
    with connect(database_url) as conn:
        audit = conn.execute(
            "SELECT event_type, actor, payload_json FROM audit.events "
            "WHERE event_id = %s",
            (rejected["audit_event_id"],),
        ).fetchone()
    assert audit is not None
    assert audit[0] == "watchdog_recommendation_rejected"
    assert audit[1] == "ops-reviewer"
    assert audit[2]["reason"] == reject_reason
    repeated_reject = client.post(
        f"/watchdog/recommendations/{reject_card['recommendation_id']}/reject",
        json={"actor": "ops-reviewer", "reason": "second attempt"},
    )
    assert repeated_reject.status_code == 409

    # --- Failure before fork materialization leaves the card pending ------
    original_compute_fork = runtime.replay.compute_fork

    def _fail_fork(*args: Any, **kwargs: Any) -> Any:
        del args, kwargs
        raise RuntimeError("simulated fork failure")

    monkeypatch.setattr(runtime.replay, "compute_fork", _fail_fork)
    failed_approve = client.post(
        f"/watchdog/recommendations/{card['recommendation_id']}/approve",
        json={"actor": "ops-lead"},
    )
    assert failed_approve.status_code == 200
    failed_events = _parse_sse(failed_approve.text)
    assert _by_type(failed_events, "error")
    failed_detail = client.get(
        f"/watchdog/recommendations/{card['recommendation_id']}"
    ).json()["recommendation"]
    assert failed_detail["status"] == "pending"
    assert failed_detail["branch_id"] is None
    assert failed_detail["decided_at"] is None
    assert runtime.replay.branch_ids(
        card["thread_id"],
        expected_incident_id=card["incident_id"],
    ) == ("v1",)
    failed_queue_entry = next(
        item
        for item in client.get("/watchdog/queue").json()["items"]
        if item["queue_id"] == failed_detail["queue_id"]
    )
    assert failed_queue_entry["status"] == "recommended"
    monkeypatch.setattr(runtime.replay, "compute_fork", original_compute_fork)

    # --- Approve & Fork: evidence_join fork with 0 SQL/RAG calls ----------
    approve_response = client.post(
        f"/watchdog/recommendations/{card['recommendation_id']}/approve",
        json={"actor": "ops-lead"},
    )
    assert approve_response.status_code == 200, approve_response.text
    assert approve_response.headers["content-type"].startswith("text/event-stream")
    assert approve_response.headers["X-Recommendation-Id"] == card["recommendation_id"]
    fork_branch_id = approve_response.headers["X-Fork-Branch-Id"]
    events = _parse_sse(approve_response.text)
    assert not _by_type(events, "error")
    fork_created = _by_type(events, "fork_created")[0]
    assert fork_created["branch_id"] == fork_branch_id
    assert fork_created["parent_branch_id"] == "v1"
    assert fork_created["branch_kind"] == "unlock_move"
    assert fork_created["zero_recompute"] is True
    assert fork_created["sql_executions"] == 1
    assert fork_created["rag_executions"] == 1
    started_nodes = [item["node"] for item in _by_type(events, "node_started")]
    assert "constraint_parser" in started_nodes
    assert "optimizer" in started_nodes
    assert "waiver_arbitrage" in started_nodes
    assert "verifier_guardrail" in started_nodes
    assert "dry_run_diff" in started_nodes
    assert "hitl_approval" in started_nodes
    assert "impact_sql_agent" not in started_nodes
    assert "contracts_rag_agent" not in started_nodes
    pareto = _by_type(events, "pareto_ready")[0]
    assert pareto["pareto_frontier"]["status"] in {"OPTIMAL", "FEASIBLE"}
    interrupts = _by_type(events, "interrupt_waiting")
    assert len(interrupts) == 1
    payload = interrupts[0]["payload"]
    assert payload["idempotency_key"]
    assert payload["dry_run_diff"]["diff_sha256"]
    assert _by_type(events, "run_completed")[-1]["outcome"] == "interrupted"

    incident_id = card["incident_id"]
    thread_id = card["thread_id"]
    branches = client.get(f"/incidents/{incident_id}/branches/{thread_id}").json()[
        "branches"
    ]
    branch_map = {item["branch_id"]: item for item in branches}
    assert {"v1", fork_branch_id} <= set(branch_map)
    assert branch_map[fork_branch_id]["parent_branch_id"] == "v1"
    assert branch_map[fork_branch_id]["sql_executions"] == 1
    assert branch_map[fork_branch_id]["rag_executions"] == 1
    fork_state = client.get(
        f"/incidents/{incident_id}/state/{thread_id}",
        params={"branch_id": fork_branch_id},
    ).json()["state"]
    assert fork_state["evidence_joined"] is True
    assert fork_state["branch_kind"] == "unlock_move"
    assert fork_state["node_execution_counts"]["impact_sql_agent"] == 1
    assert fork_state["node_execution_counts"]["contracts_rag_agent"] == 1
    fork_logged_nodes = {
        item["node"]
        for item in fork_state["execution_log"]
        if item.get("branch_id") == fork_branch_id
    }
    assert "impact_sql_agent" not in fork_logged_nodes
    assert "contracts_rag_agent" not in fork_logged_nodes
    pending = client.get(
        f"/incidents/{incident_id}/hitl/{thread_id}",
        params={"branch_id": fork_branch_id},
    )
    assert pending.status_code == 200
    assert pending.json()["payload"]["idempotency_key"] == payload["idempotency_key"]
    approved_detail = client.get(
        f"/watchdog/recommendations/{card['recommendation_id']}"
    ).json()["recommendation"]
    assert approved_detail["status"] == "approved"
    assert approved_detail["actor"] == "ops-lead"
    assert approved_detail["branch_id"] == fork_branch_id
    assert (
        client.post(
            f"/watchdog/recommendations/{card['recommendation_id']}/approve",
            json={"actor": "ops-lead"},
        ).status_code
        == 409
    )
    duplicate_card = next(
        item
        for item in cards
        if item["recommendation_id"]
        not in {card["recommendation_id"], reject_card["recommendation_id"]}
    )
    duplicate_approve = client.post(
        f"/watchdog/recommendations/{duplicate_card['recommendation_id']}/approve",
        json={"actor": "ops-lead"},
    )
    assert duplicate_approve.status_code == 409
    assert "already approved" in duplicate_approve.json()["detail"]
    assert not runtime.replay.session_exists(duplicate_card["thread_id"])
    duplicate_detail = client.get(
        f"/watchdog/recommendations/{duplicate_card['recommendation_id']}"
    ).json()["recommendation"]
    assert duplicate_detail["status"] == "pending"

    # --- Cooldown expiry after all decisions re-opens the queue ----------
    decided_ids = {card["recommendation_id"], reject_card["recommendation_id"]}
    for other in cards:
        if other["recommendation_id"] in decided_ids:
            continue
        response = client.post(
            f"/watchdog/recommendations/{other['recommendation_id']}/reject",
            json={"actor": "ops-lead", "reason": "cooldown drill complete"},
        )
        assert response.status_code == 200, response.text
    scanned_at = datetime.fromisoformat(scan["scanned_at"].replace("Z", "+00:00"))
    future = (scanned_at + timedelta(minutes=31)).isoformat()
    third_response = client.post("/watchdog/scan", json={"now": future})
    assert third_response.status_code == 200, third_response.text
    third = third_response.json()
    assert third["queue_inserted"] >= len(cards)
    assert third["queue_deduped"] == 0
    assert third["recommendations_created"] == third["queue_inserted"]
    old_max = max(item["queue_id"] for item in scan["queue_items"])
    assert min(item["queue_id"] for item in third["queue_items"]) > old_max


def test_live_mode_approve_reaches_replay_evidence_join_fork(
    watchdog_env: dict[str, Any],
) -> None:
    database_url: str = watchdog_env["database_url"]
    _cleanup_watchdog(database_url)
    settings: Settings = watchdog_env["settings"]
    tmp: Path = watchdog_env["tmp"]
    runtime = ApiRuntime(
        settings,
        dataset=watchdog_env["dataset"],
        warehouse_path=watchdog_env["warehouse_path"],
        pdf_dir=watchdog_env["corpus_dir"],
        snapshot_dir=SNAPSHOT_DIR,
        cache_dir=tmp / "cache-live",
        eval_output_dir=tmp / "evals-live",
        chaos_report_path=tmp / "outputs" / "chaos_report-live.json",
        database_url=database_url,
    )
    replay_client = TestClient(create_app(settings, runtime=runtime))
    scan = replay_client.post("/watchdog/scan").json()
    live_card = scan["recommendations"][0]
    live_key = "admin-live-test-key"
    live_settings = settings.model_copy(
        update={
            "app_mode": "live",
            "admin_api_key": SecretStr(live_key),
        }
    )
    live_client = TestClient(create_app(live_settings, runtime=runtime))
    assert (
        live_client.post(
            f"/watchdog/recommendations/{live_card['recommendation_id']}/approve",
            json={"actor": "live-ops"},
        ).status_code
        == 401
    )
    live_response = live_client.post(
        f"/watchdog/recommendations/{live_card['recommendation_id']}/approve",
        json={"actor": "live-ops"},
        headers={"X-Admin-Key": live_key},
    )
    assert live_response.status_code == 200, live_response.text
    live_events = _parse_sse(live_response.text)
    assert not _by_type(live_events, "error")
    live_created = _by_type(live_events, "fork_created")[0]
    assert live_created["zero_recompute"] is True
    assert live_created["parent_branch_id"] == "v1"
    live_detail = live_client.get(
        f"/watchdog/recommendations/{live_card['recommendation_id']}",
        headers={"X-Admin-Key": live_key},
    ).json()["recommendation"]
    assert live_detail["status"] == "approved"
    assert live_detail["branch_id"] == live_created["branch_id"]


def test_concurrent_watchdog_scans_serialize_ewma_state(
    watchdog_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime: ApiRuntime = watchdog_env["runtime"]
    database_url: str = watchdog_env["database_url"]
    _cleanup_watchdog(database_url)
    original_collect = watchdog_service_module.collect_watchdog_observations
    barrier = threading.Barrier(2)

    def _synchronized_collect(*args: Any, **kwargs: Any) -> Any:
        observations = original_collect(*args, **kwargs)
        barrier.wait(timeout=20)
        return observations

    monkeypatch.setattr(
        watchdog_service_module,
        "collect_watchdog_observations",
        _synchronized_collect,
    )
    fixed_now = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)

    def _run_scan() -> Any:
        return WatchdogService(runtime).scan(now=fixed_now)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(_run_scan) for _ in range(2)]
        results = [future.result(timeout=30) for future in futures]
    inserted = sum(item.queue_inserted for item in results)
    assert inserted >= 4
    assert sum(item.queue_deduped for item in results) == inserted
    with connect(database_url) as conn:
        rows = conn.execute(
            "SELECT source, entity_id, metric, sample_count FROM watchdog.ewma_state"
        ).fetchall()
    assert len(rows) == 9
    assert all(int(row[3]) == 2 for row in rows)
