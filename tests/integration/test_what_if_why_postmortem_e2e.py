"""E2E contract tests for What-If, Why-this-plan and signed Post-mortem PDF."""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import psycopg
import pymupdf
import pytest
from fastapi.testclient import TestClient

from control_tower.api.main import create_app
from control_tower.api.runtime import ApiRuntime
from control_tower.config import Settings
from control_tower.db.postgres import apply_migrations, connect
from control_tower.reporting.post_mortem import (
    PostMortemLedgerEntry,
    compute_ledger_signature,
    verify_post_mortem_pdf,
)

S1_INCIDENT_ID = "INC-F1-01"
S4_INCIDENT_ID = "INC-F5-01"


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


def _by_type(events: list[dict[str, Any]], name: str) -> list[dict[str, Any]]:
    return [item["data"] for item in events if item["event"] == name]


@pytest.fixture(scope="module")
def e2e_env() -> Iterator[dict[str, Any]]:
    database_url = Settings().database_url
    try:
        with psycopg.connect(database_url, connect_timeout=2):
            pass
    except psycopg.OperationalError as exc:
        pytest.skip(f"PostgreSQL unavailable at {database_url}: {exc}")
    with connect(database_url) as conn:
        apply_migrations(conn)
        conn.commit()
    settings = Settings(app_mode="replay", decision_engine="deterministic")
    runtime = ApiRuntime(settings, database_url=database_url)
    app = create_app(settings, runtime=runtime)
    yield {
        "client": TestClient(app),
        "runtime": runtime,
        "database_url": database_url,
    }


def test_what_if_multi_restriction_feasible_and_exact_iis_infeasible(
    e2e_env: dict[str, Any],
) -> None:
    client: TestClient = e2e_env["client"]
    feasible = client.post(
        f"/incidents/{S1_INCIDENT_ID}/what-if",
        json={
            "nl_command": (
                "No uses el transporte maritimo ni transporte por ferrocarril"
            )
        },
    )
    assert feasible.status_code == 200
    payload = feasible.json()
    assert payload["dsl"]["constraints"]
    assert {item["target_id"] for item in payload["operator_constraints"]} == {
        "SEA",
        "RAIL",
    }
    assert payload["status"] in {"OPTIMAL", "FEASIBLE"}
    assert payload["feasible"] is True
    assert payload["selected_plan"]["metrics"]["total_cost_eur"] > 0
    assert payload["sensitivity_report"]["status"] == "FEASIBLE"
    assert payload["cost_eur"] == 0.0
    assert payload["deterministic"] is True
    repeat_feasible = client.post(
        f"/incidents/{S1_INCIDENT_ID}/what-if",
        json={
            "nl_command": (
                "No uses el transporte maritimo ni transporte por ferrocarril"
            )
        },
    )
    assert repeat_feasible.status_code == 200
    assert repeat_feasible.json() == payload

    infeasible = client.post(
        f"/incidents/{S1_INCIDENT_ID}/what-if",
        json={"nl_command": "No uses el almacen de Valencia"},
    )
    assert infeasible.status_code == 200
    blocked = infeasible.json()
    assert blocked["status"] == "INFEASIBLE"
    assert blocked["feasible"] is False
    assert blocked["selected_plan"] is None
    assert blocked["iis"]["constraint_ids"] == ["OP-BAN-NODE-HUB-VAL"]
    assert blocked["iis"]["total_shortfall_tonnes"] > 0

    structured = client.post(
        f"/incidents/{S1_INCIDENT_ID}/what-if",
        json={
            "constraints": [
                {"kind": "ban_mode", "target_id": "SEA"},
                {"kind": "ban_mode", "target_id": "RAIL"},
            ]
        },
    )
    assert structured.status_code == 200
    assert {
        item["constraint_id"] for item in structured.json()["operator_constraints"]
    } == {"OP-BAN-MODE-SEA", "OP-BAN-MODE-RAIL"}

    invalid = client.post(
        f"/incidents/{S1_INCIDENT_ID}/what-if",
        json={"constraints": [{"kind": "ban_node", "target_id": "NOPE"}]},
    )
    assert invalid.status_code == 400


