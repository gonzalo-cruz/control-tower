"""Bronze Delta ingestion tests for external feeds in live and snapshot modes."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import httpx
import pytest
from deltalake import DeltaTable

from control_tower.config import Settings
from control_tower.external.bronze import (
    FUEL_TABLE,
    OSRM_TABLE,
    WEATHER_TABLE,
    ingest_external_feeds,
)
from control_tower.external.miteco import SNAPSHOT_FILENAME as MITECO_SNAPSHOT
from control_tower.external.open_meteo import SNAPSHOT_FILENAME as WEATHER_SNAPSHOT
from control_tower.external.osrm import SNAPSHOT_FILENAME as OSRM_SNAPSHOT
from control_tower.external.snapshots import load_manifest

REPO_ROOT = Path(__file__).resolve().parents[2]
SNAPSHOT_DIR = REPO_ROOT / "data" / "external" / "snapshots"

_ENV_NAMES = (
    "ADMIN_API_KEY",
    "APP_MODE",
    "DATABASE_URL",
    "DECISION_ENGINE",
    "DELTA_ROOT",
    "EXTERNAL_FEEDS_MODE",
    "LLM_API_KEY",
    "LLM_BASE_URL",
    "LLM_MODEL",
    "LLM_PROVIDER",
    "MLFLOW_TRACKING_URI",
    "POSTGRES_DB",
    "POSTGRES_PASSWORD",
    "POSTGRES_USER",
    "TYPESAFE_API_KEY",
)


@pytest.fixture(autouse=True)
def _isolated_environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in _ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)


def _unexpected_network(request: httpx.Request) -> httpx.Response:
    raise AssertionError(f"Snapshot mode must not perform HTTP: {request.url}")


def _miteco_payload() -> dict[str, Any]:
    prices = {
        "13": "1,650",
        "21": "1,700",
        "28": "1,600",
        "30": "1,580",
        "43": "1,610",
        "46": "1,590",
        "48": "1,640",
        "50": "1,620",
    }
    return {
        "Fecha": "19/12/2026 11:04:25",
        "ListaEESSPrecio": [
            {
                "IDEESS": str(index),
                "IDProvincia": province_id,
                "Precio Gasoleo A": price,
            }
            for index, (province_id, price) in enumerate(prices.items(), start=1)
        ],
        "ResultadoConsulta": "OK",
    }


def _live_transport(seen: dict[str, int]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        if "minetur" in host or "serviciosmin" in host:
            seen["miteco"] += 1
            return httpx.Response(200, json=_miteco_payload())
        if host == "api.open-meteo.com":
            seen["weather"] += 1
            return httpx.Response(
                200,
                json={
                    "current": {
                        "time": "2026-12-19T10:00",
                        "temperature_2m": 18.4,
                        "wind_speed_10m": 17.6,
                        "wind_gusts_10m": 34.9,
                        "precipitation": 0.0,
                        "rain": 0.0,
                    },
                    "hourly": {"time": ["2026-12-19T10:00"]},
                },
            )
        if host == "marine-api.open-meteo.com":
            seen["marine"] += 1
            return httpx.Response(
                200,
                json={
                    "current": {
                        "time": "2026-12-19T10:00",
                        "wave_height": 1.2,
                        "wind_wave_height": 0.6,
                        "swell_wave_height": 1.0,
                        "wave_period": 5.6,
                    },
                    "hourly": {"time": ["2026-12-19T10:00"]},
                },
            )
        if host == "router.project-osrm.org":
            seen["osrm"] += 1
            return httpx.Response(
                200,
                json={
                    "code": "Ok",
                    "routes": [
                        {
                            "distance": 300_000.0,
                            "duration": 10_800.0,
                            "geometry": {
                                "type": "LineString",
                                "coordinates": [[-3.0, 40.0], [-2.5, 40.5]],
                            },
                        }
                    ],
                },
            )
        raise AssertionError(f"Unexpected host in live ingestion test: {host}")

    return httpx.MockTransport(handler)


def test_ingest_snapshot_mode_writes_three_delta_bronze_tables(
    tmp_path: Path,
) -> None:
    settings = Settings(
        delta_root=tmp_path / "delta",
        external_feeds_mode="snapshot",
    )

    report = ingest_external_feeds(
        settings,
        mode="snapshot",
        snapshot_dir=SNAPSHOT_DIR,
        transport=httpx.MockTransport(_unexpected_network),
    )

    assert set(report.feeds) == {
        "miteco_fuel_prices",
        "open_meteo_weather",
        "osrm_routes",
    }
    expected_rows = {
        "miteco_fuel_prices": 8,
        "open_meteo_weather": 8,
        "osrm_routes": 17,
    }
    manifest = load_manifest(SNAPSHOT_DIR)
    snapshot_files = {
        "miteco_fuel_prices": MITECO_SNAPSHOT,
        "open_meteo_weather": WEATHER_SNAPSHOT,
        "osrm_routes": OSRM_SNAPSHOT,
    }
    for feed_name, status in report.feeds.items():
        assert status.ok is True
        assert status.row_count == expected_rows[feed_name]
        assert status.mode == "snapshot"
        assert status.requested_mode == "snapshot"
        assert status.degraded is False
        assert (
            status.snapshot_sha256
            == manifest.snapshots[snapshot_files[feed_name]].sha256
        )
        table_dir = Path(status.table_path)
        assert (table_dir / "_delta_log").is_dir()

    bronze_dir = tmp_path / "delta" / "bronze"
    fuel_table = DeltaTable(str(bronze_dir / FUEL_TABLE)).to_pyarrow_table()
    weather_table = DeltaTable(str(bronze_dir / WEATHER_TABLE)).to_pyarrow_table()
    osrm_table = DeltaTable(str(bronze_dir / OSRM_TABLE)).to_pyarrow_table()

    assert fuel_table.num_rows == 8
    assert set(fuel_table.column("province_id").to_pylist()) == {
        "13",
        "21",
        "28",
        "30",
        "43",
        "46",
        "48",
        "50",
    }
    assert set(fuel_table.column("fetch_mode").to_pylist()) == {"snapshot"}
    assert set(fuel_table.column("degraded").to_pylist()) == {False}

    assert weather_table.num_rows == 8
    assert set(weather_table.column("node_id").to_pylist()) == {
        "TERM-CAR",
        "TERM-TAR",
        "TERM-HUE",
        "TERM-PUE",
        "TERM-BIL",
        "HUB-MAD",
        "HUB-VAL",
        "HUB-ZAR",
    }
    assert all(
        isinstance(value, str) and '"hourly"' in value
        for value in weather_table.column("raw_weather_json").to_pylist()
    )

    assert osrm_table.num_rows == 17
    corridors = " ".join(osrm_table.column("corridor").to_pylist())
    for motorway in ("AP-7", "A-3", "A-4", "A-2", "AP-68"):
        assert motorway in corridors
    first_geometry = json.loads(osrm_table.column("geometry_geojson").to_pylist()[0])
    assert first_geometry["type"] == "LineString"
    assert len(first_geometry["coordinates"]) >= 2


def test_ingest_live_mode_persists_snapshots_and_writes_delta(
    tmp_path: Path,
) -> None:
    settings = Settings(
        delta_root=tmp_path / "delta",
        external_feeds_mode="live",
    )
    snapshot_dir = tmp_path / "snapshots"
    seen = {"miteco": 0, "weather": 0, "marine": 0, "osrm": 0}

    report = ingest_external_feeds(
        settings,
        mode="live",
        snapshot_dir=snapshot_dir,
        transport=_live_transport(seen),
        backoff_base_seconds=0.0,
    )

    assert seen == {"miteco": 1, "weather": 8, "marine": 8, "osrm": 17}
    manifest = load_manifest(snapshot_dir)
    assert set(manifest.snapshots) == {
        MITECO_SNAPSHOT,
        WEATHER_SNAPSHOT,
        OSRM_SNAPSHOT,
    }
    assert (snapshot_dir / MITECO_SNAPSHOT).exists()
    assert (snapshot_dir / WEATHER_SNAPSHOT).exists()
    assert (snapshot_dir / OSRM_SNAPSHOT).exists()
    snapshot_files = {
        "miteco_fuel_prices": MITECO_SNAPSHOT,
        "open_meteo_weather": WEATHER_SNAPSHOT,
        "osrm_routes": OSRM_SNAPSHOT,
    }
    for feed_name, status in report.feeds.items():
        assert status.ok is True
        assert status.mode == "live"
        assert status.requested_mode == "live"
        assert status.degraded is False
        assert (
            status.snapshot_sha256
            == manifest.snapshots[snapshot_files[feed_name]].sha256
        )

    bronze_dir = tmp_path / "delta" / "bronze"
    fuel_table = DeltaTable(str(bronze_dir / FUEL_TABLE)).to_pyarrow_table()
    weather_table = DeltaTable(str(bronze_dir / WEATHER_TABLE)).to_pyarrow_table()
    osrm_table = DeltaTable(str(bronze_dir / OSRM_TABLE)).to_pyarrow_table()
    assert fuel_table.num_rows == 8
    assert weather_table.num_rows == 8
    assert osrm_table.num_rows == 17
    assert set(fuel_table.column("fetch_mode").to_pylist()) == {"live"}
    assert set(weather_table.column("fetch_mode").to_pylist()) == {"live"}
    assert set(osrm_table.column("fetch_mode").to_pylist()) == {"live"}


def test_ingest_live_failure_falls_back_to_snapshots_and_marks_degraded(
    tmp_path: Path,
) -> None:
    settings = Settings(
        delta_root=tmp_path / "delta",
        external_feeds_mode="live",
    )

    def failing(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"error": "down"})

    report = ingest_external_feeds(
        settings,
        mode="live",
        snapshot_dir=SNAPSHOT_DIR,
        transport=httpx.MockTransport(failing),
        max_attempts=1,
        backoff_base_seconds=0.0,
    )

    for status in report.feeds.values():
        assert status.ok is True
        assert status.requested_mode == "live"
        assert status.mode == "snapshot"
        assert status.degraded is True
        assert status.error is not None

    bronze_dir = tmp_path / "delta" / "bronze"
    fuel_table = DeltaTable(str(bronze_dir / FUEL_TABLE)).to_pyarrow_table()
    weather_table = DeltaTable(str(bronze_dir / WEATHER_TABLE)).to_pyarrow_table()
    osrm_table = DeltaTable(str(bronze_dir / OSRM_TABLE)).to_pyarrow_table()
    assert fuel_table.num_rows == 8
    assert weather_table.num_rows == 8
    assert osrm_table.num_rows == 17
    assert set(fuel_table.column("degraded").to_pylist()) == {True}
    assert set(weather_table.column("degraded").to_pylist()) == {True}
    assert set(osrm_table.column("degraded").to_pylist()) == {True}


def test_ingest_isolates_one_failed_feed_and_writes_partial_bronze(
    tmp_path: Path,
) -> None:
    snapshots = tmp_path / "snapshots"
    shutil.copytree(SNAPSHOT_DIR, snapshots)
    (snapshots / OSRM_SNAPSHOT).unlink()
    settings = Settings(
        delta_root=tmp_path / "delta",
        external_feeds_mode="snapshot",
    )

    report = ingest_external_feeds(
        settings,
        mode="snapshot",
        snapshot_dir=snapshots,
        transport=httpx.MockTransport(_unexpected_network),
    )

    assert report.feeds["miteco_fuel_prices"].ok is True
    assert report.feeds["miteco_fuel_prices"].row_count == 8
    assert report.feeds["open_meteo_weather"].ok is True
    assert report.feeds["open_meteo_weather"].row_count == 8
    osrm_status = report.feeds["osrm_routes"]
    assert osrm_status.ok is False
    assert osrm_status.row_count == 0
    assert osrm_status.mode is None
    assert osrm_status.snapshot_sha256 is None
    assert osrm_status.error is not None
    assert "does not exist" in osrm_status.error

    bronze_dir = tmp_path / "delta" / "bronze"
    assert (bronze_dir / FUEL_TABLE / "_delta_log").is_dir()
    assert (bronze_dir / WEATHER_TABLE / "_delta_log").is_dir()
    assert not (bronze_dir / OSRM_TABLE).exists()
