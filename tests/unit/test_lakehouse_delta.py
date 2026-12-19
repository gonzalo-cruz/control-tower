"""Acceptance tests for Bronze dirty injection and Delta v0->v1->v2 Time Travel."""

from __future__ import annotations

import json
import logging
import threading
from datetime import UTC, datetime
from pathlib import Path

import pyarrow as pa
import pytest

from control_tower.lakehouse import dirty_injector as dirty_injector_module
from control_tower.lakehouse.delta_io import (
    DeltaVersionError,
    delta_log_versions,
    diff_table_versions,
    read_bronze_version,
    read_table_version,
    table_version,
    write_table_version,
    write_versioned_tables,
)
from control_tower.lakehouse.dirty_injector import (
    BRONZE_TABLES,
    EXTERNAL_TABLES,
    _apply_corrupt_record,
    build_bronze_history,
    canonical_schema_faults,
    main,
)
from control_tower.synthetic.generator import SyntheticDataset, generate_dataset


@pytest.fixture(scope="module")
def dataset() -> SyntheticDataset:
    return generate_dataset()


@pytest.fixture()
def bronze_dir(tmp_path: Path, dataset: SyntheticDataset) -> Path:
    target = tmp_path / "delta" / "bronze"
    build_bronze_history(target, dataset=dataset)
    return target


def _by_id(rows: list[dict[str, object]], key: str) -> dict[str, dict[str, object]]:
    return {str(row[key]): row for row in rows}


def test_v0_v1_v2_delta_logs_exist_for_every_bronze_table(
    bronze_dir: Path,
) -> None:
    assert {table.name for table in bronze_dir.iterdir()} == set(BRONZE_TABLES)
    for table_name in BRONZE_TABLES:
        table_path = bronze_dir / table_name
        assert delta_log_versions(table_path) == (0, 1, 2)
        assert table_version(table_path) == 2
        log_files = sorted(
            entry.name
            for entry in (table_path / "_delta_log").iterdir()
            if entry.suffix == ".json"
        )
        assert log_files == [
            "00000000000000000000.json",
            "00000000000000000001.json",
            "00000000000000000002.json",
        ]
        for version in (0, 1, 2):
            assert read_table_version(table_path, version=version).num_rows >= 0


def test_snapshot_row_counts_distinguish_base_feeds_and_dirty(
    bronze_dir: Path,
    dataset: SyntheticDataset,
) -> None:
    baseline = dataset.erp_baseline
    v0 = read_bronze_version(bronze_dir, 0)
    v1 = read_bronze_version(bronze_dir, 1)
    v2 = read_bronze_version(bronze_dir, 2)

    assert v0["erp_orders_raw"].num_rows == len(baseline.orders)
    assert v0["erp_inventory_raw"].num_rows == len(baseline.inventory)
    assert v0["erp_shipments_raw"].num_rows == len(baseline.shipments)
    assert v0["telemetry_events_raw"].num_rows == len(baseline.shipments)
    assert v0["contracts_manifest_raw"].num_rows == len(
        dataset.ground_truth.contract_documents
    )
    for table_name in EXTERNAL_TABLES:
        assert v0[table_name].num_rows == 0

    # v1 ingests all five external feeds while ERP raw tables remain clean.
    assert v1["external_fuel_prices_raw"].num_rows == 8
    assert v1["external_weather_raw"].num_rows == 8
    assert v1["external_osrm_routes_raw"].num_rows == 17
    assert v1["external_dgt_incidents_raw"].num_rows == 2
    assert v1["external_grid_carbon_raw"].num_rows == 24
    for table_name in (
        "erp_orders_raw",
        "erp_inventory_raw",
        "erp_shipments_raw",
        "telemetry_events_raw",
        "contracts_manifest_raw",
    ):
        assert v1[table_name].num_rows == v0[table_name].num_rows

    # v2 adds exactly the six corrupt ERP rows (two appended orders mutate
    # existing inventory/shipments in place) and two malformed DGT XML rows.
    assert v2["erp_orders_raw"].num_rows == v0["erp_orders_raw"].num_rows + 2
    assert v2["erp_inventory_raw"].num_rows == v0["erp_inventory_raw"].num_rows
    assert v2["erp_shipments_raw"].num_rows == v0["erp_shipments_raw"].num_rows
    assert (
        v2["external_dgt_incidents_raw"].num_rows
        == v1["external_dgt_incidents_raw"].num_rows + 2
    )
    assert (
        v2["external_fuel_prices_raw"].num_rows
        == v1["external_fuel_prices_raw"].num_rows
    )