def test_why_this_plan_endpoint_and_infeasible_branch(
    e2e_env: dict[str, Any],
) -> None:
    client: TestClient = e2e_env["client"]
    response = client.get(f"/incidents/{S1_INCIDENT_ID}/why-this-plan")
    assert response.status_code == 200
    report = response.json()
    assert report["status"] in {"OPTIMAL", "FEASIBLE"}
    assert report["selected_plan_id"]
    assert report["deterministic"] is True
    assert report["cost_eur"] == 0.0
    assert report["alternatives"]
    assert all(item["summary"] for item in report["alternatives"])
    marginal = {item["constraint_id"]: item for item in report["marginal_constraints"]}
    assert "RAIL-MIN-LOTS" in marginal
    assert "ADR-SEGREGATION" in marginal
    assert marginal["RAIL-MIN-LOTS"]["marginal_cost_eur"] is not None
    repeat_report = client.get(f"/incidents/{S1_INCIDENT_ID}/why-this-plan")
    assert repeat_report.status_code == 200
    assert repeat_report.json() == report

    thread_id = f"why-e2e-{uuid.uuid4().hex[:8]}"
    run = client.post(
        f"/incidents/{S1_INCIDENT_ID}/run",
        json={"thread_id": thread_id},
    )
    assert run.status_code == 200
    fork = client.post(
        f"/incidents/{S1_INCIDENT_ID}/time-travel",
        json={
            "thread_id": thread_id,
            "nl_command": "No uses el almacen de Valencia",
        },
    )
    assert fork.status_code == 200
    infeasible = client.get(
        f"/incidents/{S1_INCIDENT_ID}/why-this-plan",
        params={"thread_id": thread_id, "branch_id": "fork-1"},
    )
    assert infeasible.status_code == 200
    infeasible_report = infeasible.json()
    assert infeasible_report["status"] == "INFEASIBLE"
    assert infeasible_report["branch_id"] == "fork-1"
    assert infeasible_report["iis_constraint_ids"] == ["OP-BAN-NODE-HUB-VAL"]
    valencia = next(
        item
        for item in infeasible_report["marginal_constraints"]
        if item["constraint_id"] == "OP-BAN-NODE-HUB-VAL"
    )
    assert valencia["restores_feasibility"] is True


def test_signed_post_mortem_pdf_e2e_from_ledger_hashes(
    e2e_env: dict[str, Any],
) -> None:
    client: TestClient = e2e_env["client"]
    runtime: ApiRuntime = e2e_env["runtime"]
    database_url: str = e2e_env["database_url"]
    thread_id = f"pm-e2e-{uuid.uuid4().hex[:8]}"
    run = client.post(
        f"/incidents/{S1_INCIDENT_ID}/run",
        json={"thread_id": thread_id},
    )
    assert run.status_code == 200
    events = _parse_sse(run.text)
    interrupt = _by_type(events, "interrupt_waiting")[0]["payload"]
    dry_run = interrupt["dry_run_diff"]
    idempotency_key = dry_run["idempotency_key"]
    selected_plan = interrupt["selected_plan"]["plan_id"]
    entry = PostMortemLedgerEntry(
        idempotency_key=idempotency_key,
        incident_id=S1_INCIDENT_ID,
        thread_id=thread_id,
        branch_id="v1",
        selected_plan=selected_plan,
        diff_sha256=dry_run["diff_sha256"],
        legal_notice_sha256=dry_run["legal_notice_sha256"],
        rows_affected=int(dry_run.get("mutation_count", 2) or 2),
        executed_by="e2e-ops",
        executed_at=datetime(2027, 1, 1, 12, 0, tzinfo=UTC),
    )
    with connect(database_url) as conn:
        conn.execute(
            """
            INSERT INTO erp.execution_ledger (
                idempotency_key, incident_id, thread_id, branch_id,
                selected_plan, diff_sha256, legal_notice_sha256,
                rows_affected, executed_by, executed_at
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                entry.idempotency_key,
                entry.incident_id,
                entry.thread_id,
                entry.branch_id,
                entry.selected_plan,
                entry.diff_sha256,
                entry.legal_notice_sha256,
                entry.rows_affected,
                entry.executed_by,
                entry.executed_at,
            ),
        )
        conn.commit()
    try:
        missing = client.get(f"/incidents/{S1_INCIDENT_ID}/post-mortem/thread-missing")
        assert missing.status_code == 404

        first = client.get(f"/incidents/{S1_INCIDENT_ID}/post-mortem/{thread_id}")
        assert first.status_code == 200
        assert first.headers["content-type"] == "application/pdf"
        assert first.headers["x-postmortem-cost-eur"] == "0.00"
        assert first.headers["x-postmortem-signature"]
        assert first.headers[
            "x-postmortem-ledger-signature"
        ] == compute_ledger_signature((entry,))
        verification = verify_post_mortem_pdf(
            first.content,
            expected_signature=first.headers["x-postmortem-signature"],
            expected_content_sha256=first.headers["x-postmortem-content-sha256"],
            expected_ledger_signature=first.headers["x-postmortem-ledger-signature"],
            expected_pdf_sha256=first.headers["x-postmortem-sha256"],
        )
        assert verification.valid is True
        assert verification.issues == ()

        second = client.get(f"/incidents/{S1_INCIDENT_ID}/post-mortem/{thread_id}")
        assert second.status_code == 200
        assert second.content == first.content
        with pymupdf.open(stream=first.content, filetype="pdf") as document:  # type: ignore[no-untyped-call]
            text = "\n".join(page.get_text("text") for page in document)
        assert entry.diff_sha256 in text
        assert entry.legal_notice_sha256 in text
        assert first.headers["x-postmortem-signature"] in text
        assert "Clause" in text or "clause" in text
        assert "v1" in text
        assert runtime.replay.session_exists(thread_id)
    finally:
        with connect(database_url) as conn:
            conn.execute(
                "DELETE FROM erp.execution_ledger WHERE idempotency_key = %s",
                (idempotency_key,),
            )
            conn.commit()
