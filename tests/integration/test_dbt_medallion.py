"""E2E contract test: Bronze Delta v2 -> dbt-duckdb Silver/Gold Medallion."""

from __future__ import annotations

import csv
import json
import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import duckdb
import pyarrow as pa
import pytest

from control_tower.external.dgt_datex2 import NETWORK_CORRIDORS, parse_datex2_xml
from control_tower.lakehouse.delta_io import write_table_version, write_versioned_tables
from control_tower.lakehouse.dirty_injector import (
    BRONZE_SCHEMAS,
    build_bronze_history,
)
from control_tower.synthetic.generator import generate_dataset
from control_tower.synthetic.network import NETWORK

REPO_ROOT = Path(__file__).resolve().parents[2]
DBT_PROJECT_DIR = REPO_ROOT / "dbt_project"
SEEDS_DIR = DBT_PROJECT_DIR / "seeds"


def _dbt_executable() -> Path:
    candidate = Path(sys.executable).with_name("dbt")
    if candidate.exists():
        return candidate
    pytest.fail(f"dbt executable not found next to {sys.executable}")
    raise AssertionError("unreachable")


def _run_dbt(
    args: list[str],
    *,
    env: dict[str, str],
    tmp_path: Path,
) -> subprocess.CompletedProcess[str]:
    command = [
        str(_dbt_executable()),
        *args,
        "--profiles-dir",
        ".",
        "--project-dir",
        ".",
        "--target-path",
        str(tmp_path / "dbt_target"),
        "--log-path",
        str(tmp_path / "dbt_logs"),
        "--no-partial-parse",
    ]
    result = subprocess.run(
        command,
        cwd=DBT_PROJECT_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    assert result.returncode == 0, (
        f"dbt {' '.join(args)} failed:\nSTDOUT:\n{result.stdout}\n"
        f"STDERR:\n{result.stderr}"
    )
    return result


def _seed_rows(name: str) -> list[dict[str, str]]:
    with (SEEDS_DIR / name).open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def test_dbt_medallion_build_and_test_green(tmp_path: Path) -> None:
    """Builds Bronze Delta v0..v2, then runs dbt build + dbt test end to end."""
    # Guardrail: static seeds must stay 1:1 with the synthetic network/topology.
    edge_seed = _seed_rows("ref_network_edges.csv")
    assert {row["edge_id"] for row in edge_seed} == {
        edge.edge_id for edge in NETWORK.edges
    }
    node_seed = _seed_rows("ref_network_nodes.csv")
    expected_node_ids = (
        {node.node_id for node in NETWORK.terminals}
        | {node.node_id for node in NETWORK.hubs}
        | {node.node_id for node in NETWORK.customers}
    )
    assert {row["node_id"] for row in node_seed} == expected_node_ids
    corridor_seed = _seed_rows("ref_dgt_corridor_waypoints.csv")
    assert {row["corridor_id"] for row in corridor_seed} == {
        corridor.corridor_id for corridor in NETWORK_CORRIDORS
    }

    dataset = generate_dataset()
    bronze_dir = tmp_path / "delta" / "bronze"
    history = build_bronze_history(bronze_dir, dataset=dataset)
    assert history.row_counts[2]["erp_orders_raw"] == 890
    assert history.dirty_report.expected_quarantined_total == 8

    duckdb_path = tmp_path / "lakehouse.duckdb"
    env = os.environ.copy()
    env["DUCKDB_PATH"] = str(duckdb_path)
    env["BRONZE_DELTA_DIR"] = str(bronze_dir)

    build_result = _run_dbt(["build"], env=env, tmp_path=tmp_path)
    test_result = _run_dbt(["test"], env=env, tmp_path=tmp_path)
    assert "Completed successfully" in build_result.stdout
    assert "Completed successfully" in test_result.stdout

    con = duckdb.connect(str(duckdb_path), read_only=True)
    try:
        assert con.execute("select count(*) from silver.orders").fetchone() == (888,)
        assert con.execute("select count(*) from silver.inventory").fetchone() == (64,)
        assert con.execute("select count(*) from silver.shipments").fetchone() == (
            1776,
        )
        assert con.execute(
            "select count(*), count(eta_slip_minutes) from silver.telemetry_events"
        ).fetchone() == (1776, 1776)
        assert con.execute("select count(*) from silver.fuel_prices").fetchone() == (
            14,
        )
        assert con.execute(
            "select count(*) from silver.weather_conditions"
        ).fetchone() == (18,)
        assert con.execute("select count(*) from silver.dgt_incidents").fetchone() == (
            2,
        )
        assert con.execute("select count(*) from silver.grid_carbon").fetchone() == (
            24,
        )

        quarantine = con.execute(
            "select source_table, rejection_rule, record_pk "
            "from silver.quarantine_records"
        ).fetchall()
        assert len(quarantine) == 8
        assert {(row[0], row[1]) for row in quarantine} == {
            ("inventory", "negative_stock"),
            ("orders", "duplicate_primary_key"),
            ("orders", "null_required_field"),
            ("shipments", "invalid_enum_mode"),
            ("inventory", "negative_reserved"),
            ("shipments", "eta_before_depart"),
            (
                "external_dgt_incidents_raw",
                "malformed_xml_unclosed_element",
            ),
            ("external_dgt_incidents_raw", "missing_coordinates"),
        }
        assert con.execute(
            "select count(*) from silver.inventory "
            "where quantity_t < 0 or reserved_t < 0"
        ).fetchone() == (0,)

        edge_summary = con.execute(
            """
            select
                count(*),
                count(fuel_price_eur_per_l),
                count(temperature_c),
                count(grid_carbon_gco2_kwh),
                count(geometry_geojson),
                count(diesel_eur_per_km),
                sum(case when active_dgt_incidents > 0 then 1 else 0 end)
            from gold.network_edges
            """
        ).fetchone()
        assert edge_summary is not None
        total_edges, fuel_edges, weather_edges, grid_edges = edge_summary[:4]
        osrm_edges, diesel_edges, traffic_edges = edge_summary[4:]
        assert total_edges == 139
        assert fuel_edges == weather_edges == grid_edges == 139
        assert osrm_edges == 45
        assert diesel_edges == 93
        assert traffic_edges > 0

        misaligned_rail = con.execute(
            """
            select count(*)
            from gold.network_edges
            where mode = 'RAIL'
              and abs(
                  co2_kg_per_tonne_enriched
                  - effective_distance_km * rail_gco2_per_t_km / 1000.0
              ) > 0.01
            """
        ).fetchone()
        assert misaligned_rail == (0,)

        dep_summary = con.execute(
            "select count(*), count(distinct shipment_id) from gold.dependency_graph"
        ).fetchone()
        assert dep_summary == (1776, 1776)
        expected_hours = dataset.ground_truth.baseline_reference.hub_buffer_hours
        actual_hours = {
            (hub_id, sku_id): hours
            for hub_id, sku_id, hours in con.execute(
                "select distinct hub_id, sku_id, hours_to_buffer_depletion "
                "from gold.dependency_graph"
            ).fetchall()
        }
        for hub_id, sku_map in expected_hours.items():
            for sku_id, hours in sku_map.items():
                if (hub_id, sku_id) in actual_hours:
                    assert actual_hours[(hub_id, sku_id)] == pytest.approx(
                        hours, abs=0.1
                    )
        assert actual_hours[("HUB-MAD", "PP-HOMO-25")] == pytest.approx(24.0)
        assert actual_hours[("HUB-VAL", "PP-HOMO-25")] == pytest.approx(18.0)

        exposure_summary = con.execute(
            "select count(*), count(distinct order_id) from gold.order_exposure"
        ).fetchone()
        assert exposure_summary == (888, 888)
        assert con.execute(
            "select count(*) from gold.order_exposure "
            "where exposure_eur < route_cost_eur - 0.01"
        ).fetchone() == (0,)

        metric_groups = {
            row[0]
            for row in con.execute(
                "select distinct metric_group from gold.lakehouse_health_metrics"
            ).fetchall()
        }
        assert metric_groups == {
            "D2_DELTA_TIME_TRAVEL",
            "D14_FEED_PROVENANCE",
            "D16_SCOPE3_CARBON",
        }
        assert con.execute(
            "select count(*) from gold.lakehouse_health_metrics "
            "where metric_name = 'bronze_delta_latest_version' "
            "and metric_value = 2"
        ).fetchone() == (10,)
        assert con.execute(
            "select count(*) from gold.lakehouse_health_metrics "
            "where metric_name = 'feed_row_count' "
            "and metric_value > 0"
        ).fetchone() == (5,)
        assert con.execute(
            "select metric_value from gold.lakehouse_health_metrics "
            "where metric_name = 'silver_quarantine_records_total'"
        ).fetchone() == (8.0,)
    finally:
        con.close()


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _bronze_dgt_row(
    record_pk: str,
    situation_id: str | None,
    raw_xml: str,
    base_time: datetime,
) -> dict[str, object]:
    return {
        "record_pk": record_pk,
        "situation_id": situation_id,
        "record_id": record_pk,
        "raw_xml": raw_xml,
        "source": "DGT DATEX II",
        "source_url": "https://nap.dgt.es/datex2/v3/dgt/SituationPublication/datex2_v37.xml",
        "requested_mode": "snapshot",
        "fetch_mode": "snapshot",
        "degraded": False,
        "snapshot_sha256": "0" * 64,
        "fetched_at": base_time,
        "ingested_at": base_time,
    }


def _fixture_dgt_rows(raw_xml: bytes, base_time: datetime) -> list[dict[str, object]]:
    root = ET.fromstring(raw_xml)  # noqa: S314
    rows: list[dict[str, object]] = []
    for situation in root.iter():
        if _local_name(str(situation.tag)) != "situation":
            continue
        situation_id = situation.attrib.get("id")
        index = 0
        for child in list(situation):
            if _local_name(str(child.tag)) != "situationRecord":
                continue
            index += 1
            record_id = child.attrib.get("id") or (
                f"{situation_id or 'unknown'}#{index}"
            )
            rows.append(
                _bronze_dgt_row(
                    record_id,
                    situation_id,
                    ET.tostring(child, encoding="unicode"),
                    base_time,
                )
            )
    return rows


def _synthetic_record(
    record_id: str,
    *,
    severity: str | None = None,
    management: str | None = None,
    lane_usage: str | None = None,
    road_closed: bool = False,
) -> str:
    parts = [
        f'<situationRecord id="{record_id}" '
        'xsi:type="sit:RoadOrCarriagewayOrLaneManagement">'
    ]
    if severity is not None:
        parts.append(f"<severity>{severity}</severity>")
    if management is not None:
        parts.append(
            "<roadOrCarriagewayOrLaneManagementType>"
            f"{management}"
            "</roadOrCarriagewayOrLaneManagementType>"
        )
    if lane_usage is not None:
        parts.append(f"<laneUsage>{lane_usage}</laneUsage>")
    if road_closed:
        parts.append("<roadClosed>true</roadClosed>")
    parts.append(
        "<pointCoordinates>"
        "<latitude>40.423</latitude>"
        "<longitude>-3.561</longitude>"
        "</pointCoordinates>"
    )
    parts.append("</situationRecord>")
    return "".join(parts)


def _synthetic_dgt_records() -> list[tuple[str, str]]:
    specs: list[tuple[str, dict[str, Any]]] = [
        # Full closure must escalate to NEGRO regardless of low severity.
        (
            "PARITY-ROADCLOSED-LOW",
            {"severity": "low", "management": "roadClosed"},
        ),
        # Literal <roadClosed> without management_type is not a closure.
        (
            "PARITY-ROADCLOSED-ELEMENT",
            {"severity": "low", "road_closed": True},
        ),
        # carriagewayClosures with no laneUsage is a full closure -> NEGRO.
        (
            "PARITY-CARRIAGEWAY-NO-LANES",
            {"severity": "medium", "management": "carriagewayClosures"},
        ),
        # Partial lane closure: medium severity -> NARANJA, not full.
        (
            "PARITY-CARRIAGEWAY-PARTIAL",
            {
                "severity": "medium",
                "management": "carriagewayClosures",
                "lane_usage": "entryLane",
            },
        ),
        # Explicit all-lanes usage triggers full closure -> NEGRO.
        (
            "PARITY-CARRIAGEWAY-ALL-LANES",
            {
                "severity": "low",
                "management": "carriagewayClosures",
                "lane_usage": "allLanesCompleteCarriageway",
            },
        ),
        # laneClosures + high -> ROJO, Force Majeure eligible.
        (
            "PARITY-LANECLOSURE-HIGH",
            {
                "severity": "high",
                "management": "laneClosures",
                "lane_usage": "leftLane",
            },
        ),
        # Non-closure with high severity -> ROJO but not Force Majeure.
        (
            "PARITY-NONCLOSURE-HIGH",
            {
                "severity": "high",
                "management": "narrowLanes",
                "lane_usage": "leftLane",
            },
        ),
        # Missing severity defaults to AMARILLO.
        (
            "PARITY-NO-SEVERITY",
            {
                "management": "laneClosures",
                "lane_usage": "leftLane",
            },
        ),
    ]
    return [
        (record_id, _synthetic_record(record_id, **kwargs))
        for record_id, kwargs in specs
    ]


def _run_dbt_selection(
    selection: list[str],
    *,
    env: dict[str, str],
    tmp_path: Path,
) -> None:
    _run_dbt(
        ["seed", "--select", "ref_dgt_corridor_waypoints"],
        env=env,
        tmp_path=tmp_path,
    )
    _run_dbt(
        ["run", "--select", *selection],
        env=env,
        tmp_path=tmp_path,
    )


def test_dgt_staging_classification_matches_connector(tmp_path: Path) -> None:
    """Parity guardrail: Silver DGT classification matches _classify_incident."""
    base_time = datetime(2027, 1, 1, tzinfo=UTC)
    fixture_path = REPO_ROOT / "tests" / "fixtures" / "dgt_datex2_real_sample.xml"
    fixture_raw = fixture_path.read_bytes()
    connector_fixture = parse_datex2_xml(fixture_raw, fetched_at=base_time)
    rows = _fixture_dgt_rows(fixture_raw, base_time)

    synthetic_records = _synthetic_dgt_records()
    synthetic_xml = (
        '<payload xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
        '<situation id="S-PARITY">'
        + "".join(snippet for _, snippet in synthetic_records)
        + "</situation></payload>"
    ).encode()
    connector_synthetic = parse_datex2_xml(synthetic_xml, fetched_at=base_time)
    for record_id, snippet in synthetic_records:
        rows.append(_bronze_dgt_row(record_id, "S-PARITY", snippet, base_time))

    expected = {
        incident.incident_id: incident
        for incident in (*connector_fixture.incidents, *connector_synthetic.incidents)
    }
    assert len(expected) == 6 + len(synthetic_records)

    bronze_dir = tmp_path / "delta" / "bronze"
    table = pa.Table.from_pylist(
        rows, schema=BRONZE_SCHEMAS["external_dgt_incidents_raw"]
    )
    write_table_version(
        bronze_dir / "external_dgt_incidents_raw",
        table,
        expected_version=0,
    )

    duckdb_path = tmp_path / "parity.duckdb"
    env = os.environ.copy()
    env["DUCKDB_PATH"] = str(duckdb_path)
    env["BRONZE_DELTA_DIR"] = str(bronze_dir)
    _run_dbt_selection(
        ["stg_external_dgt_incidents"],
        env=env,
        tmp_path=tmp_path,
    )

    con = duckdb.connect(str(duckdb_path), read_only=True)
    try:
        staging_rows = con.execute(
            "select incident_id, alert_level, is_closure, is_full_closure, "
            "force_majeure_eligible, rejection_rule "
            "from staging.stg_external_dgt_incidents"
        ).fetchall()
    finally:
        con.close()

    staging = {
        row[0]: row for row in staging_rows if row[5] is None and row[0] in expected
    }
    assert set(staging) == set(expected)
    for incident_id, incident in expected.items():
        row = staging[incident_id]
        assert (row[1], row[2], row[3], row[4]) == (
            incident.alert_level,
            incident.is_closure,
            incident.is_full_closure,
            incident.force_majeure_eligible,
        ), f"classification drift for {incident_id}"


def test_quarantine_ledger_keeps_null_keys_and_telemetry_faults(
    tmp_path: Path,
) -> None:
    """Guardrail: NULL-key corrupt rows, duplicate telemetry and id mismatch."""
    base_time = datetime(2027, 1, 1, tzinfo=UTC)

    orders = [
        {
            "order_id": None,
            "customer_id": "CUST-A",
            "sku_id": "PP-HOMO-25",
            "quantity_t": 10.0,
            "due_at": base_time,
            "status": "OPEN",
            "source": "test",
            "ingested_at": base_time,
        },
        {
            "order_id": None,
            "customer_id": "CUST-B",
            "sku_id": "PP-HOMO-25",
            "quantity_t": 20.0,
            "due_at": base_time,
            "status": "OPEN",
            "source": "test",
            "ingested_at": base_time,
        },
    ]
    inventory = [
        {
            "node_id": None,
            "sku_id": None,
            "quantity_t": 1.0,
            "reserved_t": 0.0,
            "source": "test",
            "ingested_at": base_time,
        },
        {
            "node_id": None,
            "sku_id": None,
            "quantity_t": 2.0,
            "reserved_t": 0.0,
            "source": "test",
            "ingested_at": base_time,
        },
    ]

    def telemetry_row(
        event_id: str,
        shipment_id: str,
        payload: dict[str, object] | str,
        ingested_at: datetime,
    ) -> dict[str, object]:
        payload_json = payload if isinstance(payload, str) else json.dumps(payload)
        return {
            "event_id": event_id,
            "shipment_id": shipment_id,
            "node_id": "TERM-CAR",
            "observed_at": base_time,
            "payload_json": payload_json,
            "source": "test",
            "ingested_at": ingested_at,
        }

    telemetry = [
        telemetry_row(
            "TEL-OK",
            "SHP-A",
            {"shipment_id": "SHP-A", "delay_mins": 12, "mode": "TRUCK"},
            base_time,
        ),
        telemetry_row(
            "TEL-DUP",
            "SHP-A",
            {"shipment_id": "SHP-A", "delay_mins": 10, "mode": "TRUCK"},
            base_time,
        ),
        telemetry_row(
            "TEL-DUP",
            "SHP-A",
            {"shipment_id": "SHP-A", "delay_mins": 11, "mode": "TRUCK"},
            base_time + timedelta(minutes=1),
        ),
        telemetry_row(
            "TEL-MISMATCH",
            "SHP-A",
            {"shipment_id": "SHP-B", "delay_mins": 5, "mode": "TRUCK"},
            base_time,
        ),
        telemetry_row("TEL-BADJSON", "SHP-A", "{broken", base_time),
        telemetry_row(
            "TEL-NO-DELAY",
            "SHP-A",
            {"shipment_id": "SHP-A", "mode": "TRUCK"},
            base_time,
        ),
    ]

    bronze_dir = tmp_path / "delta" / "bronze"
    tables = {
        "erp_orders_raw": pa.Table.from_pylist(
            orders, schema=BRONZE_SCHEMAS["erp_orders_raw"]
        ),
        "erp_inventory_raw": pa.Table.from_pylist(
            inventory, schema=BRONZE_SCHEMAS["erp_inventory_raw"]
        ),
        "erp_shipments_raw": pa.Table.from_pylist(
            [], schema=BRONZE_SCHEMAS["erp_shipments_raw"]
        ),
        "telemetry_events_raw": pa.Table.from_pylist(
            telemetry, schema=BRONZE_SCHEMAS["telemetry_events_raw"]
        ),
        "external_dgt_incidents_raw": pa.Table.from_pylist(
            [], schema=BRONZE_SCHEMAS["external_dgt_incidents_raw"]
        ),
    }
    write_versioned_tables(bronze_dir, tables, expected_version=0)

    duckdb_path = tmp_path / "edge.duckdb"
    env = os.environ.copy()
    env["DUCKDB_PATH"] = str(duckdb_path)
    env["BRONZE_DELTA_DIR"] = str(bronze_dir)
    _run_dbt_selection(
        [
            "stg_erp_orders",
            "stg_erp_inventory",
            "stg_erp_shipments",
            "stg_telemetry_events",
            "stg_external_dgt_incidents",
            "orders",
            "inventory",
            "telemetry_events",
            "quarantine_records",
        ],
        env=env,
        tmp_path=tmp_path,
    )

    con = duckdb.connect(str(duckdb_path), read_only=True)
    try:
        null_order_rows = con.execute(
            "select count(*) from silver.quarantine_records "
            "where source_table = 'orders' "
            "and record_pk = '<NULL_ORDER_ID>' "
            "and rejection_rule = 'null_required_field'"
        ).fetchone()
        assert null_order_rows == (2,)

        null_inventory_rows = con.execute(
            "select count(*) from silver.quarantine_records "
            "where source_table = 'inventory' "
            "and record_pk = '<NULL_NODE>:<NULL_SKU>' "
            "and rejection_rule = 'null_required_field'"
        ).fetchone()
        assert null_inventory_rows == (2,)

        telemetry_rules = dict(
            con.execute(
                "select rejection_rule, count(*) "
                "from silver.quarantine_records "
                "where source_table = 'telemetry_events' "
                "group by rejection_rule"
            ).fetchall()
        )
        assert telemetry_rules["duplicate_primary_key"] == 1
        assert telemetry_rules["payload_shipment_id_mismatch"] == 1
        assert telemetry_rules["invalid_payload_json"] == 1
        assert telemetry_rules["missing_delay_metric"] == 1

        promoted = dict(
            con.execute(
                "select event_id, count(*) from silver.telemetry_events "
                "group by event_id"
            ).fetchall()
        )
        assert promoted == {"TEL-OK": 1, "TEL-DUP": 1}

        totals = con.execute(
            "select count(*), count(distinct quarantine_id) "
            "from silver.quarantine_records"
        ).fetchone()
        assert totals == (8, 8)
    finally:
        con.close()
