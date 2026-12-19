"""E2E and contract tests for dry-run SQL diff + legal packet + ERP executor."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest

from control_tower.config import Settings
from control_tower.db.postgres import apply_migrations, connect
from control_tower.db.seed import seed_erp_postgres
from control_tower.graph.nodes.dry_run_diff import (
    DryRunRequest,
    ErpMutation,
    LegalCitation,
    LegalNoticeRequest,
    build_dry_run_diff,
    load_default_telemetry_proofs,
    run_dry_run_diff,
)
from control_tower.graph.nodes.erp_executor import (
    ErpExecutionError,
    ErpExecutionRequest,
    execute_erp_plan,
)
from control_tower.synthetic.generator import SyntheticDataset, generate_dataset

REPO_ROOT = Path(__file__).resolve().parents[2]
SNAPSHOT_DIR = REPO_ROOT / "data" / "external" / "snapshots"
EFFECTIVE_AT = datetime(2027, 1, 1, 0, 0, tzinfo=UTC)

S1_QUOTE = (
    "Clause 11.3 - Force Majeure: relief applies when Open-Meteo marine wave "
    "height exceeds 3.5 m for at least 6 h or wind gusts exceed 90 km/h, with "
    "written notice within 12 h and the SHA-256 telemetry hash."
)
S2_QUOTE = (
    "Clause 4.1 - Rail Min-Lot Waiver: a EUR 4,200.00 waiver fee per lane per "
    "72 h window waives the 60 t rail minimum lot."
)


def _force_majeure_citation() -> LegalCitation:
    return LegalCitation(
        pdf_id="CTR-IBERPLAST-2026-ADD.pdf",
        doc_type="ADDENDUM",
        entity_id="CUST-IBERPLAST",
        clause_id="11.3",
        page_number=5,
        bbox_json=(0.1, 0.2, 0.9, 0.35),
        verbatim_quote=S1_QUOTE,
    )


def _waiver_citation() -> LegalCitation:
    return LegalCitation(
        pdf_id="CTR-TRANSIBERIA.pdf",
        doc_type="CARRIER_TARIFF",
        entity_id="CARRIER-TRANSIBERIA",
        clause_id="4.1",
        page_number=3,
        bbox_json=(0.1, 0.3, 0.9, 0.45),
        verbatim_quote=S2_QUOTE,
    )


def _pure_request(notice_type: str = "INVOKE_FORCE_MAJEURE") -> DryRunRequest:
    if notice_type == "APPLY_WAIVER":
        notice = LegalNoticeRequest(
            notice_type="APPLY_WAIVER",
            entity_id="CARRIER-TRANSIBERIA",
            counterparty="TransIberia S.A.",
            subject="Rail Min-Lot Waiver Invocation - Clause 4.1",
            unlock_id="S2-UNLOCK-RAIL-WAIVER-4.1",
            citations=(_waiver_citation(),),
            fee_eur=4200.0,
            gross_savings_eur=118_400.0,
            net_roi_eur=114_200.0,
        )
    else:
        notice = LegalNoticeRequest(
            notice_type="INVOKE_FORCE_MAJEURE",
            entity_id="CUST-IBERPLAST",
            counterparty="IberPlast Compounding S.L.",
            subject="Force Majeure Notice - Clause 11.3",
            unlock_id="S1-UNLOCK-FM-11.3",
            citations=(_force_majeure_citation(),),
            fee_eur=0.0,
            gross_savings_eur=64_000.0,
            net_roi_eur=64_000.0,
        )
    return DryRunRequest(
        incident_id="INC-F2-06-PURE",
        thread_id="thread-f2-06",
        branch_id="fork-2",
        plan_id="PLAN-FM-11.3",
        effective_at=EFFECTIVE_AT,
        mutations=(
            ErpMutation(
                table="erp.shipments",
                operation="UPDATE",
                key={"shipment_id": "SHP-1"},
                values={"status": "CANCELLED"},
            ),
            ErpMutation(
                table="erp.allocations",
                operation="INSERT",
                key={"allocation_id": "ALC-NEW-1"},
                values={
                    "order_id": "ORD-1",
                    "shipment_id": "SHP-1",
                    "node_id": "HUB-VAL",
                    "sku_id": "ADD-LUB-40",
                    "quantity_t": 12.5,
                },
            ),
            ErpMutation(
                table="erp.inventory",
                operation="UPDATE",
                key={"node_id": "HUB-VAL", "sku_id": "ADD-LUB-40"},
                values={"quantity_t": 50.71},
            ),
        ),
        legal_notice=notice,
    )


def _pure_current_rows() -> dict[str, dict[tuple[str, ...], dict[str, object]]]:
    old_ts = datetime(2026, 12, 19, 10, 0, tzinfo=UTC)
    shipment = {
        "shipment_id": "SHP-1",
        "order_id": "ORD-1",
        "origin_node_id": "TERM-CAR",
        "destination_node_id": "HUB-VAL",
        "mode": "TRUCK",
        "sku_id": "ADD-LUB-40",
        "quantity_t": Decimal("4.575"),
        "depart_at": datetime(2027, 1, 1, 0, 54, tzinfo=UTC),
        "eta_at": datetime(2027, 1, 1, 4, 6, tzinfo=UTC),
        "status": "PLANNED",
        "created_at": old_ts,
        "updated_at": old_ts,
    }
    inventory = {
        "node_id": "HUB-VAL",
        "sku_id": "ADD-LUB-40",
        "quantity_t": Decimal("60.710"),
        "reserved_t": Decimal("0.000"),
        "updated_at": old_ts,
    }
    return {
        "erp.shipments": {("SHP-1",): shipment},
        "erp.allocations": {},
        "erp.inventory": {("HUB-VAL", "ADD-LUB-40"): inventory},
    }


def test_dry_run_diff_is_exact_deterministic_and_provenance_verified() -> None:
    proofs = load_default_telemetry_proofs(SNAPSHOT_DIR)
    request = _pure_request()

    first = build_dry_run_diff(request, _pure_current_rows(), telemetry_proofs=proofs)
    second = build_dry_run_diff(request, _pure_current_rows(), telemetry_proofs=proofs)

    assert first == second
    assert first.idempotency_key == "INC-F2-06-PURE:fork-2:PLAN-FM-11.3"
    assert (
        first.diff_sha256 == hashlib.sha256(first.sql_diff.encode("utf-8")).hexdigest()
    )
    assert (
        first.diff_sha256 == hashlib.sha256(second.sql_diff.encode("utf-8")).hexdigest()
    )

    assert "diff --git a/erp.shipments b/erp.shipments" in first.sql_diff
    assert "diff --git a/erp.allocations b/erp.allocations" in first.sql_diff
    assert "diff --git a/erp.inventory b/erp.inventory" in first.sql_diff
    assert "-INSERT INTO erp.shipments" in first.sql_diff
    assert "+INSERT INTO erp.shipments" in first.sql_diff
    assert "'PLANNED'" in first.sql_diff and "'CANCELLED'" in first.sql_diff
    assert "+INSERT INTO erp.allocations" in first.sql_diff
    assert "VALUES ('ALC-NEW-1', 'ORD-1', 'SHP-1'" in first.sql_diff
    assert "-INSERT INTO erp.inventory" in first.sql_diff
    assert "VALUES ('HUB-VAL', 'ADD-LUB-40', 60.710, 0.000" in first.sql_diff
    assert "+INSERT INTO erp.inventory" in first.sql_diff
    assert "VALUES ('HUB-VAL', 'ADD-LUB-40', 50.710, 0.000" in first.sql_diff

    notice = first.legal_packet
    assert first.legal_notice_sha256 == notice.legal_notice_sha256
    assert (
        notice.legal_notice_sha256
        == hashlib.sha256(notice.notice_text.encode("utf-8")).hexdigest()
    )
    assert (
        first.legal_notice_sha256
        == hashlib.sha256(second.legal_packet.notice_text.encode("utf-8")).hexdigest()
    )
    assert S1_QUOTE in notice.notice_text
    assert "page 5 | Clause 11.3" in notice.notice_text
    assert "bbox [0.100000, 0.200000, 0.900000, 0.350000]" in (notice.notice_text)
    assert "Gross Savings: EUR 64,000.00" in notice.notice_text

    dgt_sha = hashlib.sha256((SNAPSHOT_DIR / "dgt_datex2.xml").read_bytes()).hexdigest()
    weather_sha = hashlib.sha256(
        (SNAPSHOT_DIR / "open_meteo_weather.json").read_bytes()
    ).hexdigest()
    assert [proof.feed for proof in notice.telemetry_proofs] == [
        "dgt_datex2",
        "open_meteo_weather",
    ]
    assert notice.telemetry_proofs[0].sha256 == dgt_sha
    assert notice.telemetry_proofs[1].sha256 == weather_sha
    assert f"sha256={dgt_sha}" in notice.notice_text
    assert f"sha256={weather_sha}" in notice.notice_text


def test_waiver_packet_embeds_fee_and_verbatim_clause() -> None:
    proofs = load_default_telemetry_proofs(SNAPSHOT_DIR)
    result = build_dry_run_diff(
        _pure_request("APPLY_WAIVER"),
        _pure_current_rows(),
        telemetry_proofs=proofs,
    )
    text = result.legal_packet.notice_text
    assert result.legal_packet.notice_type == "APPLY_WAIVER"
    assert S2_QUOTE in text
    assert "Fee: EUR 4,200.00" in text
    assert "Net ROI: EUR 114,200.00" in text
    assert "rail minimum-lot" in text


def test_legal_packet_requires_dgt_and_open_meteo_proofs() -> None:
    proofs = load_default_telemetry_proofs(SNAPSHOT_DIR)
    with pytest.raises(ValueError, match="telemetry proofs"):
        build_dry_run_diff(
            _pure_request(),
            _pure_current_rows(),
            telemetry_proofs=(proofs[0],),
        )
    with pytest.raises(ValueError, match="outside \\[0, 1\\]"):
        LegalCitation(
            pdf_id="CTR-X.pdf",
            doc_type="ADDENDUM",
            entity_id="CUST-X",
            clause_id="1.1",
            page_number=1,
            bbox_json=(0.1, 0.2, 1.2, 0.4),
            verbatim_quote="quote",
        )


@pytest.fixture()
def postgres_url() -> str:
    url = Settings().database_url
    try:
        with psycopg.connect(url, connect_timeout=2):
            pass
    except psycopg.OperationalError as exc:
        pytest.skip(f"PostgreSQL unavailable at {url}: {exc}")
    with connect(url, autocommit=True) as conn:
        apply_migrations(conn)
    return url


def _integration_request(
    dataset: SyntheticDataset,
) -> tuple[DryRunRequest, dict[str, object]]:
    baseline = dataset.erp_baseline
    shipment = baseline.shipments[0]
    allocation = baseline.allocations[0]
    deleted_allocation = baseline.allocations[-1]
    inventory = next(row for row in baseline.inventory if row.quantity_t >= 10.0)
    new_inventory_qty = float(inventory.quantity_t) - 10.0
    request = DryRunRequest(
        incident_id="INC-F2-06-E2E",
        thread_id="thread-f2-06-e2e",
        branch_id="fork-2",
        plan_id="PLAN-FM-11.3",
        effective_at=EFFECTIVE_AT,
        mutations=(
            ErpMutation(
                table="erp.shipments",
                operation="UPDATE",
                key={"shipment_id": shipment.shipment_id},
                values={"status": "CANCELLED"},
            ),
            ErpMutation(
                table="erp.allocations",
                operation="INSERT",
                key={"allocation_id": "ALC-F2-06-NEW"},
                values={
                    "order_id": allocation.order_id,
                    "shipment_id": shipment.shipment_id,
                    "node_id": allocation.node_id,
                    "sku_id": allocation.sku_id,
                    "quantity_t": 12.5,
                },
            ),
            ErpMutation(
                table="erp.allocations",
                operation="DELETE",
                key={
                    "allocation_id": deleted_allocation.allocation_id,
                },
            ),
            ErpMutation(
                table="erp.inventory",
                operation="UPDATE",
                key={
                    "node_id": inventory.node_id,
                    "sku_id": inventory.sku_id,
                },
                values={"quantity_t": new_inventory_qty},
            ),
        ),
        legal_notice=LegalNoticeRequest(
            notice_type="INVOKE_FORCE_MAJEURE",
            entity_id="CUST-IBERPLAST",
            counterparty="IberPlast Compounding S.L.",
            subject="Force Majeure Notice - Clause 11.3",
            unlock_id="S1-UNLOCK-FM-11.3",
            citations=(_force_majeure_citation(),),
            gross_savings_eur=64_000.0,
            net_roi_eur=64_000.0,
        ),
    )
    targets = {
        "shipment_id": shipment.shipment_id,
        "deleted_allocation_id": deleted_allocation.allocation_id,
        "inventory_node": inventory.node_id,
        "inventory_sku": inventory.sku_id,
        "new_inventory_qty": new_inventory_qty,
    }
    return request, targets


def test_dry_run_has_no_side_effects_and_double_execute_mutates_once(
    postgres_url: str,
) -> None:
    dataset = generate_dataset()
    request, targets = _integration_request(dataset)
    conn = psycopg.connect(postgres_url)
    try:
        seed_erp_postgres(dataset=dataset, connection=conn)
        shipment_id = str(targets["shipment_id"])
        deleted_allocation_id = str(targets["deleted_allocation_id"])
        inventory_node = str(targets["inventory_node"])
        inventory_sku = str(targets["inventory_sku"])

        def counts_and_state() -> tuple[int, int, str, Decimal]:
            allocation_count = conn.execute(
                "SELECT count(*) FROM erp.allocations"
            ).fetchone()
            ledger_count = conn.execute(
                "SELECT count(*) FROM erp.execution_ledger WHERE idempotency_key=%s",
                (request.incident_id + ":fork-2:PLAN-FM-11.3",),
            ).fetchone()
            shipment_status = conn.execute(
                "SELECT status FROM erp.shipments WHERE shipment_id=%s",
                (shipment_id,),
            ).fetchone()
            inventory_qty = conn.execute(
                "SELECT quantity_t FROM erp.inventory WHERE node_id=%s AND sku_id=%s",
                (inventory_node, inventory_sku),
            ).fetchone()
            assert allocation_count is not None
            assert ledger_count is not None
            assert shipment_status is not None
            assert inventory_qty is not None
            return (
                int(allocation_count[0]),
                int(ledger_count[0]),
                str(shipment_status[0]),
                Decimal(str(inventory_qty[0])),
            )

        before = counts_and_state()

        first_diff = run_dry_run_diff(
            request, connection=conn, snapshot_dir=SNAPSHOT_DIR
        )
        second_diff = run_dry_run_diff(
            request, connection=conn, snapshot_dir=SNAPSHOT_DIR
        )
        assert first_diff == second_diff
        assert (
            first_diff.diff_sha256
            == hashlib.sha256(first_diff.sql_diff.encode("utf-8")).hexdigest()
        )
        assert (
            first_diff.legal_notice_sha256
            == hashlib.sha256(
                first_diff.legal_packet.notice_text.encode("utf-8")
            ).hexdigest()
        )
        assert counts_and_state() == before

        execution = ErpExecutionRequest(
            incident_id=request.incident_id,
            thread_id=request.thread_id,
            branch_id=request.branch_id,
            plan_id=request.plan_id,
            idempotency_key=first_diff.idempotency_key,
            diff_sha256=first_diff.diff_sha256,
            legal_notice_sha256=first_diff.legal_notice_sha256,
            executed_by="hitl-operator",
            effective_at=request.effective_at,
            mutations=request.mutations,
        )
        receipt = execute_erp_plan(execution, connection=conn)
        duplicate = execute_erp_plan(execution, connection=conn)

        assert receipt.applied is True
        assert receipt.already_executed is False
        assert receipt.rows_affected == len(request.mutations) == 4
        assert duplicate.applied is False
        assert duplicate.already_executed is True
        assert duplicate.rows_affected == 4
        assert duplicate.diff_sha256 == receipt.diff_sha256
        assert duplicate.legal_notice_sha256 == receipt.legal_notice_sha256

        allocation_count, ledger_count, shipment_status, inventory_qty = (
            counts_and_state()
        )
        expected_inventory_qty = before[3] - Decimal("10.000")
        assert allocation_count == before[0]  # inserted +1, deleted -1
        assert ledger_count == 1
        assert shipment_status == "CANCELLED"
        assert inventory_qty == expected_inventory_qty
        inserted = conn.execute(
            "SELECT count(*) FROM erp.allocations WHERE allocation_id=%s",
            ("ALC-F2-06-NEW",),
        ).fetchone()
        deleted = conn.execute(
            "SELECT count(*) FROM erp.allocations WHERE allocation_id=%s",
            (deleted_allocation_id,),
        ).fetchone()
        assert inserted is not None and deleted is not None
        assert inserted[0] == 1
        assert deleted[0] == 0

        # A failing mutation rolls back both the ledger key and earlier writes.
        before_rollback = counts_and_state()
        failing = ErpExecutionRequest(
            incident_id="INC-F2-06-ROLLBACK",
            thread_id="thread-f2-06-e2e",
            branch_id="fork-2",
            plan_id="PLAN-BAD",
            diff_sha256=first_diff.diff_sha256,
            legal_notice_sha256=first_diff.legal_notice_sha256,
            executed_by="hitl-operator",
            effective_at=request.effective_at,
            mutations=(
                ErpMutation(
                    table="erp.inventory",
                    operation="UPDATE",
                    key={
                        "node_id": inventory_node,
                        "sku_id": inventory_sku,
                    },
                    values={"quantity_t": 1.0},
                ),
                ErpMutation(
                    table="erp.shipments",
                    operation="UPDATE",
                    key={"shipment_id": "SHP-DOES-NOT-EXIST"},
                    values={"status": "CANCELLED"},
                ),
            ),
        )
        with pytest.raises(ErpExecutionError, match="affected 0 rows"):
            execute_erp_plan(failing, connection=conn)
        assert counts_and_state() == before_rollback
        rollback_ledger = conn.execute(
            "SELECT count(*) FROM erp.execution_ledger WHERE idempotency_key=%s",
            ("INC-F2-06-ROLLBACK:fork-2:PLAN-BAD",),
        ).fetchone()
        assert rollback_ledger is not None
        assert rollback_ledger[0] == 0
    finally:
        conn.rollback()
        conn.close()
