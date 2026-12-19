"""Live-mock and offline-snapshot tests for the three external connectors (D14)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from control_tower.external.errors import (
    ExternalFeedError,
    SnapshotIntegrityError,
    SnapshotNotFoundError,
)
from control_tower.external.miteco import (
    PRIMARY_BASE_URL,
    MitecoFuelClient,
)
from control_tower.external.miteco import (
    SNAPSHOT_FILENAME as MITECO_SNAPSHOT,
)
from control_tower.external.nodes import IBERIAN_NODES
from control_tower.external.open_meteo import (
    SNAPSHOT_FILENAME as WEATHER_SNAPSHOT,
)
from control_tower.external.open_meteo import OpenMeteoClient
from control_tower.external.osrm import (
    SNAPSHOT_FILENAME as OSRM_SNAPSHOT,
)
from control_tower.external.osrm import OsrmRouteClient
from control_tower.external.refresh import refresh_miteco_historical_snapshot
from control_tower.external.snapshots import (
    load_manifest,
    load_snapshot,
    verify_all_snapshots,
    write_snapshot,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
SNAPSHOT_DIR = REPO_ROOT / "data" / "external" / "snapshots"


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
    rows = [
        {
            "IDEESS": str(index),
            "IDProvincia": province_id,
            "Precio Gasoleo A": price,
        }
        for index, (province_id, price) in enumerate(prices.items(), start=1)
    ]
    rows.append(
        {
            "IDEESS": "999",
            "IDProvincia": "28",
            "Precio Gasoleo A": "1,700",
        }
    )
    return {
        "Fecha": "19/12/2026 11:04:25",
        "ListaEESSPrecio": rows,
        "ResultadoConsulta": "OK",
    }


def _open_meteo_handler(
    seen: list[str],
) -> Any:
    def handler(request: httpx.Request) -> httpx.Response:
        latitude = float(request.url.params["latitude"])
        longitude = float(request.url.params["longitude"])
        node = next(
            item
            for item in IBERIAN_NODES
            if abs(item.latitude - latitude) < 1e-6
            and abs(item.longitude - longitude) < 1e-6
        )
        assert request.url.params["timezone"] == "UTC"
        assert request.url.params["forecast_days"] == "3"
        seen.append(f"{node.node_id}:{request.url.path}")
        if request.url.path.endswith("/v1/forecast"):
            return httpx.Response(
                200,
                json={
                    "latitude": node.latitude,
                    "longitude": node.longitude,
                    "current": {
                        "time": "2026-12-19T10:00",
                        "temperature_2m": 18.4,
                        "wind_speed_10m": 17.6,
                        "wind_gusts_10m": 34.9,
                        "precipitation": 0.0,
                        "rain": 0.0,
                    },
                    "hourly": {
                        "time": ["2026-12-19T10:00"],
                        "wind_gusts_10m": [34.9],
                        "precipitation": [0.0],
                    },
                },
            )
        assert request.url.path.endswith("/v1/marine")
        return httpx.Response(
            200,
            json={
                "latitude": node.latitude,
                "longitude": node.longitude,
                "current": {
                    "time": "2026-12-19T10:00",
                    "wave_height": 1.5 if node.coastal else None,
                    "wind_wave_height": 0.6 if node.coastal else None,
                    "swell_wave_height": 1.1 if node.coastal else None,
                    "wave_period": 5.6 if node.coastal else None,
                },
                "hourly": {
                    "time": ["2026-12-19T10:00"],
                    "wave_height": [1.5 if node.coastal else None],
                },
            },
        )

    return handler


def _osrm_handler(seen_paths: list[str]) -> Any:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.startswith("/route/v1/driving/")
        assert request.url.params["overview"] == "simplified"
        assert request.url.params["geometries"] == "geojson"
        seen_paths.append(request.url.path)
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

    return handler


def test_committed_snapshots_verify_against_manifest() -> None:
    entries = verify_all_snapshots(SNAPSHOT_DIR)

    assert {entry.feed for entry in entries} == {
        "miteco_fuel_prices",
        "open_meteo_weather",
        "osrm_routes",
        "ree_redata_grid",
    }
    manifest = load_manifest(SNAPSHOT_DIR)
    assert set(manifest.snapshots) == {
        MITECO_SNAPSHOT,
        WEATHER_SNAPSHOT,
        OSRM_SNAPSHOT,
        "ree_redata_grid.json",
    }


def test_miteco_live_mode_aggregates_and_persists_snapshot(
    tmp_path: Path,
) -> None:
    transport = httpx.MockTransport(
        lambda _request: httpx.Response(200, json=_miteco_payload())
    )
    client = MitecoFuelClient(
        snapshot_dir=tmp_path,
        transport=transport,
        backoff_base_seconds=0.0,
    )

    snapshot = client.fetch("live")

    assert snapshot.mode == "live"
    assert snapshot.requested_mode == "live"
    assert snapshot.degraded is False
    assert snapshot.attempts == 1
    assert len(snapshot.records) == 8
    by_province = {record.province_id: record for record in snapshot.records}
    assert by_province["28"].station_count == 2
    assert by_province["28"].price_eur_per_l == pytest.approx(1.65)
    assert by_province["28"].province_name == "Madrid"
    assert by_province["30"].price_eur_per_l == pytest.approx(1.58)
    assert (tmp_path / MITECO_SNAPSHOT).exists()
    manifest = load_manifest(tmp_path)
    entry = manifest.snapshots[MITECO_SNAPSHOT]
    assert entry.sha256 == snapshot.snapshot_sha256
    assert entry.source_date == "2026-12-19"
    assert entry.source_url.endswith("/EstacionesTerrestres/")
    envelope, _loaded = load_snapshot(
        snapshot_dir=tmp_path, feed="miteco_fuel_prices", filename=MITECO_SNAPSHOT
    )
    assert set(envelope.payload["responses"]) == {
        "13",
        "21",
        "28",
        "30",
        "43",
        "46",
        "48",
        "50",
    }

    offline = MitecoFuelClient(
        snapshot_dir=tmp_path,
        transport=httpx.MockTransport(_unexpected_network),
    ).fetch("snapshot")
    assert offline.mode == "snapshot"
    assert offline.degraded is False
    assert offline.snapshot_sha256 == snapshot.snapshot_sha256
    assert offline.records == snapshot.records


def test_miteco_snapshot_mode_is_offline_and_uses_real_data() -> None:
    client = MitecoFuelClient(
        snapshot_dir=SNAPSHOT_DIR,
        transport=httpx.MockTransport(_unexpected_network),
    )

    snapshot = client.fetch("snapshot")

    assert snapshot.mode == "snapshot"
    assert snapshot.requested_mode == "snapshot"
    assert snapshot.degraded is False
    assert len(snapshot.records) == 8
    manifest = load_manifest(SNAPSHOT_DIR)
    assert snapshot.snapshot_sha256 == manifest.snapshots[MITECO_SNAPSHOT].sha256
    for record in snapshot.records:
        assert 1.0 < record.price_eur_per_l < 2.5
        assert record.station_count > 0
        assert record.min_price_eur_per_l <= record.price_eur_per_l
        assert record.price_eur_per_l <= record.max_price_eur_per_l


def test_miteco_live_failure_falls_back_to_snapshot() -> None:
    def failing(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"error": "unavailable"})

    client = MitecoFuelClient(
        snapshot_dir=SNAPSHOT_DIR,
        transport=httpx.MockTransport(failing),
        max_attempts=2,
        backoff_base_seconds=0.0,
    )

    snapshot = client.fetch("live")

    assert snapshot.requested_mode == "live"
    assert snapshot.mode == "snapshot"
    assert snapshot.degraded is True
    assert snapshot.attempts == 4
    assert snapshot.error is not None
    assert "failed" in snapshot.error
    assert len(snapshot.records) == 8


def test_miteco_incomplete_live_payload_falls_back_to_snapshot() -> None:
    incomplete = {
        "Fecha": "19/12/2026 11:04:25",
        "ListaEESSPrecio": [
            {
                "IDProvincia": "48",
                "Precio Gasoleo A": "1,640",
            }
        ],
        "ResultadoConsulta": "OK",
    }
    transport = httpx.MockTransport(
        lambda _request: httpx.Response(200, json=incomplete)
    )
    client = MitecoFuelClient(
        snapshot_dir=SNAPSHOT_DIR,
        transport=transport,
        backoff_base_seconds=0.0,
    )

    snapshot = client.fetch("live")

    assert snapshot.mode == "snapshot"
    assert snapshot.degraded is True
    assert snapshot.error is not None
    assert "no Gasoleo A prices for provinces" in snapshot.error


def test_open_meteo_live_mode_fetches_weather_and_marine_for_all_nodes(
    tmp_path: Path,
) -> None:
    seen: list[str] = []
    transport = httpx.MockTransport(_open_meteo_handler(seen))
    client = OpenMeteoClient(
        snapshot_dir=tmp_path,
        transport=transport,
        backoff_base_seconds=0.0,
    )

    snapshot = client.fetch("live")

    assert snapshot.mode == "live"
    assert snapshot.degraded is False
    assert snapshot.attempts == 16
    assert len(seen) == 16
    assert len(snapshot.records) == 8
    by_id = {record.node_id: record for record in snapshot.records}
    assert by_id["TERM-CAR"].wave_height_m == pytest.approx(1.5)
    assert by_id["TERM-CAR"].wind_gusts_kmh == pytest.approx(34.9)
    assert by_id["HUB-MAD"].wave_height_m is None
    assert by_id["HUB-MAD"].coastal is False
    assert '"hourly"' in by_id["TERM-CAR"].raw_weather_json
    assert (tmp_path / WEATHER_SNAPSHOT).exists()
    manifest = load_manifest(tmp_path)
    assert manifest.snapshots[WEATHER_SNAPSHOT].sha256 == snapshot.snapshot_sha256

    offline = OpenMeteoClient(
        snapshot_dir=tmp_path,
        transport=httpx.MockTransport(_unexpected_network),
    ).fetch("snapshot")
    assert offline.mode == "snapshot"
    assert offline.records == snapshot.records


def test_open_meteo_snapshot_mode_is_offline_and_uses_real_data() -> None:
    client = OpenMeteoClient(
        snapshot_dir=SNAPSHOT_DIR,
        transport=httpx.MockTransport(_unexpected_network),
    )

    snapshot = client.fetch("snapshot")

    assert snapshot.mode == "snapshot"
    assert snapshot.degraded is False
    assert len(snapshot.records) == 8
    by_id = {record.node_id: record for record in snapshot.records}
    assert by_id["TERM-CAR"].wave_height_m is not None
    assert by_id["TERM-BIL"].wave_height_m is not None
    assert by_id["HUB-MAD"].wave_height_m is None
    assert by_id["HUB-MAD"].coastal is False
    assert all(record.observed_at.tzinfo is not None for record in snapshot.records)
    manifest = load_manifest(SNAPSHOT_DIR)
    assert snapshot.snapshot_sha256 == manifest.snapshots[WEATHER_SNAPSHOT].sha256


def test_open_meteo_live_failure_falls_back_to_snapshot() -> None:
    def failing(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": "boom"})

    client = OpenMeteoClient(
        snapshot_dir=SNAPSHOT_DIR,
        transport=httpx.MockTransport(failing),
        max_attempts=1,
        backoff_base_seconds=0.0,
    )

    snapshot = client.fetch("live")

    assert snapshot.requested_mode == "live"
    assert snapshot.mode == "snapshot"
    assert snapshot.degraded is True
    assert snapshot.attempts == 1
    assert len(snapshot.records) == 8


def test_osrm_live_mode_fetches_routes_and_persists_snapshot(
    tmp_path: Path,
) -> None:
    seen_paths: list[str] = []
    transport = httpx.MockTransport(_osrm_handler(seen_paths))
    client = OsrmRouteClient(
        snapshot_dir=tmp_path,
        transport=transport,
        backoff_base_seconds=0.0,
    )

    snapshot = client.fetch("live")

    assert snapshot.mode == "live"
    assert snapshot.degraded is False
    assert snapshot.attempts == 17
    assert len(seen_paths) == 17
    assert len(snapshot.records) == 17
    first = snapshot.records[0]
    assert first.route_id == "ROUTE-CAR-VAL"
    assert first.distance_km == pytest.approx(300.0)
    assert first.duration_hours == pytest.approx(3.0)
    assert first.geometry.type == "LineString"
    assert len(first.geometry.coordinates) == 2
    assert any("37.605" in path and "39.654" in path for path in seen_paths)
    assert (tmp_path / OSRM_SNAPSHOT).exists()
    manifest = load_manifest(tmp_path)
    assert manifest.snapshots[OSRM_SNAPSHOT].sha256 == snapshot.snapshot_sha256

    offline = OsrmRouteClient(
        snapshot_dir=tmp_path,
        transport=httpx.MockTransport(_unexpected_network),
    ).fetch("snapshot")
    assert offline.mode == "snapshot"
    assert offline.records == snapshot.records


def test_osrm_snapshot_mode_is_offline_and_uses_real_highways() -> None:
    client = OsrmRouteClient(
        snapshot_dir=SNAPSHOT_DIR,
        transport=httpx.MockTransport(_unexpected_network),
    )

    snapshot = client.fetch("snapshot")

    assert snapshot.mode == "snapshot"
    assert snapshot.degraded is False
    assert len(snapshot.records) == 17
    corridors = " ".join(record.corridor for record in snapshot.records)
    for motorway in ("AP-7", "A-3", "A-4", "A-2", "AP-68"):
        assert motorway in corridors
    by_id = {record.route_id: record for record in snapshot.records}
    assert 400.0 < by_id["ROUTE-CAR-MAD"].distance_km < 500.0
    assert 300.0 < by_id["ROUTE-MAD-VAL"].distance_km < 450.0
    for record in snapshot.records:
        assert record.distance_km > 0.0
        assert record.duration_hours > 0.0
        assert record.geometry.type == "LineString"
        assert len(record.geometry.coordinates) >= 2
    manifest = load_manifest(SNAPSHOT_DIR)
    assert snapshot.snapshot_sha256 == manifest.snapshots[OSRM_SNAPSHOT].sha256


def test_osrm_live_failure_falls_back_to_snapshot() -> None:
    def failing(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"code": "Unavailable"})

    client = OsrmRouteClient(
        snapshot_dir=SNAPSHOT_DIR,
        transport=httpx.MockTransport(failing),
        max_attempts=1,
        backoff_base_seconds=0.0,
    )

    snapshot = client.fetch("live")

    assert snapshot.requested_mode == "live"
    assert snapshot.mode == "snapshot"
    assert snapshot.degraded is True
    assert snapshot.attempts == 1
    assert len(snapshot.records) == 17


def test_snapshot_tampering_and_missing_files_fail_closed(tmp_path: Path) -> None:
    entry = write_snapshot(
        snapshot_dir=tmp_path,
        feed="demo",
        filename="demo.json",
        payload={"value": 1},
        source_url="https://example.invalid/demo",
    )
    envelope, loaded_entry = load_snapshot(
        snapshot_dir=tmp_path, feed="demo", filename="demo.json"
    )
    assert envelope.payload == {"value": 1}
    assert loaded_entry.sha256 == entry.sha256

    snapshot_path = tmp_path / "demo.json"
    snapshot_path.write_text(
        snapshot_path.read_text(encoding="utf-8") + " ",
        encoding="utf-8",
    )
    with pytest.raises(SnapshotIntegrityError):
        load_snapshot(snapshot_dir=tmp_path, feed="demo", filename="demo.json")

    with pytest.raises(SnapshotNotFoundError):
        load_snapshot(snapshot_dir=tmp_path, feed="demo", filename="missing.json")


def test_corrupt_manifest_raises_declared_error_in_all_modes(
    tmp_path: Path,
) -> None:
    (tmp_path / "manifest.json").write_text("{not-json", encoding="utf-8")
    (tmp_path / MITECO_SNAPSHOT).write_text("placeholder", encoding="utf-8")

    with pytest.raises(SnapshotIntegrityError, match="manifest"):
        MitecoFuelClient(
            snapshot_dir=tmp_path,
            transport=httpx.MockTransport(_unexpected_network),
        ).fetch("snapshot")

    with pytest.raises(ExternalFeedError, match="manifest"):
        MitecoFuelClient(
            snapshot_dir=tmp_path,
            transport=httpx.MockTransport(
                lambda _request: httpx.Response(200, json=_miteco_payload())
            ),
            backoff_base_seconds=0.0,
        ).fetch("live")
    assert (tmp_path / MITECO_SNAPSHOT).read_text(encoding="utf-8") == "placeholder"

    with pytest.raises(ExternalFeedError, match="manifest"):
        MitecoFuelClient(
            snapshot_dir=tmp_path,
            transport=httpx.MockTransport(
                lambda _request: httpx.Response(503, json={"error": "down"})
            ),
            max_attempts=1,
            backoff_base_seconds=0.0,
        ).fetch("live")


def test_http_skips_retries_on_permanent_4xx_but_retries_429() -> None:
    calls_404: list[str] = []

    def not_found(request: httpx.Request) -> httpx.Response:
        calls_404.append(str(request.url))
        return httpx.Response(404, json={"error": "missing"})

    client_404 = MitecoFuelClient(
        snapshot_dir=SNAPSHOT_DIR,
        transport=httpx.MockTransport(not_found),
        max_attempts=3,
        backoff_base_seconds=0.0,
    )
    snapshot_404 = client_404.fetch("live")
    assert snapshot_404.mode == "snapshot"
    assert snapshot_404.degraded is True
    assert snapshot_404.attempts == 2
    assert len(calls_404) == 2

    calls_429: list[str] = []

    def rate_limited(request: httpx.Request) -> httpx.Response:
        calls_429.append(str(request.url))
        return httpx.Response(429, json={"error": "slow down"})

    client_429 = MitecoFuelClient(
        base_urls=(PRIMARY_BASE_URL,),
        snapshot_dir=SNAPSHOT_DIR,
        transport=httpx.MockTransport(rate_limited),
        max_attempts=3,
        backoff_base_seconds=0.0,
    )
    snapshot_429 = client_429.fetch("live")
    assert snapshot_429.mode == "snapshot"
    assert snapshot_429.degraded is True
    assert snapshot_429.attempts == 3
    assert len(calls_429) == 3


def test_refresh_miteco_historical_snapshot_is_reproducible(
    tmp_path: Path,
) -> None:
    historical = _miteco_payload()
    historical["Fecha"] = "15/12/2026 0:00:00"
    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        return httpx.Response(200, json=historical)

    fixed_time = datetime(2026, 12, 19, 10, 0, tzinfo=UTC)
    first = refresh_miteco_historical_snapshot(
        snapshot_dir=tmp_path,
        source_date="2026-12-15",
        transport=httpx.MockTransport(handler),
        backoff_base_seconds=0.0,
        fetched_at=fixed_time,
    )
    second = refresh_miteco_historical_snapshot(
        snapshot_dir=tmp_path,
        source_date="2026-12-15",
        transport=httpx.MockTransport(handler),
        backoff_base_seconds=0.0,
        fetched_at=fixed_time,
    )

    assert first.sha256 == second.sha256
    assert first.source_date == "2026-12-15"
    assert first.source_url == (
        f"{PRIMARY_BASE_URL}/EstacionesTerrestresHist/15-12-2026"
    )
    assert "{" not in first.source_url
    assert all("/EstacionesTerrestresHist/15-12-2026" in url for url in seen_urls)
    envelope, _entry = load_snapshot(
        snapshot_dir=tmp_path,
        feed="miteco_fuel_prices",
        filename=MITECO_SNAPSHOT,
    )
    assert len(envelope.payload["responses"]) == 8
    snapshot = MitecoFuelClient(
        snapshot_dir=tmp_path,
        transport=httpx.MockTransport(_unexpected_network),
    ).fetch("snapshot")
    assert len(snapshot.records) == 8
    assert snapshot.records[0].observed_at == datetime(2026, 12, 14, 23, 0, tzinfo=UTC)


def test_write_snapshot_serializes_concurrent_manifest_updates(
    tmp_path: Path,
) -> None:
    def write_one(index: int) -> str:
        entry = write_snapshot(
            snapshot_dir=tmp_path,
            feed=f"demo-{index}",
            filename=f"demo-{index}.json",
            payload={"index": index},
            source_url=f"https://example.invalid/demo/{index}",
        )
        return entry.filename

    with ThreadPoolExecutor(max_workers=4) as pool:
        filenames = list(pool.map(write_one, range(4)))

    manifest = load_manifest(tmp_path)
    assert set(manifest.snapshots) == set(filenames)
