"""E2E contract test: Bronze Delta v2 -> dbt-duckdb Silver/Gold Medallion."""

from __future__ import annotations

import csv
import os
import subprocess
import sys
from pathlib import Path

import duckdb
import pytest

from control_tower.external.dgt_datex2 import NETWORK_CORRIDORS
from control_tower.lakehouse.dirty_injector import build_bronze_history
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
    assert history.row_counts[2]["erp_orders_raw"] == 434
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
        assert con.execute("select count(*) from silver.orders").fetchone() == (432,)
        assert con.execute("select count(*) from silver.inventory").fetchone() == (29,)
        assert con.execute("select count(*) from silver.shipments").fetchone() == (862,)
        assert con.execute(
            "select count(*), count(eta_slip_minutes) from silver.telemetry_events"
        ).fetchone() == (864, 864)
        assert con.execute("select count(*) from silver.fuel_prices").fetchone() == (8,)
        assert con.execute(
            "select count(*) from silver.weather_conditions"
        ).fetchone() == (8,)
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
        assert total_edges == 67
        assert fuel_edges == weather_edges == grid_edges == 67
        assert osrm_edges == 17
        assert diesel_edges == 43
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
        assert dep_summary == (862, 862)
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
        assert exposure_summary == (432, 432)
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
