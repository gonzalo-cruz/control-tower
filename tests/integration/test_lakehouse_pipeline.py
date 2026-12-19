"""E2E contract tests for make seed/pipeline, Delta v0..v2, health and fallback."""

from __future__ import annotations

import time
from decimal import Decimal
from pathlib import Path

import duckdb
import httpx
import psycopg
import pytest

from control_tower.config import Settings
from control_tower.db.seed import seed_erp_postgres
from control_tower.external.dgt_datex2 import load_raw_snapshot
from control_tower.external.snapshots import load_manifest
from control_tower.lakehouse.delta_io import read_bronze_version, read_table_version
from control_tower.lakehouse.dirty_injector import BRONZE_TABLES, build_bronze_history
from control_tower.lakehouse.ingest import collect_external_feed_rows, run_pipeline
from control_tower.synthetic.generator import generate_dataset

REPO_ROOT = Path(__file__).resolve().parents[2]
SNAPSHOT_DIR = REPO_ROOT / "data" / "external" / "snapshots"
EXPECTED_QUARANTINE_RULES = {
    ("inventory", "negative_stock"),
    ("orders", "duplicate_primary_key"),
    ("orders", "null_required_field"),
    ("shipments", "invalid_enum_mode"),
    ("inventory", "negative_reserved"),
    ("shipments", "eta_before_depart"),
    ("external_dgt_incidents_raw", "malformed_xml_unclosed_element"),
    ("external_dgt_incidents_raw", "missing_coordinates"),
}


def test_seed_erp_postgres_is_idempotent_and_matches_generator() -> None:
    settings = Settings()
    try:
        with psycopg.connect(settings.database_url, connect_timeout=2):
            pass
    except psycopg.OperationalError as exc:
        pytest.skip(f"PostgreSQL unavailable at {settings.database_url}: {exc}")

    dataset = generate_dataset()
    try:
        first = seed_erp_postgres(dataset=dataset)
        second = seed_erp_postgres(dataset=dataset)
        assert second.applied_migrations == ()
        assert first.customers == len(dataset.erp_baseline.customers) == 18
        assert first.orders == len(dataset.erp_baseline.orders) == 432
        assert first.shipments == len(dataset.erp_baseline.shipments) == 864
        assert first.allocations == len(dataset.erp_baseline.allocations) == 864
        assert first.inventory == len(dataset.erp_baseline.inventory) == 31

        with psycopg.connect(settings.database_url) as conn:
            counts: dict[str, int] = {}
            for table in (
                "customers",
                "orders",
                "shipments",
                "allocations",
                "inventory",
            ):
                row = conn.execute(f"SELECT count(*) FROM erp.{table}").fetchone()  # noqa: S608
                assert row is not None
                counts[table] = int(row[0])
            vip = conn.execute(
                "SELECT tier, sla_penalty_eur_per_hour, stoppage_cliff_eur, "
                "stoppage_threshold_hours "
                "FROM erp.customers WHERE customer_id = 'CUST-IBERPLAST'"
            ).fetchone()
        assert counts == {
            "customers": 18,
            "orders": 432,
            "shipments": 864,
            "allocations": 864,
            "inventory": 31,
        }
        assert vip == ("VIP", Decimal("1200.00"), Decimal("0.00"), 36)
    finally:
        with psycopg.connect(settings.database_url) as conn:
            conn.execute(
                "TRUNCATE TABLE erp.allocations, erp.shipments, erp.orders, "
                "erp.inventory, erp.customers"
            )


