"""E2E: Addendum Watcher via pdf_folder_watcher proposing ERP rule diffs."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient

from control_tower.api.main import create_app
from control_tower.api.runtime import ApiRuntime
from control_tower.config import Settings
from control_tower.db.postgres import apply_migrations, connect
from control_tower.db.seed import seed_erp_postgres
from control_tower.synthetic.generator import generate_dataset
from control_tower.synthetic.pdf_factory import (
    ClauseSpec,
    ContractPage,
    ContractSpec,
    build_contract_pdf,
)

ENTITY_ID = "CUST-IBERPLAST"
ADDENDUM_FILENAME = "CTR-IBERPLAST-2026-ADD.pdf"


def _write_addendum(
    path: Path,
    *,
    sla: int,
    cliff: int,
    threshold: int,
    pdf_id: str = "CTR-IBERPLAST-2026-ADD",
) -> None:
    spec = ContractSpec(
        pdf_id=pdf_id,
        filename=path.name,
        doc_type="ADDENDUM",
        entity_id=ENTITY_ID,
        entity_name="IberPlast Compounding S.L.",
        title="Signed Addendum 2026 - IberPlast Compounding S.L.",
        effective_date="2026-05-01",
        pages=(
            ContractPage(
                heading="Schedule 7 - Amended Service Level Terms",
                preamble=(
                    f"Customer account {ENTITY_ID}. The parties agree that the "
                    "original Schedule 7 penalty is replaced by the following "
                    "amended commercial terms."
                ),
                clauses=(
                    ClauseSpec(
                        clause_id="7.2",
                        section_title="Liquidated Damages and Stoppage Cliff",
                        text=(
                            f"Service Level Penalty is {sla:,} EUR/h for each hour "
                            "of delay, and a furnace-restart cliff of "
                            f"{cliff:,} EUR is payable if stockout exceeds "
                            f"{threshold} h."
                        ),
                    ),
                ),
            ),
        ),
    )
    build_contract_pdf(spec, path.parent)


def _cleanup(database_url: str) -> None:
    with connect(database_url) as conn:
        conn.execute(
            "DELETE FROM ops.addendum_proposals "
            "WHERE source_filename LIKE 'CTR-IBERPLAST-2026-ADD%'"
        )
        conn.execute("DELETE FROM audit.events WHERE incident_id LIKE 'addendum:ADD-%'")
        conn.execute(
            "DELETE FROM memory.decisions WHERE incident_id LIKE 'addendum:ADD-%'"
        )
        conn.commit()


def _reset_state(env: dict[str, Any]) -> None:
    database_url = env["database_url"]
    inbox: Path = env["inbox"]
    tmp: Path = env["tmp"]
    _cleanup(database_url)
    state_file = tmp / "state" / "watcher.json"
    state_file.unlink(missing_ok=True)
    for pdf in inbox.glob("*.pdf"):
        pdf.unlink()
    original = env["original"]
    with connect(database_url) as conn:
        conn.execute(
            "UPDATE erp.customers SET sla_penalty_eur_per_hour = %s, "
            "stoppage_cliff_eur = %s, stoppage_threshold_hours = %s "
            "WHERE customer_id = %s",
            (*original, ENTITY_ID),
        )
        conn.commit()


@pytest.fixture(scope="module")
def addendum_env(tmp_path_factory: pytest.TempPathFactory) -> Iterator[dict[str, Any]]:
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
        original = conn.execute(
            "SELECT sla_penalty_eur_per_hour, stoppage_cliff_eur, "
            "stoppage_threshold_hours FROM erp.customers WHERE customer_id = %s",
            (ENTITY_ID,),
        ).fetchone()
    dataset = generate_dataset()
    if orders is None or int(orders[0]) == 0:
        seed_erp_postgres(dataset=dataset, database_url=database_url)
        with connect(database_url) as conn:
            original = conn.execute(
                "SELECT sla_penalty_eur_per_hour, stoppage_cliff_eur, "
                "stoppage_threshold_hours FROM erp.customers WHERE customer_id = %s",
                (ENTITY_ID,),
            ).fetchone()
    assert original is not None
    original_row = (float(original[0]), float(original[1]), int(original[2]))
    _cleanup(database_url)
    tmp = tmp_path_factory.mktemp("v21_addendum")
    inbox = tmp / "inbox"
    inbox.mkdir(parents=True)
    settings = Settings(
        delta_root=tmp / "delta",
        external_feeds_mode="snapshot",
        addendum_watch_dir=inbox,
        addendum_watch_state_file=tmp / "state" / "watcher.json",
        rate_limit_requests_per_minute=1000,
        copilot_rate_limit_per_minute=100,
    )
    runtime = ApiRuntime(
        settings,
        dataset=dataset,
        warehouse_path=tmp / "control_tower.duckdb",
        replay_dir=tmp / "replays",
        database_url=database_url,
    )
    app = create_app(settings, runtime=runtime)
    try:
        yield {
            "client": TestClient(app),
            "runtime": runtime,
            "database_url": database_url,
            "inbox": inbox,
            "original": original_row,
            "tmp": tmp,
        }
    finally:
        with connect(database_url) as conn:
            conn.execute(
                "UPDATE erp.customers SET sla_penalty_eur_per_hour = %s, "
                "stoppage_cliff_eur = %s, stoppage_threshold_hours = %s "
                "WHERE customer_id = %s",
                (*original_row, ENTITY_ID),
            )
            conn.commit()
        _cleanup(database_url)


def _erp_row(database_url: str) -> tuple[float, float, int]:
    with connect(database_url) as conn:
        row = conn.execute(
            "SELECT sla_penalty_eur_per_hour, stoppage_cliff_eur, "
            "stoppage_threshold_hours FROM erp.customers WHERE customer_id = %s",
            (ENTITY_ID,),
        ).fetchone()
    assert row is not None
    return (float(row[0]), float(row[1]), int(row[2]))


def test_addendum_watcher_scan_propose_approve_reject_and_modified_e2e(
    addendum_env: dict[str, Any],
) -> None:
    client: TestClient = addendum_env["client"]
    inbox: Path = addendum_env["inbox"]
    database_url: str = addendum_env["database_url"]
    original = addendum_env["original"]

    pdf_path = inbox / ADDENDUM_FILENAME
    _write_addendum(pdf_path, sla=4100, cliff=99000, threshold=40)

    scan = client.post("/ops/addendum-watcher/scan")
    assert scan.status_code == 200, scan.text
    body = scan.json()
    assert body["plugin"] == "pdf_folder_watcher"
    assert body["detected_addenda"] == 1
    assert body["new_addenda"] == 1
    assert body["proposals_created"] == 1
    assert body["errors"] == []
    proposal = body["proposals"][0]
    proposal_id = proposal["proposal_id"]
    assert proposal["status"] == "pending"
    assert proposal["entity_id"] == ENTITY_ID
    assert proposal["scan_action"] == "new"
    assert len(proposal["diff_sha256"]) == 64
    changes = {item["field"]: item for item in proposal["proposed_diff"]}
    assert changes["sla_penalty_eur_per_hour"]["proposed_value"] == 4100.0
    assert changes["stoppage_cliff_eur"]["proposed_value"] == 99000.0
    assert changes["stoppage_threshold_hours"]["proposed_value"] == 40
    assert proposal["proposed_erp"]["sla_penalty_eur_per_hour"] == 4100.0
    assert proposal["proposed_erp"]["stoppage_cliff_eur"] == 99000.0
    assert proposal["proposed_erp"]["stoppage_threshold_hours"] == 40
    assert proposal["citations"]
    assert proposal["citations"][0]["pdf_id"] == "CTR-IBERPLAST-2026-ADD"
    assert len(proposal["citations"][0]["bbox_json"]) == 4

    # Scan is proposal-only: no ERP mutation before explicit human approval.
    assert _erp_row(database_url) == original

    rescan = client.post("/ops/addendum-watcher/scan")
    assert rescan.status_code == 200
    assert rescan.json()["proposals_created"] == 0
    assert rescan.json()["skipped_unchanged"] >= 1

    listed = client.get(
        "/ops/addendum-watcher/proposals",
        params={"status": "pending"},
    )
    assert listed.status_code == 200
    assert proposal_id in {item["proposal_id"] for item in listed.json()["proposals"]}
    detail = client.get(f"/ops/addendum-watcher/proposals/{proposal_id}")
    assert detail.status_code == 200
    assert detail.json()["proposal_id"] == proposal_id

    approved = client.post(
        f"/ops/addendum-watcher/proposals/{proposal_id}/approve",
        json={"actor": "v21-operator", "reason": "signed addendum verified"},
    )
    assert approved.status_code == 200, approved.text
    approved_body = approved.json()
    assert approved_body["status"] == "approved"
    assert approved_body["applied_rows"] == 1
    assert {
        "sla_penalty_eur_per_hour",
        "stoppage_cliff_eur",
        "stoppage_threshold_hours",
    } <= set(approved_body["applied_fields"])
    assert approved_body["proposal"]["status"] == "approved"
    assert approved_body["proposal"]["applied_at"] is not None
    assert _erp_row(database_url) == (4100.0, 99000.0, 40)
    with connect(database_url) as conn:
        audit_row = conn.execute(
            "SELECT actor, event_type FROM audit.events "
            "WHERE incident_id = %s ORDER BY event_id DESC LIMIT 1",
            (f"addendum:{proposal_id}",),
        ).fetchone()
    assert audit_row is not None
    assert str(audit_row[0]) == "v21-operator"
    assert str(audit_row[1]) == "ADDENDUM_RULE_APPROVED"

    duplicate = client.post(
        f"/ops/addendum-watcher/proposals/{proposal_id}/approve",
        json={"actor": "v21-operator"},
    )
    assert duplicate.status_code == 409

    # Modified PDF digest produces a fresh pending proposal; rejection keeps ERP.
    _write_addendum(pdf_path, sla=4200, cliff=100000, threshold=42)
    modified_scan = client.post("/ops/addendum-watcher/scan")
    assert modified_scan.status_code == 200, modified_scan.text
    modified_body = modified_scan.json()
    assert modified_body["modified_addenda"] == 1
    assert modified_body["proposals_created"] == 1
    modified_proposal = modified_body["proposals"][0]
    assert modified_proposal["proposal_id"] != proposal_id
    assert modified_proposal["scan_action"] == "modified"
    modified_id = modified_proposal["proposal_id"]

    rejected = client.post(
        f"/ops/addendum-watcher/proposals/{modified_id}/reject",
        json={"actor": "v21-operator", "reason": "unsupported draft"},
    )
    assert rejected.status_code == 200
    assert rejected.json()["status"] == "rejected"
    assert _erp_row(database_url) == (4100.0, 99000.0, 40)
    with connect(database_url) as conn:
        rejected_audit = conn.execute(
            "SELECT event_type FROM audit.events WHERE incident_id = %s "
            "ORDER BY event_id DESC LIMIT 1",
            (f"addendum:{modified_id}",),
        ).fetchone()
    assert rejected_audit is not None
    assert str(rejected_audit[0]) == "ADDENDUM_RULE_REJECTED"

    escape = client.post(
        "/ops/addendum-watcher/scan",
        json={"folder": "../outside"},
    )
    assert escape.status_code == 400


def test_addendum_proposal_staleness_rejects_second_concurrent_approval(
    addendum_env: dict[str, Any],
) -> None:
    client: TestClient = addendum_env["client"]
    inbox: Path = addendum_env["inbox"]
    database_url: str = addendum_env["database_url"]
    _reset_state(addendum_env)

    first_path = inbox / ADDENDUM_FILENAME
    second_path = inbox / "CTR-IBERPLAST-2026-ADD-B.pdf"
    _write_addendum(first_path, sla=4100, cliff=99000, threshold=40)
    _write_addendum(
        second_path,
        sla=4200,
        cliff=100000,
        threshold=42,
        pdf_id="CTR-IBERPLAST-2026-ADD-B",
    )
    scan = client.post("/ops/addendum-watcher/scan")
    assert scan.status_code == 200, scan.text
    body = scan.json()
    assert body["proposals_created"] == 2
    proposals = {item["source_filename"]: item for item in body["proposals"]}
    first_id = proposals[first_path.name]["proposal_id"]
    second_id = proposals[second_path.name]["proposal_id"]

    first_approval = client.post(
        f"/ops/addendum-watcher/proposals/{first_id}/approve",
        json={"actor": "v21-operator", "reason": "first addendum"},
    )
    assert first_approval.status_code == 200, first_approval.text
    assert _erp_row(database_url) == (4100.0, 99000.0, 40)

    stale = client.post(
        f"/ops/addendum-watcher/proposals/{second_id}/approve",
        json={"actor": "v21-operator", "reason": "second stale addendum"},
    )
    assert stale.status_code == 409
    assert "stale" in stale.json()["detail"].lower()
    assert _erp_row(database_url) == (4100.0, 99000.0, 40)
    second_detail = client.get(f"/ops/addendum-watcher/proposals/{second_id}")
    assert second_detail.status_code == 200
    assert second_detail.json()["status"] == "pending"


def test_addendum_scan_isolates_per_file_transaction_failures(
    addendum_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime: ApiRuntime = addendum_env["runtime"]
    inbox: Path = addendum_env["inbox"]
    database_url: str = addendum_env["database_url"]
    _reset_state(addendum_env)

    one_path = inbox / "CTR-IBERPLAST-2026-ADD-ONE.pdf"
    two_path = inbox / "CTR-IBERPLAST-2026-ADD-TWO.pdf"
    _write_addendum(
        one_path,
        sla=4300,
        cliff=101000,
        threshold=41,
        pdf_id="CTR-IBERPLAST-2026-ADD-ONE",
    )
    _write_addendum(
        two_path,
        sla=4400,
        cliff=102000,
        threshold=43,
        pdf_id="CTR-IBERPLAST-2026-ADD-TWO",
    )
    watcher = runtime.addendum_watcher
    original_process = watcher._process_addendum

    def flaky_process(
        conn: Any,
        *,
        pdf_path: Path,
        item: Any,
        customers: Any,
    ) -> Any:
        if item.filename.endswith("ADD-ONE.pdf"):
            # Force a real PostgreSQL error so the per-file savepoint is
            # exercised, not just a Python exception before the INSERT.
            conn.execute("SELECT 1 / 0")
        return original_process(
            conn,
            pdf_path=pdf_path,
            item=item,
            customers=customers,
        )

    monkeypatch.setattr(watcher, "_process_addendum", flaky_process)
    result = watcher.scan()
    assert len(result.errors) == 1
    assert "ADD-ONE.pdf" in result.errors[0]
    assert result.proposals_created == 1
    assert result.proposals[0].source_filename == two_path.name
    persisted = watcher.list_proposals(status="pending")
    assert {item.source_filename for item in persisted} == {two_path.name}
    assert _erp_row(database_url) == addendum_env["original"]
