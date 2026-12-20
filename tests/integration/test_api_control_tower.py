"""E2E contract tests for the FastAPI SSE/PDF/Delta/Live-guard API (F4-01)."""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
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
from control_tower.evals.chaos import ChaosReport, ChaosScenarioResult
from control_tower.evals.metrics import AblationRow, EvalReport
from control_tower.evals.runner import contract_specs_from_ground_truth
from control_tower.lakehouse.ingest import run_pipeline
from control_tower.rag.ingest_pdfs import ingest_directory
from control_tower.synthetic.generator import generate_dataset
from control_tower.synthetic.pdf_factory import build_contract_corpus

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SNAPSHOT_DIR = PROJECT_ROOT / "data" / "external" / "snapshots"

_RAG_BACKUP_SQL = """
SELECT chunk_id, pdf_id, doc_type, entity_id, page_number, clause_id,
       section_title, content, char_start, char_end, bbox_json::text,
       embedding::text
FROM rag.contract_chunks
ORDER BY chunk_id
"""
_RAG_RESTORE_SQL = """
INSERT INTO rag.contract_chunks (
    chunk_id, pdf_id, doc_type, entity_id, page_number, clause_id,
    section_title, content, char_start, char_end, bbox_json, embedding
) VALUES (
    %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::vector
)
"""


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


def _events_by_type(
    events: list[dict[str, Any]],
    event_type: str,
) -> list[dict[str, Any]]:
    return [item["data"] for item in events if item["event"] == event_type]


def _cleanup_thread(database_url: str, thread_id: str) -> None:
    with connect(database_url) as conn, conn.cursor() as cur:
        cur.execute(
            "DELETE FROM erp.execution_ledger WHERE thread_id = %s", (thread_id,)
        )
        for table in ("checkpoint_writes", "checkpoint_blobs", "checkpoints"):
            cur.execute(
                f"DELETE FROM {table} WHERE thread_id = %s",  # noqa: S608
                (thread_id,),
            )
    conn.close()


@pytest.fixture(scope="module")
def api_env(tmp_path_factory: pytest.TempPathFactory) -> Iterator[dict[str, Any]]:
    database_url = Settings().database_url
    try:
        with psycopg.connect(database_url, connect_timeout=2):
            pass
    except psycopg.OperationalError as exc:
        pytest.skip(f"PostgreSQL unavailable at {database_url}: {exc}")

    with connect(database_url) as conn:
        apply_migrations(conn)
        conn.commit()
        rag_backup = [tuple(row) for row in conn.execute(_RAG_BACKUP_SQL).fetchall()]

    tmp = tmp_path_factory.mktemp("f401_api")
    dataset = generate_dataset()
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
    ingest_directory(corpus_dir, database_url=database_url)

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
            "database_url": database_url,
            "runtime": runtime,
            "app": app,
            "client": TestClient(app),
            "tmp": tmp,
        }
    finally:
        with connect(database_url) as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM rag.contract_chunks")
            if rag_backup:
                cur.executemany(_RAG_RESTORE_SQL, rag_backup)
        conn.close()


