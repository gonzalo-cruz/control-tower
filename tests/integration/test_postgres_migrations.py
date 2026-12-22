"""Idempotent migration and round-trip tests against a real PostgreSQL+pgvector."""

from __future__ import annotations

import hashlib
import json
import os
from decimal import Decimal

import psycopg
import pytest

from control_tower.db.postgres import (
    apply_migrations,
    connect,
    get_applied_migrations,
    migration_files,
)

DEFAULT_TEST_URL = (
    "postgresql://control_tower:control_tower@localhost:5432/control_tower"
)
EXPECTED_MIGRATIONS = [
    "001_erp_schema.sql",
    "002_rag_pgvector.sql",
    "003_audit.sql",
    "004_watchdog.sql",
    "005_ops_copilot_memory_audit.sql",
]


@pytest.fixture(scope="module")
def db_url() -> str:
    url = os.environ.get("DATABASE_URL", DEFAULT_TEST_URL)
    try:
        with psycopg.connect(url, connect_timeout=2):
            pass
    except psycopg.OperationalError as exc:
        pytest.skip(f"PostgreSQL unavailable at {url}: {exc}")
    return url


@pytest.fixture(scope="module")
def applied(db_url: str) -> tuple[list[str], list[str]]:
    with connect(db_url, autocommit=True) as conn:
        first = apply_migrations(conn)
        second = apply_migrations(conn)
        stored = list(get_applied_migrations(conn))
    assert sorted(stored) == EXPECTED_MIGRATIONS
    return first, second


def test_apply_migrations_is_idempotent(applied: tuple[list[str], list[str]]) -> None:
    _first, second = applied
    assert second == []


def test_sql_files_are_independently_idempotent(db_url: str) -> None:
    with connect(db_url, autocommit=True) as conn:
        for path in migration_files():
            conn.execute(path.read_text(encoding="utf-8"))

    with connect(db_url, autocommit=True) as conn:
        rows = conn.execute(
            "SELECT table_schema, table_name FROM information_schema.tables "
            "WHERE table_schema IN ('erp', 'rag', 'audit', 'watchdog')"
        ).fetchall()
        tables = {(str(row[0]), str(row[1])) for row in rows}

    assert {
        ("erp", "customers"),
        ("erp", "orders"),
        ("erp", "shipments"),
        ("erp", "allocations"),
        ("erp", "inventory"),
        ("erp", "execution_ledger"),
        ("rag", "contract_chunks"),
        ("audit", "events"),
        ("audit", "hitl_decisions"),
        ("watchdog", "ewma_state"),
        ("watchdog", "queue_items"),
        ("watchdog", "recommendations"),
    } <= tables


def test_schema_contract_columns_indexes_and_extension(db_url: str) -> None:
    with connect(db_url, autocommit=True) as conn:
        ledger_cols = {
            str(row[0])
            for row in conn.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = 'erp' AND table_name = 'execution_ledger'"
            ).fetchall()
        }
        rag_cols = {
            str(row[0])
            for row in conn.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = 'rag' AND table_name = 'contract_chunks'"
            ).fetchall()
        }
        indexdefs = [
            str(row[0])
            for row in conn.execute(
                "SELECT indexdef FROM pg_indexes "
                "WHERE schemaname = 'rag' AND tablename = 'contract_chunks'"
            ).fetchall()
        ]
        ext = conn.execute(
            "SELECT extversion FROM pg_extension WHERE extname = 'vector'"
        ).fetchone()

    assert {
        "idempotency_key",
        "incident_id",
        "thread_id",
        "branch_id",
        "selected_plan",
        "diff_sha256",
        "legal_notice_sha256",
        "rows_affected",
        "executed_by",
        "executed_at",
    } <= ledger_cols
    assert {
        "chunk_id",
        "pdf_id",
        "doc_type",
        "entity_id",
        "page_number",
        "clause_id",
        "section_title",
        "content",
        "char_start",
        "char_end",
        "bbox_json",
        "fts",
        "embedding",
    } <= rag_cols
    assert any("USING gin" in d and "(fts)" in d for d in indexdefs)
    assert any("USING hnsw" in d and "vector_cosine_ops" in d for d in indexdefs)
    assert ext is not None