def test_v2_injects_exact_schema_faults_ground_truth(
    bronze_dir: Path,
    dataset: SyntheticDataset,
) -> None:
    faults = canonical_schema_faults(dataset)
    assert faults.schema_drift_from == "delay_mins"
    assert faults.schema_drift_to == "eta_slip_minutes"
    assert faults.schema_drift_valid_promoted_count == 12

    v2 = read_bronze_version(bronze_dir, 2)
    orders = v2["erp_orders_raw"].to_pylist()
    inventory = v2["erp_inventory_raw"].to_pylist()
    shipments = v2["erp_shipments_raw"].to_pylist()
    telemetry = v2["telemetry_events_raw"].to_pylist()
    dgt = v2["external_dgt_incidents_raw"].to_pylist()

    # Negative -450 t stock at TERM-PUE/PP-HOMO-25 and negative reserved.
    negative_stock = next(
        row
        for row in inventory
        if row["node_id"] == "TERM-PUE" and row["sku_id"] == "PP-HOMO-25"
    )
    assert negative_stock["quantity_t"] == -450.0
    negative_reserved = next(
        row
        for row in inventory
        if row["node_id"] == "TERM-PUE" and row["sku_id"] == "ADD-LUB-40"
    )
    reserved_value = faults.corrupt_records[4].corrupt_value
    assert reserved_value is not None
    assert negative_reserved["reserved_t"] == reserved_value
    assert negative_reserved["reserved_t"] < 0.0

    # Duplicate order primary key and null customer_id row.
    order_ids = [row["order_id"] for row in orders]
    duplicate_pk = faults.corrupt_records[1].record_pk
    assert order_ids.count(duplicate_pk) == 2
    null_pk = faults.corrupt_records[2].record_pk
    null_row = _by_id(orders, "order_id")[null_pk]
    assert null_row["customer_id"] is None

    # Invalid shipment mode and ETA before departure.
    shipments_by_id = _by_id(shipments, "shipment_id")
    invalid_shipment = shipments_by_id[faults.corrupt_records[3].record_pk]
    assert invalid_shipment["mode"] == "AIR"
    inverted_shipment = shipments_by_id[faults.corrupt_records[5].record_pk]
    eta_at = inverted_shipment["eta_at"]
    depart_at = inverted_shipment["depart_at"]
    assert isinstance(eta_at, datetime)
    assert isinstance(depart_at, datetime)
    assert eta_at < depart_at

    # JSON schema drift: exactly 12 events carry eta_slip_minutes instead of
    # delay_mins, and no event carries both or loses its delay value.
    drifted = 0
    legacy = 0
    for row in telemetry:
        payload = json.loads(row["payload_json"])
        if "eta_slip_minutes" in payload:
            assert "delay_mins" not in payload
            drifted += 1
        else:
            assert "delay_mins" in payload
            assert "eta_slip_minutes" not in payload
            legacy += 1
    assert drifted == faults.schema_drift_valid_promoted_count == 12
    assert legacy == len(telemetry) - drifted

    # Malformed DGT XML rows mirror the exact ground-truth record PKs.
    dgt_ids = [row["record_pk"] for row in dgt]
    for spec in faults.malformed_dgt_xml_records:
        assert spec.record_pk in dgt_ids
    assert len(dgt) == 2 + len(faults.malformed_dgt_xml_records)