def test_health_incidents_network_pdf_png_and_bbox(api_env: dict[str, Any]) -> None:
    client: TestClient = api_env["client"]

    health = client.get("/health")
    assert health.status_code == 200
    body = health.json()
    assert body["status"] == "ok"
    assert body["app_mode"] == "replay"
    assert body["live_admin_key_required"] is False
    assert "ADMIN_API_KEY" not in health.text

    dev = client.get("/incidents", params={"split": "dev"})
    assert dev.status_code == 200
    dev_payload = dev.json()
    assert dev_payload["count"] == 30
    assert dev_payload["counts_by_split"] == {"dev": 30, "golden": 15}
    s1 = next(
        item for item in dev_payload["incidents"] if item["incident_id"] == "INC-F1-01"
    )
    assert s1["scenario_code"] == "S1"
    assert s1["family"] == "terminal_cascade"
    all_incidents = client.get("/incidents", params={"split": "all"}).json()
    assert all_incidents["count"] == 45

    detail = client.get("/incidents/INC-F1-01")
    assert detail.status_code == 200
    assert detail.json()["incident_id"] == "INC-F1-01"
    assert client.get("/incidents/INC-UNKNOWN").status_code == 404

    network = client.get("/network")
    assert network.status_code == 200
    net = network.json()
    assert net["counts"] == {
        "terminals": 5,
        "hubs": 3,
        "customers": 18,
        "nodes": 26,
        "edges": 67,
        "skus": 4,
    }
    assert len(net["nodes"]) == 26
    assert len(net["edges"]) == 67
    assert any(
        node["node_id"] == "CUST-IBERPLAST" and node["tier"] == "VIP"
        for node in net["nodes"]
    )
    assert any(
        sku["sku_id"] == "SOLV-IND-90" and sku["adr_class"] == 3 for sku in net["skus"]
    )
    assert net["bounds"]["min_latitude"] <= 37.605 <= net["bounds"]["max_latitude"]

    meta_response = client.get("/contracts/CTR-IBERPLAST-2026-ADD/page/4/metadata")
    assert meta_response.status_code == 200
    meta = meta_response.json()
    assert meta["pdf_id"] == "CTR-IBERPLAST-2026-ADD"
    assert meta["page_number"] == 4
    assert meta["page_count"] >= 4
    assert meta["width_px"] > 0 and meta["height_px"] > 0
    clause_72 = next(
        clause for clause in meta["clauses"] if clause["clause_id"] == "7.2"
    )
    x0, y0, x1, y1 = clause_72["bbox_json"]
    assert 0.0 <= x0 < x1 <= 1.0
    assert 0.0 <= y0 < y1 <= 1.0
    px0, py0, px1, py1 = clause_72["pixel_bbox"]
    assert 0 <= px0 < px1 <= meta["width_px"]
    assert 0 <= py0 < py1 <= meta["height_px"]
    assert "85,000" in clause_72["verbatim_quote"]

    png_response = client.get("/contracts/CTR-IBERPLAST-2026-ADD/page/4")
    assert png_response.status_code == 200
    assert png_response.headers["content-type"].startswith("image/png")
    assert png_response.content.startswith(b"\x89PNG\r\n\x1a\n")
    assert png_response.headers["X-PDF-SHA256"] == meta["pdf_sha256"]
    assert png_response.headers["X-Contract-Page-Number"] == "4"
    assert int(png_response.headers["X-Contract-Width-Px"]) == meta["width_px"]
    bbox_header = json.loads(png_response.headers["X-Contract-BBoxes"])
    assert any(item["clause_id"] == "7.2" for item in bbox_header)
    assert client.get("/contracts/CTR-UNKNOWN/page/1").status_code == 404
    assert client.get("/contracts/CTR-IBERPLAST-2026-ADD/page/999").status_code == 404