def test_snapshot_pipeline_e2e_under_15s(tmp_path: Path) -> None:
    dataset = generate_dataset()
    settings = Settings(
        delta_root=tmp_path / "delta",
        external_feeds_mode="snapshot",
    )
    started = time.perf_counter()
    report = run_pipeline(
        settings,
        dataset=dataset,
        snapshot_dir=SNAPSHOT_DIR,
        output_dir=tmp_path / "outputs",
    )
    elapsed = time.perf_counter() - started
    assert elapsed < 15.0, f"snapshot pipeline took {elapsed:.2f}s"
    assert report.healthy
    assert report.health.healthy
    assert report.bronze_commits == len(BRONZE_TABLES) * 3 == 30
    assert report.dbt_status == "passed"
    assert (tmp_path / "outputs" / "lakehouse_health.json").is_file()

    bronze_dir = tmp_path / "delta" / "bronze"
    for table_name in BRONZE_TABLES:
        for version in (0, 1, 2):
            log_file = bronze_dir / table_name / "_delta_log" / f"{version:020d}.json"
            assert log_file.is_file()
    v0 = read_bronze_version(bronze_dir, 0)
    v1 = read_bronze_version(bronze_dir, 1)
    v2 = read_bronze_version(bronze_dir, 2)
    assert v0["external_dgt_incidents_raw"].num_rows == 0
    assert v1["external_fuel_prices_raw"].num_rows == 8
    assert v1["external_weather_raw"].num_rows == 8
    assert v1["external_osrm_routes_raw"].num_rows == 17
    assert v1["external_dgt_incidents_raw"].num_rows == 793
    assert v1["external_grid_carbon_raw"].num_rows == 72
    assert v2["external_dgt_incidents_raw"].num_rows == 795
    assert read_table_version(bronze_dir / "erp_orders_raw", version=2).num_rows == 434

    transitions = {
        (item.from_version, item.to_version): item
        for item in report.health.delta.transitions
    }
    v0_v1 = transitions[(0, 1)]
    assert v0_v1.added_rows_total == 8 + 8 + 17 + 793 + 72
    assert set(v0_v1.changed_tables) == {
        "external_fuel_prices_raw",
        "external_weather_raw",
        "external_osrm_routes_raw",
        "external_dgt_incidents_raw",
        "external_grid_carbon_raw",
    }
    v1_v2 = {item.table_name: item for item in transitions[(1, 2)].tables}
    assert v1_v2["erp_orders_raw"].added_rows == 2
    assert set(v1_v2["erp_inventory_raw"].changed_keys) == {
        "TERM-PUE:ADD-LUB-40",
        "TERM-PUE:PP-HOMO-25",
    }
    assert (
        len(
            v1_v2["shipments"].changed_keys
            if "shipments" in v1_v2
            else v1_v2["erp_shipments_raw"].changed_keys
        )
        == 2
    )
    assert len(v1_v2["telemetry_events_raw"].changed_keys) == 12
    assert v1_v2["external_dgt_incidents_raw"].added_rows == 2
    assert v1_v2["external_fuel_prices_raw"].added_rows == 0

    feeds = {item.feed: item for item in report.health.feeds.feeds}
    assert set(feeds) == {
        "miteco_fuel_prices",
        "open_meteo_weather",
        "osrm_routes",
        "dgt_datex2",
        "ree_redata_grid",
    }
    manifest = load_manifest(SNAPSHOT_DIR)
    _raw_xml, dgt_manifest = load_raw_snapshot(SNAPSHOT_DIR)
    expected_shas = {
        "miteco_fuel_prices": manifest.snapshots["miteco_fuel_prices.json"].sha256,
        "open_meteo_weather": manifest.snapshots["open_meteo_weather.json"].sha256,
        "osrm_routes": manifest.snapshots["osrm_routes.json"].sha256,
        "ree_redata_grid": manifest.snapshots["ree_redata_grid.json"].sha256,
        "dgt_datex2": dgt_manifest.sha256,
    }
    for feed, record in feeds.items():
        assert record.status == "ok"
        assert record.healthy
        assert record.mode == "snapshot"
        assert record.snapshot_sha256_verified
        assert record.snapshot_sha256 == (expected_shas[feed],)
        assert record.age_hours is not None and record.age_hours >= 0.0

    quarantine = report.health.quarantine
    assert quarantine.available and quarantine.healthy
    assert quarantine.injected_expected_records == 8
    assert quarantine.injected_quarantined_records == 8
    assert quarantine.injected_missing_records == ()
    assert quarantine.coverage_pct == 100.0
    assert quarantine.phantom_shortfall_tonnes == 450.0
    assert quarantine.corrupt_negative_stock_value_t == -450.0
    assert quarantine.clean_inventory_quantity_t == pytest.approx(114.247)
    assert quarantine.prevented_misallocation_eur == 184_200.0
    assert quarantine.would_trigger_phantom_infeasible
    assert quarantine.extra_quarantine_records >= 365
    assert quarantine.total_quarantine_records == (
        quarantine.injected_quarantined_records + quarantine.extra_quarantine_records
    )

    warehouse_path = tmp_path / "control_tower.duckdb"
    con = duckdb.connect(str(warehouse_path), read_only=True)
    try:
        assert con.execute("select count(*) from silver.orders").fetchone() == (432,)
        assert con.execute("select count(*) from silver.inventory").fetchone() == (29,)
        assert con.execute("select count(*) from silver.shipments").fetchone() == (862,)
        assert con.execute("select count(*) from silver.grid_carbon").fetchone() == (
            72,
        )
        assert con.execute("select count(*) from silver.dgt_incidents").fetchone() == (
            423,
        )
        assert con.execute("select count(*) from gold.network_edges").fetchone() == (
            67,
        )
        rules = {
            (row[0], row[1])
            for row in con.execute(
                "select source_table, rejection_rule from silver.quarantine_records"
            ).fetchall()
        }
        assert rules >= EXPECTED_QUARANTINE_RULES
        groups = {
            row[0]
            for row in con.execute(
                "select distinct metric_group from gold.lakehouse_health_metrics"
            ).fetchall()
        }
        assert groups == {
            "D2_DELTA_TIME_TRAVEL",
            "D14_FEED_PROVENANCE",
            "D16_SCOPE3_CARBON",
        }
    finally:
        con.close()

    # Snapshot-mode ingestion and Bronze commits are byte-for-byte deterministic.
    collection = collect_external_feed_rows(mode="snapshot", snapshot_dir=SNAPSHOT_DIR)
    second_bronze = tmp_path / "delta_second" / "bronze"
    build_bronze_history(
        second_bronze,
        dataset=dataset,
        external_rows=collection.rows,
        dgt_snapshot_sha256=collection.dgt_snapshot_sha256,
    )
    for version in (0, 1, 2):
        left = read_bronze_version(bronze_dir, version)
        right = read_bronze_version(second_bronze, version)
        for table_name in BRONZE_TABLES:
            assert left[table_name].to_pylist() == right[table_name].to_pylist()


def test_live_feed_collection_falls_back_to_degraded_snapshots() -> None:
    def failing(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"error": "upstream down"})

    collection = collect_external_feed_rows(
        mode="live",
        snapshot_dir=SNAPSHOT_DIR,
        transport=httpx.MockTransport(failing),
        max_attempts=1,
        backoff_base_seconds=0.0,
    )
    assert [status.feed for status in collection.statuses] == [
        "miteco_fuel_prices",
        "open_meteo_weather",
        "osrm_routes",
        "ree_redata_grid",
        "dgt_datex2",
    ]
    for status in collection.statuses:
        assert status.requested_mode == "live"
        assert status.mode == "snapshot"
        assert status.degraded is True
        assert status.error is not None
        assert status.row_count > 0
    assert collection.rows["external_dgt_incidents_raw"]
    _raw_xml, dgt_manifest = load_raw_snapshot(SNAPSHOT_DIR)
    assert collection.dgt_snapshot_sha256 == dgt_manifest.sha256