def test_dirty_injection_report_matches_s3_counterfactual_ground_truth(
    tmp_path: Path,
    dataset: SyntheticDataset,
) -> None:
    faults = canonical_schema_faults(dataset)
    result = build_bronze_history(tmp_path / "bronze", dataset=dataset)
    report = result.dirty_report

    assert len(report.corrupt_rows) == len(faults.corrupt_records) == 6
    assert [row.record_pk for row in report.corrupt_rows] == [
        row.record_pk for row in faults.corrupt_records
    ]
    assert [row.rejection_rule for row in report.corrupt_rows] == [
        row.rejection_rule for row in faults.corrupt_records
    ]
    assert [row.record_pk for row in report.malformed_xml_rows] == [
        row.record_pk for row in faults.malformed_dgt_xml_records
    ]
    assert report.schema_drift_from == faults.schema_drift_from
    assert report.schema_drift_to == faults.schema_drift_to
    assert report.schema_drift_promoted_count == 12
    assert report.expected_quarantined_total == 8
    assert (
        report.expected_quarantined_total
        == faults.counterfactual_impact.expected_quarantined_total
    )
    assert (
        report.phantom_shortfall_tonnes
        == faults.counterfactual_impact.phantom_shortfall_tonnes
        == 450.0
    )
    assert (
        report.prevented_misallocation_eur
        == faults.counterfactual_impact.prevented_misallocation_eur
        == 184_200.0
    )
    assert len(result.commits) == len(BRONZE_TABLES) * 3


def test_version_as_of_recovers_clean_state_before_v2_corruption(
    bronze_dir: Path,
    dataset: SyntheticDataset,
) -> None:
    faults = canonical_schema_faults(dataset)
    table_path = bronze_dir / "erp_inventory_raw"

    v1_inventory = {
        (row["node_id"], row["sku_id"]): row
        for row in read_table_version(table_path, version=1).to_pylist()
    }
    v2_inventory = {
        (row["node_id"], row["sku_id"]): row
        for row in read_table_version(table_path, version=2).to_pylist()
    }
    assert v1_inventory[("TERM-PUE", "PP-HOMO-25")]["quantity_t"] > 0.0
    assert v2_inventory[("TERM-PUE", "PP-HOMO-25")]["quantity_t"] == -450.0

    v0_orders = read_table_version(table_path.parent / "erp_orders_raw", version=0)
    v1_orders = read_table_version(table_path.parent / "erp_orders_raw", version=1)
    v2_orders = read_table_version(table_path.parent / "erp_orders_raw", version=2)
    assert v0_orders.to_pylist() == v1_orders.to_pylist()
    null_pk = faults.corrupt_records[2].record_pk
    assert all(row["order_id"] != null_pk for row in v0_orders.to_pylist())
    assert any(
        row["order_id"] == null_pk and row["customer_id"] is None
        for row in v2_orders.to_pylist()
    )

    v1_telemetry = read_table_version(
        table_path.parent / "telemetry_events_raw", version=1
    ).to_pylist()
    assert all("delay_mins" in json.loads(row["payload_json"]) for row in v1_telemetry)
    assert all(
        "eta_slip_minutes" not in json.loads(row["payload_json"])
        for row in v1_telemetry
    )

    dgt_path = table_path.parent / "external_dgt_incidents_raw"
    assert read_table_version(dgt_path, version=0).num_rows == 0
    v1_dgt = read_table_version(dgt_path, version=1).to_pylist()
    v2_dgt = read_table_version(dgt_path, version=2).to_pylist()
    assert len(v1_dgt) == 2
    assert len(v2_dgt) == 4
    assert len({row["snapshot_sha256"] for row in v1_dgt}) == 1
    assert len({row["snapshot_sha256"] for row in v2_dgt}) == 1
    assert v1_dgt[0]["snapshot_sha256"] != v2_dgt[0]["snapshot_sha256"]