def test_sse_interrupt_time_travel_unlock_resume_and_commit(
    api_env: dict[str, Any],
) -> None:
    client: TestClient = api_env["client"]
    database_url: str = api_env["database_url"]
    thread_id = f"thread-f401-{uuid.uuid4().hex[:10]}"
    shipment_ids: list[str] = []
    try:
        # --- Baseline v1 run: parallel fan-out -> INFEASIBLE IIS -> interrupt ---
        run_response = client.post(
            "/incidents/INC-F5-01/run",
            json={"thread_id": thread_id},
        )
        assert run_response.status_code == 200
        assert run_response.headers["content-type"].startswith("text/event-stream")
        run_events = _parse_sse(run_response.text)
        run_stream_id = run_events[0]["data"]["stream_id"]
        assert run_stream_id
        assert {item["data"]["stream_id"] for item in run_events} == {run_stream_id}
        assert [item["data"]["seq"] for item in run_events] == list(
            range(1, len(run_events) + 1)
        )
        assert [item["id"] for item in run_events] == [
            f"{run_stream_id}:{item['data']['seq']}" for item in run_events
        ]
        assert all(item["event"] == item["data"]["event"] for item in run_events)
        started_nodes = [
            item["node"] for item in _events_by_type(run_events, "node_started")
        ]
        assert started_nodes.count("impact_sql_agent") == 1
        assert started_nodes.count("contracts_rag_agent") == 1
        assert "intake" in started_nodes
        contradictions = _events_by_type(run_events, "contradiction_detected")
        assert any(
            item["contradiction"]["severity"] == "CRITICAL"
            and item["contradiction"]["clause_id"] == "7.2"
            and item["contradiction"]["pdf_id"] == "CTR-IBERPLAST-2026-ADD"
            for item in contradictions
        )
        pareto = _events_by_type(run_events, "pareto_ready")
        assert pareto and pareto[0]["pareto_frontier"]["status"] == "INFEASIBLE"
        assert pareto[0]["sensitivity_report"]["iis"] is not None
        unlocks = _events_by_type(run_events, "unlock_moves_ready")
        assert unlocks
        spot_move = next(
            move
            for move in unlocks[0]["unlock_moves"]
            if move["move_type"] == "SPOT_CHARTER" and move["clause_id"] == "9.2"
        )
        assert spot_move["net_roi_eur"] > 0
        interrupts = _events_by_type(run_events, "interrupt_waiting")
        assert len(interrupts) == 1
        assert interrupts[0]["payload"]["idempotency_key"]
        assert interrupts[0]["payload"]["dry_run_diff"]["diff_sha256"]
        completed = _events_by_type(run_events, "run_completed")[-1]
        assert completed["outcome"] == "interrupted"
        assert completed["branch_id"] == "v1"

        pending = client.get(f"/incidents/INC-F5-01/hitl/{thread_id}")
        assert pending.status_code == 200
        assert (
            pending.json()["payload"]["idempotency_key"]
            == interrupts[0]["payload"]["idempotency_key"]
        )
        assert str(interrupts[0]["payload"]["idempotency_key"]).endswith(":INFEASIBLE")
        v1_state = client.get(
            f"/incidents/INC-F5-01/state/{thread_id}",
            params={"branch_id": "v1"},
        ).json()["state"]
        assert v1_state["dry_run_request"]["plan_id"] == "INFEASIBLE"
        assert v1_state["dry_run_diff"]["plan_id"] == "INFEASIBLE"
        assert v1_state["dry_run_diff"]["idempotency_key"].endswith(":INFEASIBLE")
        assert "Plan: None" not in v1_state["legal_notice_packet"]["notice_text"]

        # --- Fork 1: NL constraint banning Puertollano + rail, 0 SQL/RAG ---
        fork1_response = client.post(
            "/incidents/INC-F5-01/time-travel",
            json={
                "thread_id": thread_id,
                "nl_command": "No uses Puertollano ni transporte por ferrocarril",
            },
        )
        assert fork1_response.status_code == 200
        fork1_events = _parse_sse(fork1_response.text)
        fork1_stream_id = fork1_events[0]["data"]["stream_id"]
        assert fork1_stream_id != run_stream_id
        assert all(
            item["data"]["stream_id"] == fork1_stream_id for item in fork1_events
        )
        fork1_created = _events_by_type(fork1_events, "fork_created")[0]
        assert fork1_created["branch_id"] == "fork-1"
        assert fork1_created["parent_branch_id"] == "v1"
        assert fork1_created["zero_recompute"] is True
        fork1_nodes = [
            item["node"] for item in _events_by_type(fork1_events, "node_started")
        ]
        assert "constraint_parser" in fork1_nodes
        assert "optimizer" in fork1_nodes
        assert "impact_sql_agent" not in fork1_nodes
        assert "contracts_rag_agent" not in fork1_nodes
        fork1_pareto = _events_by_type(fork1_events, "pareto_ready")
        assert fork1_pareto[0]["pareto_frontier"]["status"] == "INFEASIBLE"
        assert _events_by_type(fork1_events, "interrupt_waiting")
        assert _events_by_type(fork1_events, "run_completed")[-1]["outcome"] == (
            "interrupted"
        )

        # --- Fork 2: one-click Spot Charter unlock rescues INFEASIBLE ---
        fork2_response = client.post(
            "/incidents/INC-F5-01/time-travel",
            json={
                "thread_id": thread_id,
                "structured_unlock_action": {
                    "move_type": "SPOT_CHARTER",
                    "unlock_id": spot_move["unlock_id"],
                    "clause_id": "9.2",
                },
            },
        )
        assert fork2_response.status_code == 200
        fork2_events = _parse_sse(fork2_response.text)
        fork2_created = _events_by_type(fork2_events, "fork_created")[0]
        assert fork2_created["branch_id"] == "fork-2"
        assert fork2_created["branch_kind"] == "unlock_move"
        fork2_nodes = [
            item["node"] for item in _events_by_type(fork2_events, "node_started")
        ]
        assert "impact_sql_agent" not in fork2_nodes
        assert "contracts_rag_agent" not in fork2_nodes
        fork2_pareto = _events_by_type(fork2_events, "pareto_ready")
        assert fork2_pareto[0]["pareto_frontier"]["status"] in {
            "OPTIMAL",
            "FEASIBLE",
        }
        fork2_interrupt = _events_by_type(fork2_events, "interrupt_waiting")[0]
        assert fork2_interrupt["payload"]["legal_notice_packet"]["notice_type"] == (
            "APPLY_WAIVER"
        )
        assert (
            fork2_interrupt["payload"]["legal_notice_packet"]["unlock_id"]
            == (spot_move["unlock_id"])
        )

        branches = client.get(f"/incidents/INC-F5-01/branches/{thread_id}")
        assert branches.status_code == 200
        branch_map = {item["branch_id"]: item for item in branches.json()["branches"]}
        assert {"v1", "fork-1", "fork-2"} <= set(branch_map)
        assert branch_map["fork-2"]["sql_executions"] == 1
        assert branch_map["fork-2"]["rag_executions"] == 1

        state_fork2 = client.get(
            f"/incidents/INC-F5-01/state/{thread_id}",
            params={"branch_id": "fork-2"},
        )
        assert state_fork2.status_code == 200
        state_payload = state_fork2.json()
        assert state_payload["state"]["applied_waivers"]
        assert state_payload["state"]["node_execution_counts"]["impact_sql_agent"] == 1
        assert state_payload["pending_interrupts"]

        # --- Resume fork-2 APPROVED -> idempotent ACID ERP commit ---
        resume_response = client.post(
            f"/incidents/INC-F5-01/hitl/{thread_id}/resume",
            json={
                "decision": "APPROVED",
                "actor": "ops-lead",
                "branch_id": "fork-2",
            },
        )
        assert resume_response.status_code == 200
        resume_events = _parse_sse(resume_response.text)
        resume_nodes = [
            item["node"] for item in _events_by_type(resume_events, "node_started")
        ]
        assert "hitl_approval" in resume_nodes
        assert "erp_executor" in resume_nodes
        committed = _events_by_type(resume_events, "erp_committed")
        assert len(committed) == 1
        receipt = committed[0]["receipt"]
        assert receipt["applied"] is True
        assert receipt["rows_affected"] >= 1
        assert (
            receipt["idempotency_key"] == fork2_interrupt["payload"]["idempotency_key"]
        )
        assert _events_by_type(resume_events, "run_completed")[-1]["outcome"] == (
            "committed"
        )
        with connect(database_url) as conn:
            ledger = conn.execute(
                "SELECT count(*) FROM erp.execution_ledger WHERE idempotency_key = %s",
                (receipt["idempotency_key"],),
            ).fetchone()
            assert ledger is not None and ledger[0] == 1

        committed_state = client.get(
            f"/incidents/INC-F5-01/state/{thread_id}",
            params={"branch_id": "fork-2"},
        ).json()
        dry_run_request = committed_state["state"]["dry_run_request"] or {}
        shipment_ids = [
            str(mutation["key"]["shipment_id"])
            for mutation in dry_run_request.get("mutations") or ()
            if mutation.get("table") == "erp.shipments"
        ]
        assert shipment_ids
        with connect(database_url) as conn:
            row = conn.execute(
                "SELECT status FROM erp.shipments WHERE shipment_id = %s",
                (shipment_ids[0],),
            ).fetchone()
            assert row is not None and row[0] == "REROUTED"

        # --- Resume fork-1 REJECTED -> no ERP mutation ---
        reject_response = client.post(
            f"/incidents/INC-F5-01/hitl/{thread_id}/resume",
            json={
                "decision": "REJECTED",
                "actor": "ops-reviewer",
                "branch_id": "fork-1",
            },
        )
        assert reject_response.status_code == 200
        reject_events = _parse_sse(reject_response.text)
        assert not _events_by_type(reject_events, "erp_committed")
        assert _events_by_type(reject_events, "run_completed")[-1]["outcome"] == (
            "rejected"
        )
        rejected_state = client.get(
            f"/incidents/INC-F5-01/state/{thread_id}",
            params={"branch_id": "fork-1"},
        ).json()
        assert rejected_state["state"]["hitl_decision"]["decision"] == "REJECTED"
        assert rejected_state["state"].get("erp_execution") is None

        # A second resume on a completed branch is rejected with 409.
        again = client.post(
            f"/incidents/INC-F5-01/hitl/{thread_id}/resume",
            json={"decision": "APPROVED", "actor": "ops-lead", "branch_id": "fork-1"},
        )
        assert again.status_code == 409
    finally:
        with connect(database_url) as conn, conn.cursor() as cur:
            if shipment_ids:
                cur.execute(
                    "UPDATE erp.shipments SET status = 'PLANNED' "
                    "WHERE shipment_id = ANY(%s::text[])",
                    (shipment_ids,),
                )
        conn.close()
        _cleanup_thread(database_url, thread_id)


