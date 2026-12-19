"""Integration tests for REData Bronze Delta ingestion (D14, D16)."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from deltalake import DeltaTable

from control_tower.config import Settings
from control_tower.external.ree_redata import (
    GRID_CARBON_TABLE,
    SNAPSHOT_FILENAME,
    ingest_grid_carbon_feed,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
SNAPSHOT_DIR = REPO_ROOT / "data" / "external" / "snapshots"


def _unexpected_network(request: httpx.Request) -> httpx.Response:
    raise AssertionError(f"Snapshot mode must not perform HTTP: {request.url}")


def _carbon_payload() -> dict[str, Any]:
    return {
        "data": {"type": "Emisiones", "id": "gen7"},
        "included": [
            {
                "type": "tCO2 eq./MWh",
                "id": "MWh",
                "attributes": {
                    "title": "tCO2 eq./MWh",
                    "magnitude": "tCO2 eq./MWh",
                    "values": [
                        {
                            "value": 0.1745,
                            "percentage": 1,
                            "datetime": "2026-12-17T00:00:00.000+01:00",
                        }
                    ],
                },
            }
        ],
    }


def _price_payload() -> dict[str, Any]:
    start = datetime.fromisoformat("2026-12-17T00:00:00+01:00")
    values = [
        {
            "value": 150.0 + hour,
            "percentage": 0.5,
            "datetime": (start + timedelta(hours=hour)).isoformat(),
        }
        for hour in range(24)
    ]
    return {
        "data": {"type": "Precios mercado peninsular en tiempo real", "id": "mer13"},
        "included": [
            {
                "type": "Precio mercado spot",
                "id": "600",
                "attributes": {
                    "title": "Precio mercado spot",
                    "magnitude": "price",
                    "values": values,
                },
            }
        ],
    }


def _live_transport() -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/generacion/no-renovables-detalle-emisiones-CO2"):
            return httpx.Response(200, json=_carbon_payload())
        if request.url.path.endswith("/mercados/precios-mercados-tiempo-real"):
            return httpx.Response(200, json=_price_payload())
        raise AssertionError(f"Unexpected request: {request.url}")

    return httpx.MockTransport(handler)


def test_ingest_snapshot_mode_writes_delta_bronze_table(tmp_path: Path) -> None:
    settings = Settings(
        delta_root=tmp_path / "delta",
        external_feeds_mode="snapshot",
    )

    status = ingest_grid_carbon_feed(
        settings,
        snapshot_dir=SNAPSHOT_DIR,
        transport=httpx.MockTransport(_unexpected_network),
    )

    assert status.table == GRID_CARBON_TABLE
    assert status.row_count == 72
    assert status.mode == "snapshot"
    assert status.requested_mode == "snapshot"
    assert status.degraded is False
    manifest = json.loads((SNAPSHOT_DIR / "manifest.json").read_text(encoding="utf-8"))
    assert status.snapshot_sha256 == manifest["snapshots"][SNAPSHOT_FILENAME]["sha256"]
    table_path = Path(status.table_path)
    assert table_path == tmp_path / "delta" / "bronze" / GRID_CARBON_TABLE
    assert (table_path / "_delta_log").is_dir()

    table = DeltaTable(str(table_path)).to_pyarrow_table()
    assert table.num_rows == 72
    assert set(table.column("fetch_mode").to_pylist()) == {"snapshot"}
    assert set(table.column("degraded").to_pylist()) == {False}
    assert set(table.column("source").to_pylist()) == {"ree_redata"}
    assert set(table.column("carbon_intensity_gco2_kwh").to_pylist()) == {
        174.494,
        182.711,
        190.678,
    }
    assert all(
        value > 100.0 for value in table.column("electricity_price_eur_mwh").to_pylist()
    )
    timestamps = table.column("timestamp_utc").to_pylist()
    assert timestamps == sorted(timestamps)
    assert all(ts.tzinfo is not None for ts in timestamps)


def test_ingest_live_mode_persists_snapshot_and_writes_delta(tmp_path: Path) -> None:
    settings = Settings(delta_root=tmp_path / "delta", external_feeds_mode="live")
    snapshot_dir = tmp_path / "snapshots"

    status = ingest_grid_carbon_feed(
        settings,
        mode="live",
        snapshot_dir=snapshot_dir,
        transport=_live_transport(),
        backoff_base_seconds=0.0,
    )

    assert status.mode == "live"
    assert status.requested_mode == "live"
    assert status.degraded is False
    assert status.row_count == 24
    assert (snapshot_dir / SNAPSHOT_FILENAME).exists()
    manifest = json.loads((snapshot_dir / "manifest.json").read_text(encoding="utf-8"))
    assert status.snapshot_sha256 == manifest["snapshots"][SNAPSHOT_FILENAME]["sha256"]

    table = DeltaTable(str(Path(status.table_path))).to_pyarrow_table()
    assert table.num_rows == 24
    assert set(table.column("fetch_mode").to_pylist()) == {"live"}
    assert set(table.column("requested_mode").to_pylist()) == {"live"}
    assert set(table.column("degraded").to_pylist()) == {False}
    prices = table.column("electricity_price_eur_mwh").to_pylist()
    assert prices[0] == 150.0
    assert prices[-1] == 173.0


def test_ingest_live_failure_falls_back_degraded_to_snapshot(tmp_path: Path) -> None:
    settings = Settings(delta_root=tmp_path / "delta", external_feeds_mode="live")

    def failing(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": "boom"})

    status = ingest_grid_carbon_feed(
        settings,
        mode="live",
        snapshot_dir=SNAPSHOT_DIR,
        transport=httpx.MockTransport(failing),
        max_attempts=1,
        backoff_base_seconds=0.0,
    )

    assert status.requested_mode == "live"
    assert status.mode == "snapshot"
    assert status.degraded is True
    assert status.error is not None
    assert status.row_count == 72

    table = DeltaTable(str(Path(status.table_path))).to_pyarrow_table()
    assert set(table.column("fetch_mode").to_pylist()) == {"snapshot"}
    assert set(table.column("degraded").to_pylist()) == {True}