def test_delta_version_diffs_are_meaningful_and_exact(bronze_dir: Path) -> None:
    fuel_path = bronze_dir / "external_fuel_prices_raw"
    v0_to_v1 = diff_table_versions(fuel_path, 0, 1, key_columns=("province_id",))
    assert v0_to_v1.rows_before == 0
    assert v0_to_v1.rows_after == 8
    assert len(v0_to_v1.added_rows) == 8
    assert v0_to_v1.removed_rows == ()
    assert v0_to_v1.changed_keys == ()

    erp_inventory = bronze_dir / "erp_inventory_raw"
    v0_to_v1_erp = diff_table_versions(
        erp_inventory, 0, 1, key_columns=("node_id", "sku_id")
    )
    assert v0_to_v1_erp.added_rows == ()
    assert v0_to_v1_erp.removed_rows == ()
    assert v0_to_v1_erp.changed_keys == ()

    v1_to_v2_erp = diff_table_versions(
        erp_inventory, 1, 2, key_columns=("node_id", "sku_id")
    )
    assert v1_to_v2_erp.rows_before == v1_to_v2_erp.rows_after
    assert set(v1_to_v2_erp.changed_keys) == {
        "TERM-PUE:PP-HOMO-25",
        "TERM-PUE:ADD-LUB-40",
    }
    removed = {row["quantity_t"] for row in v1_to_v2_erp.removed_rows}
    added = {row["quantity_t"] for row in v1_to_v2_erp.added_rows}
    assert -450.0 in added
    assert -450.0 not in removed

    orders_path = bronze_dir / "erp_orders_raw"
    v1_to_v2_orders = diff_table_versions(orders_path, 1, 2)
    assert v1_to_v2_orders.rows_after == v1_to_v2_orders.rows_before + 2
    assert len(v1_to_v2_orders.added_rows) == 2
    assert v1_to_v2_orders.removed_rows == ()

    telemetry_path = bronze_dir / "telemetry_events_raw"
    v1_to_v2_telemetry = diff_table_versions(telemetry_path, 1, 2)
    assert len(v1_to_v2_telemetry.added_rows) == 12
    assert len(v1_to_v2_telemetry.removed_rows) == 12


def test_delta_writer_rejects_skipped_or_duplicate_versions(
    tmp_path: Path,
) -> None:
    table_path = tmp_path / "probe"
    table = pa.table({"id": [1, 2]})
    commit = write_table_version(table_path, table, expected_version=0)
    assert commit.version == 0
    with pytest.raises(DeltaVersionError):
        write_table_version(table_path, table, expected_version=0)
    with pytest.raises(DeltaVersionError):
        write_table_version(table_path, table, expected_version=2)
    assert delta_log_versions(table_path) == (0,)
    write_table_version(table_path, pa.table({"id": [1, 2, 3]}), expected_version=1)
    assert delta_log_versions(table_path) == (0, 1)
    assert read_table_version(table_path, version=0).num_rows == 2
    assert read_table_version(table_path, version=1).num_rows == 3


def test_bronze_history_is_deterministic_across_runs(
    tmp_path: Path,
    dataset: SyntheticDataset,
) -> None:
    first_dir = tmp_path / "first"
    second_dir = tmp_path / "second"
    first = build_bronze_history(first_dir, dataset=dataset)
    second = build_bronze_history(second_dir, dataset=dataset)

    assert first.row_counts == second.row_counts
    assert first.dirty_report == second.dirty_report
    assert [commit.table_name for commit in first.commits] == [
        commit.table_name for commit in second.commits
    ]
    for table_name in BRONZE_TABLES:
        for version in (0, 1, 2):
            left = read_table_version(first_dir / table_name, version=version)
            right = read_table_version(second_dir / table_name, version=version)
            assert left.to_pylist() == right.to_pylist()