def test_lakehouse_delta_diff_ablation_and_chaos(
    api_env: dict[str, Any],
) -> None:
    client: TestClient = api_env["client"]
    runtime: ApiRuntime = api_env["runtime"]

    delta_response = client.get("/lakehouse/delta-diff")
    assert delta_response.status_code == 200
    delta = delta_response.json()
    assert delta["versions"] == [0, 1, 2]
    assert delta["latest_version"] == 2
    transitions = {
        (item["from_version"], item["to_version"]): item
        for item in delta["transitions"]
    }
    assert set(transitions) == {(0, 1), (1, 2)}
    v0_v1 = {table["table_name"]: table for table in transitions[(0, 1)]["tables"]}
    assert v0_v1["external_dgt_incidents_raw"]["added_rows"] == 793
    assert v0_v1["external_fuel_prices_raw"]["added_rows"] == 8
    v1_v2 = {table["table_name"]: table for table in transitions[(1, 2)]["tables"]}
    assert len(v1_v2["telemetry_events_raw"]["changed_keys"]) == 12
    assert v1_v2["erp_orders_raw"]["added_rows"] == 2
    quarantine = delta["quarantine"]
    assert quarantine["available"] is True
    assert quarantine["healthy"] is True
    assert quarantine["coverage_pct"] == 100.0
    assert quarantine["injected_expected_records"] == 8
    assert quarantine["injected_quarantined_records"] == 8
    assert quarantine["corrupt_negative_stock_value_t"] == -450.0
    assert quarantine["phantom_shortfall_tonnes"] == 450.0
    assert quarantine["would_trigger_phantom_infeasible"] is True
    assert quarantine["prevented_misallocation_eur"] == 184_200.0
    assert delta["healthy"] is True

    assert (
        client.get("/lakehouse/quarantine").json()["phantom_shortfall_tonnes"] == 450.0
    )
    q_records = client.get("/lakehouse/quarantine/records", params={"limit": 50})
    assert q_records.status_code == 200
    q_payload = q_records.json()
    assert q_payload["available"] is True
    assert q_payload["total_count"] >= 8
    assert q_payload["returned_count"] == len(q_payload["records"])
    assert any(
        row["rejection_rule"] == "negative_stock" for row in q_payload["records"]
    )
    filtered = client.get(
        "/lakehouse/quarantine/records",
        params={"rejection_rule": "negative_stock"},
    )
    assert filtered.status_code == 200
    assert filtered.json()["filtered_count"] >= 1
    assert all(
        row["rejection_rule"] == "negative_stock" for row in filtered.json()["records"]
    )
    medallion = client.get("/lakehouse/medallion")
    assert medallion.status_code == 200
    m_payload = medallion.json()
    assert m_payload["available"] is True
    assert [layer["layer"] for layer in m_payload["layers"]] == [
        "bronze",
        "silver",
        "gold",
    ]
    assert m_payload["latest_delta_version"] == 2
    assert all(layer["table_count"] > 0 for layer in m_payload["layers"])
    health = client.get("/lakehouse/health")
    assert health.status_code == 200
    assert health.json()["healthy"] is True
    feeds = client.get("/lakehouse/feeds")
    assert feeds.status_code == 200
    assert {feed["feed"] for feed in feeds.json()["feeds"]} == {
        "miteco_fuel_prices",
        "open_meteo_weather",
        "osrm_routes",
        "dgt_datex2",
        "ree_redata_grid",
    }

    missing_ablation = client.get("/ablation")
    assert missing_ablation.status_code == 200
    assert missing_ablation.json()["available"] is False
    assert missing_ablation.json()["rows"] == []

    ablation_dir = runtime.eval_output_dir
    ablation_dir.mkdir(parents=True, exist_ok=True)
    rows = [
        AblationRow(
            engine="jev",
            display_name="TypeSafe Jev (System 1)",
            requested_engine="jev",
            effective_engines=("jev",),
            decisions=2,
            gate_latency_p95_ms=118.5,
            cost_eur_per_100_incidents=0.01,
            contradiction_f1=1.0,
            brier_score=0.02,
            ece=0.01,
            calibration_samples=2,
        ),
        AblationRow(
            engine="deepseek",
            display_name="DeepSeek (System 2)",
            requested_engine="llm",
            effective_engines=("llm",),
            decisions=2,
            gate_latency_p95_ms=860.0,
            cost_eur_per_100_incidents=1.2,
            contradiction_f1=1.0,
            brier_score=0.09,
            ece=0.05,
            calibration_samples=2,
        ),
    ]
    (ablation_dir / "ablation_dev.json").write_text(
        json.dumps([row.model_dump(mode="json") for row in rows]),
        encoding="utf-8",
    )
    (ablation_dir / "eval_dev.json").write_text(
        EvalReport(
            split="dev",
            seed=202701,
            incidents_total=30,
            incidents_evaluated=1,
            elapsed_seconds=1.0,
            metrics=(),
            all_passed=True,
        ).model_dump_json(),
        encoding="utf-8",
    )
    ablation_response = client.get("/ablation", params={"split": "dev"})
    assert ablation_response.status_code == 200
    ablation = ablation_response.json()
    assert ablation["available"] is True
    assert ablation["all_passed"] is True
    assert {row["engine"] for row in ablation["rows"]} == {"jev", "deepseek"}
    assert (
        next(row for row in ablation["rows"] if row["engine"] == "jev")[
            "gate_latency_p95_ms"
        ]
        == 118.5
    )

    assert client.get("/chaos").status_code == 404
    chaos_report = ChaosReport(
        generated_at=datetime.now(tz=UTC),
        seed=202701,
        total=6,
        passed=6,
        failed=0,
        all_passed=True,
        duration_ms=123.4,
        scenarios=tuple(
            ChaosScenarioResult(
                scenario_id=f"CH-0{index}",
                title=f"Scenario {index}",
                fault_injected="fault",
                acceptance="pass",
                status="PASS",
                passed=True,
                duration_ms=1.0,
                summary="ok",
                evidence={"ok": True},
            )
            for index in range(1, 7)
        ),
    )
    runtime.chaos_report_path.parent.mkdir(parents=True, exist_ok=True)
    runtime.chaos_report_path.write_text(
        chaos_report.model_dump_json(),
        encoding="utf-8",
    )
    chaos_response = client.get("/chaos")
    assert chaos_response.status_code == 200
    assert chaos_response.json()["all_passed"] is True
    assert chaos_response.json()["total"] == 6


