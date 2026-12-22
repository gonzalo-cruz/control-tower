"""E2E: read-only Ops Copilot, pgvector memory, node audit replay & branch GC."""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient

from control_tower.api.main import create_app
from control_tower.api.runtime import DEFAULT_REPLAY_DIR, ApiRuntime
from control_tower.config import Settings
from control_tower.db.postgres import apply_migrations, connect
from control_tower.db.seed import seed_erp_postgres
from control_tower.rag.ingest_pdfs import ingest_directory
from control_tower.synthetic.generator import generate_dataset
from control_tower.synthetic.pdf_factory import (
    build_contract_corpus,
    default_contract_specs,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
S1_INCIDENT_ID = "INC-F1-01"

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
        if line.startswith("event: "):
            current["event"] = line[7:]
        elif line.startswith("data: "):
            current["data"] = json.loads(line[6:])
    if current:
        events.append(current)
    return events


def _events_by_type(events: list[dict[str, Any]], name: str) -> list[dict[str, Any]]:
    return [item["data"] for item in events if item["event"] == name]


def _cleanup_ops_rows(database_url: str) -> None:
    with connect(database_url) as conn:
        conn.execute("DELETE FROM memory.incidents WHERE thread_id LIKE 'v21-cop-%'")
        conn.execute("DELETE FROM memory.decisions WHERE thread_id LIKE 'v21-cop-%'")
        conn.execute(
            "DELETE FROM memory.carrier_reliability "
            "WHERE carrier_id LIKE 'CARRIER-V21-%'"
        )
        conn.execute("DELETE FROM audit.node_runs WHERE thread_id LIKE 'v21-cop-%'")
        conn.commit()


@pytest.fixture(scope="module")
def ops_env(tmp_path_factory: pytest.TempPathFactory) -> Iterator[dict[str, Any]]:
    database_url = Settings().database_url
    try:
        with psycopg.connect(database_url, connect_timeout=2):
            pass
    except psycopg.OperationalError as exc:
        pytest.skip(f"PostgreSQL unavailable at {database_url}: {exc}")
    with connect(database_url) as conn:
        apply_migrations(conn)
        conn.commit()
        orders = conn.execute("SELECT COUNT(*) FROM erp.orders").fetchone()
        rag_backup = [tuple(row) for row in conn.execute(_RAG_BACKUP_SQL).fetchall()]
    dataset = generate_dataset()
    if orders is None or int(orders[0]) == 0:
        seed_erp_postgres(dataset=dataset, database_url=database_url)
    _cleanup_ops_rows(database_url)
    tmp = tmp_path_factory.mktemp("v21_ops_copilot")
    corpus_dir = tmp / "contracts"
    build_contract_corpus(corpus_dir, default_contract_specs())
    ingest_directory(corpus_dir, database_url=database_url)
    settings = Settings(
        delta_root=tmp / "delta",
        external_feeds_mode="snapshot",
        copilot_rate_limit_per_minute=50,
        rate_limit_requests_per_minute=1000,
        addendum_watch_dir=tmp / "inbox",
        addendum_watch_state_file=tmp / "state.json",
    )
    runtime = ApiRuntime(
        settings,
        dataset=dataset,
        warehouse_path=tmp / "control_tower.duckdb",
        pdf_dir=corpus_dir,
        cache_dir=tmp / "cache",
        eval_output_dir=tmp / "evals",
        chaos_report_path=tmp / "outputs" / "chaos_report.json",
        replay_dir=DEFAULT_REPLAY_DIR,
        database_url=database_url,
    )
    app = create_app(settings, runtime=runtime)
    try:
        yield {
            "client": TestClient(app),
            "runtime": runtime,
            "database_url": database_url,
            "settings": settings,
            "tmp": tmp,
        }
    finally:
        _cleanup_ops_rows(database_url)
        with connect(database_url) as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM rag.contract_chunks")
            if rag_backup:
                cur.executemany(_RAG_RESTORE_SQL, rag_backup)
        conn.close()


def _count_orders(database_url: str) -> int:
    with connect(database_url) as conn:
        row = conn.execute("SELECT COUNT(*) FROM erp.orders").fetchone()
    return int(row[0]) if row is not None else 0


def test_ops_copilot_readonly_tools_state_sse_db_lineage_contracts_and_rate_limit(
    ops_env: dict[str, Any],
) -> None:
    client: TestClient = ops_env["client"]
    runtime: ApiRuntime = ops_env["runtime"]
    database_url: str = ops_env["database_url"]

    tools = client.get("/copilot/tools")
    assert tools.status_code == 200
    tool_names = {item["name"] for item in tools.json()["tools"]}
    assert tool_names == {
        "get_incident_state",
        "get_sse_events",
        "query_db",
        "get_lineage",
        "search_contracts",
        "search_memory",
    }

    thread_id = f"v21-cop-{uuid.uuid4().hex[:10]}"
    run = client.post(f"/incidents/{S1_INCIDENT_ID}/run", json={"thread_id": thread_id})
    assert run.status_code == 200
    run_events = _parse_sse(run.text)
    assert not _events_by_type(run_events, "error")
    assert _events_by_type(run_events, "pareto_ready")[0]["plan_status"] == "OPTIMAL"

    state_resp = client.post(
        "/copilot/ask",
        json={
            "question": f"What is the state of thread {thread_id}?",
            "incident_id": S1_INCIDENT_ID,
            "thread_id": thread_id,
        },
    )
    assert state_resp.status_code == 200, state_resp.text
    state_body = state_resp.json()
    assert state_body["read_only"] is True
    assert state_body["tool_calls"][0]["tool"] == "get_incident_state"
    assert state_body["tool_calls"][0]["ok"] is True
    assert state_body["tool_calls"][0]["result"]["plan_status"] == "OPTIMAL"
    assert state_body["tool_calls"][0]["result"]["thread_id"] == thread_id

    sse_resp = client.post(
        "/copilot/ask",
        json={
            "question": f"show the SSE event timeline for thread {thread_id}",
            "incident_id": S1_INCIDENT_ID,
            "thread_id": thread_id,
        },
    )
    assert sse_resp.status_code == 200
    sse_tool = sse_resp.json()["tool_calls"][0]
    assert sse_tool["tool"] == "get_sse_events"
    assert sse_tool["ok"] is True
    assert sse_tool["result"]["event_count"] > 0
    event_names = {item["event"] for item in sse_tool["result"]["events"]}
    assert "pareto_ready" in event_names
    assert "interrupt_waiting" in event_names

    db_resp = client.post(
        "/copilot/ask",
        json={
            "question": "Count customers",
            "tool": "query_db",
            "arguments": {"sql": "SELECT COUNT(*) AS total FROM erp.customers"},
        },
    )
    assert db_resp.status_code == 200
    db_tool = db_resp.json()["tool_calls"][0]
    assert db_tool["ok"] is True
    assert db_tool["result"]["read_only"] is True
    assert db_tool["result"]["rows"][0]["total"] > 0

    lineage_resp = client.post(
        "/copilot/ask",
        json={
            "question": f"show me the lineage for thread {thread_id}",
            "incident_id": S1_INCIDENT_ID,
            "thread_id": thread_id,
        },
    )
    assert lineage_resp.status_code == 200
    lineage_tool = lineage_resp.json()["tool_calls"][0]
    assert lineage_tool["tool"] == "get_lineage"
    assert lineage_tool["ok"] is True
    assert "medallion" in lineage_tool["result"]
    assert "delta" in lineage_tool["result"]
    assert "audit" in lineage_tool["result"]

    contract_resp = client.post(
        "/copilot/ask",
        json={"question": "Which clause defines Force Majeure wave height?"},
    )
    assert contract_resp.status_code == 200, contract_resp.text
    contract_body = contract_resp.json()
    contract_tool = contract_body["tool_calls"][0]
    assert contract_tool["tool"] == "search_contracts"
    assert contract_tool["ok"] is True
    assert contract_tool["result"]["verified_count"] >= 1
    assert contract_body["citations"]
    assert all(citation["verified"] is True for citation in contract_body["citations"])
    assert any(
        citation["clause_id"] == "11.3" for citation in contract_body["citations"]
    )
    assert "Read-only Ops Copilot" in contract_body["answer"]

    # Write SQL is refused before touching PostgreSQL.
    orders_before = _count_orders(database_url)
    for payload in (
        {"question": "DELETE FROM erp.orders", "tool": "query_db"},
        {
            "question": "attempt write",
            "tool": "query_db",
            "arguments": {
                "sql": "WITH d AS (DELETE FROM erp.orders RETURNING 1) SELECT * FROM d"
            },
        },
        {
            "question": "multi statement",
            "tool": "query_db",
            "arguments": {"sql": "SELECT 1; DROP TABLE erp.orders"},
        },
    ):
        refused = client.post("/copilot/ask", json=payload)
        assert refused.status_code == 200
        body = refused.json()
        tool = body["tool_calls"][0]
        assert tool["ok"] is False
        assert tool["read_only"] is True
        assert (
            "forbidden" in (tool["error"] or "").lower()
            or "allowed" in (tool["error"] or "").lower()
        )
        assert "no write sql executed" in body["answer"].lower()
    assert _count_orders(database_url) == orders_before

    # HITL decision automatically lands in pgvector decision memory.
    resume = client.post(
        f"/incidents/{S1_INCIDENT_ID}/hitl/{thread_id}/resume",
        json={
            "decision": "REJECTED",
            "actor": "v21-reviewer",
            "notes": "reject for memory test",
            "branch_id": "v1",
        },
    )
    assert resume.status_code == 200
    assert not _events_by_type(_parse_sse(resume.text), "error")

    memory_resp = client.post(
        "/ops/memory/search",
        json={
            "query": "rejected decision for INC-F1-01",
            "kinds": ["decision", "incident"],
            "incident_id": S1_INCIDENT_ID,
            "limit": 10,
        },
    )
    assert memory_resp.status_code == 200
    memory_body = memory_resp.json()
    assert memory_body["count"] >= 2
    kinds = {hit["kind"] for hit in memory_body["hits"]}
    assert {"incident", "decision"} <= kinds
    rejected = next(
        hit
        for hit in memory_body["hits"]
        if hit["kind"] == "decision" and hit["structured"].get("decision") == "REJECTED"
    )
    assert "reject for memory test" in rejected["summary"]

    carrier = runtime.memory.remember_carrier_reliability(
        carrier_id="CARRIER-V21-TEST",
        carrier_name="V21 Test Carrier",
        total_shipments=10,
        on_time_shipments=7,
        delayed_shipments=2,
        disrupted_shipments=1,
        incident_id=S1_INCIDENT_ID,
        summary="carrier CARRIER-V21-TEST reliability 0.80",
    )
    assert carrier.kind == "carrier_reliability"
    carriers = client.get(
        "/ops/memory/carriers", params={"carrier_id": "CARRIER-V21-TEST"}
    )
    assert carriers.status_code == 200
    assert carriers.json()["count"] == 1
    assert carriers.json()["carriers"][0]["carrier_id"] == "CARRIER-V21-TEST"

    memory_copilot = client.post(
        "/copilot/ask",
        json={"question": "What is the carrier reliability history?"},
    )
    assert memory_copilot.status_code == 200
    memory_tool = memory_copilot.json()["tool_calls"][0]
    assert memory_tool["tool"] == "search_memory"
    assert memory_tool["ok"] is True
    assert memory_tool["result"]["count"] >= 1
    assert memory_tool["result"].get("carrier_reliability_summary")

    # Dedicated per-client Copilot rate limit returns 429 with Retry-After.
    limited_settings = ops_env["settings"].model_copy(
        update={"copilot_rate_limit_per_minute": 2}
    )
    limited_runtime = ApiRuntime(
        limited_settings,
        dataset=runtime.dataset,
        warehouse_path=ops_env["tmp"] / "rate-limit.duckdb",
        pdf_dir=runtime.pdf_dir,
        replay_dir=DEFAULT_REPLAY_DIR,
        database_url=database_url,
    )
    limited_client = TestClient(create_app(limited_settings, runtime=limited_runtime))
    for _ in range(2):
        allowed = limited_client.post(
            "/copilot/ask",
            json={"question": "status", "incident_id": S1_INCIDENT_ID},
        )
        assert allowed.status_code == 200
    blocked = limited_client.post(
        "/copilot/ask",
        json={"question": "status", "incident_id": S1_INCIDENT_ID},
    )
    assert blocked.status_code == 429
    assert blocked.headers["Retry-After"]
    assert "rate limit" in blocked.json()["detail"].lower()


def test_node_audit_replay_by_node_and_branch_gc_e2e(
    ops_env: dict[str, Any],
) -> None:
    client: TestClient = ops_env["client"]
    thread_id = f"v21-cop-{uuid.uuid4().hex[:10]}"
    run = client.post(f"/incidents/{S1_INCIDENT_ID}/run", json={"thread_id": thread_id})
    assert run.status_code == 200
    assert not _events_by_type(_parse_sse(run.text), "error")

    baseline_audit = client.get(
        "/ops/audit/runs",
        params={
            "incident_id": S1_INCIDENT_ID,
            "thread_id": thread_id,
            "branch_id": "v1",
        },
    )
    assert baseline_audit.status_code == 200, baseline_audit.text
    baseline_body = baseline_audit.json()
    assert baseline_body["count"] >= 8
    baseline_runs = baseline_body["runs"]
    nodes = {item["node_name"] for item in baseline_runs}
    assert {"impact_sql_agent", "contracts_rag_agent", "optimizer"} <= nodes
    assert "hitl_approval" in nodes
    for item in baseline_runs:
        assert isinstance(item["input"], dict)
        assert isinstance(item["output"], dict)
        assert len(item["prompt_hash"]) == 64
        assert len(item["input_sha256"]) == 64
        assert len(item["output_sha256"]) == 64
        assert item["cost_eur"] == 0.0
        assert item["latency_ms"] >= 0.0
    hitl_run = next(
        item for item in baseline_runs if item["node_name"] == "hitl_approval"
    )
    assert hitl_run["status"] == "interrupted"
    assert baseline_body["total_cost_eur"] == 0.0

    fork = client.post(
        f"/incidents/{S1_INCIDENT_ID}/time-travel",
        json={
            "thread_id": thread_id,
            "nl_command": "No uses el almacen de Valencia",
        },
    )
    assert fork.status_code == 200
    assert not _events_by_type(_parse_sse(fork.text), "error")

    fork_audit = client.get(
        f"/incidents/{S1_INCIDENT_ID}/audit/{thread_id}",
        params={"branch_id": "fork-1"},
    )
    assert fork_audit.status_code == 200, fork_audit.text
    fork_body = fork_audit.json()
    assert fork_body["count"] >= 4
    fork_nodes = {item["node_name"] for item in fork_body["runs"]}
    assert {"constraint_parser", "optimizer", "verifier_guardrail"} <= fork_nodes
    assert "impact_sql_agent" not in fork_nodes
    assert "contracts_rag_agent" not in fork_nodes
    assert all(item["branch_id"] == "fork-1" for item in fork_body["runs"])
    assert all(len(item["prompt_hash"]) == 64 for item in fork_body["runs"])

    second_fork = client.post(
        f"/incidents/{S1_INCIDENT_ID}/time-travel",
        json={
            "thread_id": thread_id,
            "parent_branch_id": "v1",
            "nl_command": "No uses el almacen de Valencia",
        },
    )
    assert second_fork.status_code == 200
    assert not _events_by_type(_parse_sse(second_fork.text), "error")
    branches_before = client.get(f"/incidents/{S1_INCIDENT_ID}/branches/{thread_id}")
    assert branches_before.status_code == 200
    assert {item["branch_id"] for item in branches_before.json()["branches"]} == {
        "v1",
        "fork-1",
        "fork-2",
    }

    dry_run = client.post(
        "/ops/branches/gc",
        json={"thread_id": thread_id, "keep_latest": 1, "dry_run": True},
    )
    assert dry_run.status_code == 200, dry_run.text
    dry_result = dry_run.json()["results"][0]
    assert dry_result["removed_branches"] == ["fork-1"]
    assert "v1" in dry_result["kept_branches"]
    assert "fork-2" in dry_result["kept_branches"]
    branches_after_dry = client.get(
        f"/incidents/{S1_INCIDENT_ID}/branches/{thread_id}"
    ).json()["branches"]
    assert len(branches_after_dry) == 3

    actual = client.post(
        "/ops/branches/gc",
        json={"thread_id": thread_id, "keep_latest": 1},
    )
    assert actual.status_code == 200
    assert actual.json()["results"][0]["removed_branches"] == ["fork-1"]
    branches_after = client.get(
        f"/incidents/{S1_INCIDENT_ID}/branches/{thread_id}"
    ).json()["branches"]
    assert {item["branch_id"] for item in branches_after} == {"v1", "fork-2"}