def test_delta_writer_lock_serializes_concurrent_commits(tmp_path: Path) -> None:
    table_path = tmp_path / "probe"
    write_table_version(table_path, pa.table({"id": [0]}), expected_version=0)
    barrier = threading.Barrier(2)
    outcomes: list[str] = []

    def _writer(value: int) -> None:
        barrier.wait()
        try:
            write_table_version(
                table_path,
                pa.table({"id": [value]}),
                expected_version=1,
            )
        except DeltaVersionError:
            outcomes.append(f"rejected-{value}")
        else:
            outcomes.append(f"committed-{value}")

    threads = [threading.Thread(target=_writer, args=(value,)) for value in (1, 2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(outcomes) == 2
    assert sum(outcome.startswith("committed-") for outcome in outcomes) == 1
    assert sum(outcome.startswith("rejected-") for outcome in outcomes) == 1
    assert delta_log_versions(table_path) == (0, 1)


def test_failed_build_is_atomic_and_preserves_existing_lakehouse(
    tmp_path: Path,
    dataset: SyntheticDataset,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = tmp_path / "bronze"

    def _fail_on_v1(
        bronze_dir: Path,
        tables: dict[str, pa.Table],
        *,
        expected_version: int,
    ) -> tuple[object, ...]:
        if expected_version == 1:
            raise RuntimeError("simulated mid-version failure")
        return write_versioned_tables(
            bronze_dir, tables, expected_version=expected_version
        )

    monkeypatch.setattr(dirty_injector_module, "write_versioned_tables", _fail_on_v1)
    with pytest.raises(RuntimeError, match="simulated mid-version failure"):
        build_bronze_history(target, dataset=dataset)
    assert not target.exists()
    assert list(tmp_path.iterdir()) == []

    monkeypatch.undo()
    build_bronze_history(target, dataset=dataset)
    original_checksum = _snapshot_digest(target)

    monkeypatch.setattr(dirty_injector_module, "write_versioned_tables", _fail_on_v1)
    with pytest.raises(RuntimeError, match="simulated mid-version failure"):
        build_bronze_history(target, dataset=dataset, overwrite=True)
    assert _snapshot_digest(target) == original_checksum
    assert {entry.name for entry in tmp_path.iterdir()} == {"bronze"}


def _snapshot_digest(bronze_dir: Path) -> str:
    payload = {
        table_name: {
            version: read_table_version(
                bronze_dir / table_name, version=version
            ).to_pylist()
            for version in (0, 1, 2)
        }
        for table_name in BRONZE_TABLES
    }
    return json.dumps(payload, sort_keys=True, default=str)


def test_cli_builds_lakehouse_and_force_replaces_poisoned_state(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    delta_root = tmp_path / "delta"
    bronze_dir = delta_root / "bronze"
    caplog.set_level(logging.INFO)

    assert main(["--delta-root", str(delta_root)]) == 0
    for table_name in BRONZE_TABLES:
        assert delta_log_versions(bronze_dir / table_name) == (0, 1, 2)
    assert any(
        "Built Bronze lakehouse" in record.getMessage() for record in caplog.records
    )

    # Re-running without --force fails cleanly and leaves the lakehouse intact.
    checksum = _snapshot_digest(bronze_dir)
    assert main(["--delta-root", str(delta_root)]) == 1
    assert _snapshot_digest(bronze_dir) == checksum

    # Simulate a poisoned/partial lakehouse and recover atomically with --force.
    poisoned_dir = tmp_path / "poisoned"
    poisoned_bronze = poisoned_dir / "bronze"
    write_table_version(
        poisoned_bronze / "erp_orders_raw",
        pa.table({"order_id": ["PARTIAL"]}),
        expected_version=0,
    )
    assert main(["--delta-root", str(poisoned_dir)]) == 1
    assert delta_log_versions(poisoned_bronze / "erp_orders_raw") == (0,)
    assert main(["--delta-root", str(poisoned_dir), "--force"]) == 0
    for table_name in BRONZE_TABLES:
        assert delta_log_versions(poisoned_bronze / table_name) == (0, 1, 2)


def test_corrupt_record_guards_table_rule_and_mode_detail() -> None:
    erp_rows: dict[str, list[dict[str, object]]] = {
        "erp_orders_raw": [{"order_id": "ORD-1", "customer_id": "CUST-1"}],
        "erp_inventory_raw": [
            {
                "node_id": "TERM-PUE",
                "sku_id": "PP-HOMO-25",
                "quantity_t": 10.0,
                "reserved_t": 0.0,
            }
        ],
        "erp_shipments_raw": [
            {
                "shipment_id": "SHP-1",
                "mode": "TRUCK",
                "depart_at": datetime(2027, 1, 1, tzinfo=UTC),
                "eta_at": datetime(2027, 1, 2, tzinfo=UTC),
            }
        ],
    }
    with pytest.raises(ValueError, match="expects source_table='inventory'"):
        _apply_corrupt_record(
            erp_rows,
            source_table="orders",
            record_pk="TERM-PUE:PP-HOMO-25",
            rejection_rule="negative_stock",
            corrupt_value=-450.0,
            detail="quantity_t=-450 t is below zero",
        )
    with pytest.raises(ValueError, match="invalid_enum_mode detail"):
        _apply_corrupt_record(
            erp_rows,
            source_table="shipments",
            record_pk="SHP-1",
            rejection_rule="invalid_enum_mode",
            corrupt_value=None,
            detail="mode detail removed by generator refactor",
        )
    assert erp_rows["erp_shipments_raw"][0]["mode"] == "TRUCK"