def test_erp_round_trip_and_ledger_idempotency(db_url: str) -> None:
    diff_sha = hashlib.sha256(b"diff-payload").hexdigest()
    legal_sha = hashlib.sha256(b"legal-notice").hexdigest()
    with connect(db_url) as conn:
        try:
            conn.execute(
                "INSERT INTO erp.customers (customer_id, name, tier, city, "
                "latitude, longitude, sla_penalty_eur_per_hour, "
                "stoppage_cliff_eur, stoppage_threshold_hours) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    "CUST-RT-1",
                    "Synthetic Tier Test",
                    "VIP",
                    "Valencia",
                    39.4699,
                    -0.3763,
                    3400.00,
                    85000.00,
                    36,
                ),
            )
            conn.execute(
                "INSERT INTO erp.orders (order_id, customer_id, sku_id, "
                "quantity_t, due_at) VALUES (%s, %s, %s, %s, now())",
                ("ORD-RT-1", "CUST-RT-1", "PP-HOMO-25", 42.5),
            )
            conn.execute(
                "INSERT INTO erp.shipments (shipment_id, order_id, "
                "origin_node_id, destination_node_id, mode, sku_id, quantity_t) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (
                    "SHP-RT-1",
                    "ORD-RT-1",
                    "TERM-CAR",
                    "HUB-VAL",
                    "RAIL",
                    "PP-HOMO-25",
                    42.5,
                ),
            )
            conn.execute(
                "INSERT INTO erp.allocations (allocation_id, order_id, "
                "shipment_id, node_id, sku_id, quantity_t) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                (
                    "ALL-RT-1",
                    "ORD-RT-1",
                    "SHP-RT-1",
                    "HUB-VAL",
                    "PP-HOMO-25",
                    42.5,
                ),
            )
            conn.execute(
                "INSERT INTO erp.inventory (node_id, sku_id, quantity_t) "
                "VALUES (%s, %s, %s)",
                ("HUB-RT-VAL", "PP-HOMO-25", 120.0),
            )
            conn.execute(
                "INSERT INTO erp.execution_ledger (idempotency_key, "
                "incident_id, thread_id, branch_id, selected_plan, "
                "diff_sha256, legal_notice_sha256, rows_affected, executed_by) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    "INC-RT-1:fork-2:plan-a",
                    "INC-RT-1",
                    "thread-rt",
                    "fork-2",
                    "plan-a",
                    diff_sha,
                    legal_sha,
                    2,
                    "operator",
                ),
            )

            customer = conn.execute(
                "SELECT tier, sla_penalty_eur_per_hour, stoppage_cliff_eur "
                "FROM erp.customers WHERE customer_id = %s",
                ("CUST-RT-1",),
            ).fetchone()
            order = conn.execute(
                "SELECT quantity_t FROM erp.orders WHERE order_id = %s",
                ("ORD-RT-1",),
            ).fetchone()
            ledger = conn.execute(
                "SELECT selected_plan, diff_sha256, legal_notice_sha256, "
                "rows_affected FROM erp.execution_ledger "
                "WHERE idempotency_key = %s",
                ("INC-RT-1:fork-2:plan-a",),
            ).fetchone()

            assert customer is not None
            assert customer[0] == "VIP"
            assert customer[1] == Decimal("3400.00")
            assert customer[2] == Decimal("85000.00")
            assert order is not None
            assert order[0] == Decimal("42.5")
            assert ledger is not None
            assert ledger[0] == "plan-a"
            assert ledger[1] == diff_sha
            assert ledger[2] == legal_sha
            assert ledger[3] == 2

            duplicate = conn.execute(
                "INSERT INTO erp.execution_ledger (idempotency_key, "
                "incident_id, thread_id, branch_id, selected_plan, "
                "diff_sha256, legal_notice_sha256, rows_affected, executed_by) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) "
                "ON CONFLICT (idempotency_key) DO NOTHING",
                (
                    "INC-RT-1:fork-2:plan-a",
                    "INC-RT-1",
                    "thread-rt",
                    "fork-2",
                    "plan-b",
                    diff_sha,
                    legal_sha,
                    9,
                    "operator",
                ),
            )
            assert duplicate.rowcount == 0
            count = conn.execute(
                "SELECT count(*) FROM erp.execution_ledger WHERE idempotency_key = %s",
                ("INC-RT-1:fork-2:plan-a",),
            ).fetchone()
            assert count is not None
            assert count[0] == 1

            with (
                pytest.raises(psycopg.errors.CheckViolation),
                conn.transaction(),
            ):
                conn.execute(
                    "INSERT INTO erp.execution_ledger (idempotency_key, "
                    "incident_id, thread_id, branch_id, selected_plan, "
                    "diff_sha256, legal_notice_sha256, rows_affected, "
                    "executed_by) VALUES (%s, %s, %s, %s, %s, %s, %s, "
                    "%s, %s)",
                    (
                        "INC-RT-1:bad-sha",
                        "INC-RT-1",
                        "thread-rt",
                        "fork-2",
                        "plan-a",
                        "not-a-sha256",
                        legal_sha,
                        0,
                        "operator",
                    ),
                )
        finally:
            conn.rollback()