def test_live_mode_blocks_missing_and_wrong_admin_key(tmp_path: Path) -> None:
    admin_key = "live-admin-key-0123456789abcdef"
    live_settings = Settings(
        app_mode="live",
        admin_api_key=SecretStr(admin_key),
        database_url=(
            "postgresql://control_tower:Sup3rS3cur3DbPass2026"
            "@localhost:5432/control_tower"
        ),
    )
    runtime = ApiRuntime(live_settings, cache_dir=tmp_path / "cache")
    client = TestClient(create_app(live_settings, runtime=runtime))

    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["app_mode"] == "live"
    assert health.json()["live_admin_key_required"] is True

    missing = client.get("/incidents")
    assert missing.status_code == 401
    assert missing.json()["detail"] == "X-Admin-Key header required in Live mode"
    wrong = client.get("/incidents", headers={"X-Admin-Key": "wrong-key"})
    assert wrong.status_code == 403
    assert wrong.json()["detail"] == "Invalid X-Admin-Key"
    non_ascii = client.get(
        "/incidents",
        headers={b"X-Admin-Key": b"clave-\xf1-no-valida"},
    )
    assert non_ascii.status_code == 403
    assert non_ascii.json()["detail"] == "Invalid X-Admin-Key"
    assert admin_key not in missing.text
    assert admin_key not in wrong.text
    assert client.get("/network").status_code == 401
    assert (
        client.post(
            "/incidents/INC-F1-01/run",
            json={"thread_id": "thread-live-blocked"},
        ).status_code
        == 401
    )

    authorized = client.get("/incidents", headers={"X-Admin-Key": admin_key})
    assert authorized.status_code == 200
    assert authorized.json()["count"] == 30


def test_empty_delta_log_does_not_fabricate_versions(tmp_path: Path) -> None:
    settings = Settings(
        delta_root=tmp_path / "delta",
        external_feeds_mode="snapshot",
    )
    (tmp_path / "delta" / "bronze").mkdir(parents=True)
    runtime = ApiRuntime(settings, cache_dir=tmp_path / "cache")
    client = TestClient(create_app(settings, runtime=runtime))

    response = client.get("/lakehouse/delta-diff")
    assert response.status_code == 200
    payload = response.json()
    assert payload["versions"] == []
    assert payload["latest_version"] is None
    assert payload["healthy"] is False
    assert payload["quarantine"]["available"] is False


def test_cors_origins_come_from_settings(tmp_path: Path) -> None:
    settings = Settings(
        delta_root=tmp_path / "delta",
        cors_allowed_origins="https://tower.example.com/, https://staging.example.com",
    )
    runtime = ApiRuntime(
        settings,
        warehouse_path=tmp_path / "missing.duckdb",
        eval_output_dir=tmp_path / "evals",
        chaos_report_path=tmp_path / "chaos.json",
    )
    client = TestClient(create_app(settings, runtime=runtime))

    allowed = client.get("/health", headers={"Origin": "https://tower.example.com"})
    assert allowed.status_code == 200
    assert (
        allowed.headers.get("access-control-allow-origin")
        == "https://tower.example.com"
    )

    blocked = client.get("/health", headers={"Origin": "https://evil.example.com"})
    assert blocked.status_code == 200
    assert "access-control-allow-origin" not in blocked.headers