def test_rag_round_trip_bbox_fts_and_vector(db_url: str) -> None:
    embedding = "[" + ",".join(["0.0"] * 383 + ["1.0"]) + "]"
    bbox = [0.12, 0.24, 0.76, 0.48]
    insert_sql = (
        "INSERT INTO rag.contract_chunks (chunk_id, pdf_id, doc_type, "
        "entity_id, page_number, clause_id, section_title, content, "
        "char_start, char_end, bbox_json, embedding) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, "
        "%s::vector)"
    )
    with connect(db_url) as conn:
        try:
            conn.execute(
                insert_sql,
                (
                    "CHK-RT-1",
                    "CTR-RT-ADD.pdf",
                    "ADDENDUM",
                    "CUST-RT-1",
                    4,
                    "7.2",
                    "Stoppage cliff",
                    "Force Majeure notice requires 12 hours and 3,400 EUR/h "
                    "plus 85000 EUR furnace-restart cliff.",
                    10,
                    96,
                    json.dumps(bbox),
                    embedding,
                ),
            )
            row = conn.execute(
                "SELECT doc_type, bbox_json, content, fts IS NOT NULL, "
                "1 - (embedding <=> %s::vector) FROM rag.contract_chunks "
                "WHERE chunk_id = %s",
                (embedding, "CHK-RT-1"),
            ).fetchone()
            assert row is not None
            assert row[0] == "ADDENDUM"
            assert row[1] == bbox
            assert "Force Majeure" in str(row[2])
            assert row[3] is True
            assert float(row[4]) > 0.99

            match = conn.execute(
                "SELECT chunk_id FROM rag.contract_chunks "
                "WHERE chunk_id = %s "
                "AND fts @@ plainto_tsquery('simple', 'force majeure')",
                ("CHK-RT-1",),
            ).fetchone()
            assert match is not None

            with (
                pytest.raises(psycopg.errors.CheckViolation),
                conn.transaction(),
            ):
                conn.execute(
                    insert_sql,
                    (
                        "CHK-RT-BAD-BBOX",
                        "CTR-RT-ADD.pdf",
                        "ADDENDUM",
                        "CUST-RT-1",
                        4,
                        "7.2",
                        "Bad bbox",
                        "Invalid bbox shape.",
                        0,
                        10,
                        json.dumps([0.1, 0.2]),
                        embedding,
                    ),
                )

            with (
                pytest.raises(psycopg.errors.CheckViolation),
                conn.transaction(),
            ):
                conn.execute(
                    insert_sql,
                    (
                        "CHK-RT-BAD-DOC",
                        "CTR-RT-ADD.pdf",
                        "BOGUS",
                        "CUST-RT-1",
                        4,
                        "7.2",
                        "Bad doc type",
                        "Invalid doc type.",
                        0,
                        10,
                        json.dumps(bbox),
                        embedding,
                    ),
                )
        finally:
            conn.rollback()


def test_audit_round_trip(db_url: str) -> None:
    with connect(db_url) as conn:
        try:
            event_row = conn.execute(
                "INSERT INTO audit.events (incident_id, thread_id, branch_id, "
                "node_name, event_type, actor, payload_json) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb) "
                "RETURNING event_id, payload_json",
                (
                    "INC-RT-1",
                    "thread-rt",
                    "fork-2",
                    "dry_run_diff",
                    "node_completed",
                    "operator",
                    json.dumps({"diff_sha256": "abc"}),
                ),
            ).fetchone()
            decision_row = conn.execute(
                "INSERT INTO audit.hitl_decisions (incident_id, thread_id, "
                "branch_id, decision, decided_by, idempotency_key, notes) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s) "
                "RETURNING decision_id, decision",
                (
                    "INC-RT-1",
                    "thread-rt",
                    "fork-2",
                    "APPROVED",
                    "operator",
                    "INC-RT-1:fork-2:plan-a",
                    "Approved in test",
                ),
            ).fetchone()
            assert event_row is not None
            assert event_row[0] is not None
            assert event_row[1] == {"diff_sha256": "abc"}
            assert decision_row is not None
            assert decision_row[0] is not None
            assert decision_row[1] == "APPROVED"
        finally:
            conn.rollback()
