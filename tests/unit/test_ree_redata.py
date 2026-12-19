"""Tests for the REData grid carbon intensity and spot price connector."""

from __future__ import annotations

import json
import shutil
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from control_tower.external.ree_redata import (
    SNAPSHOT_FILENAME,
    RedataSnapshotIntegrityError,
    RedataSnapshotNotFoundError,
    ReeRedataClient,
    ReeRedataValidationError,
    normalize_redata_payload,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
SNAPSHOT_DIR = REPO_ROOT / "data" / "external" / "snapshots"


def _unexpected_network(request: httpx.Request) -> httpx.Response:
    raise AssertionError(f"Snapshot mode must not perform HTTP: {request.url}")


def _carbon_payload(factor_tco2_per_mwh: float = 0.1745) -> dict[str, Any]:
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
                            "value": factor_tco2_per_mwh,
                            "percentage": 1,
                            "datetime": "2026-12-17T00:00:00.000+01:00",
                        }
                    ],
                },
            }
        ],
    }


def _price_payload(hours: int = 24) -> dict[str, Any]:
    start = datetime.fromisoformat("2026-12-17T00:00:00+01:00")
    values: list[dict[str, Any]] = []
    for hour in range(hours):
        for quarter in range(4):
            moment = start + timedelta(hours=hour, minutes=15 * quarter)
            values.append(
                {
                    "value": 100.0 + hour + quarter * 4.0,
                    "percentage": 0.5,
                    "datetime": moment.isoformat(timespec="milliseconds"),
                }
            )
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


def _live_transport(seen: list[str]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        if request.url.path.endswith("/generacion/no-renovables-detalle-emisiones-CO2"):
            return httpx.Response(200, json=_carbon_payload())
        if request.url.path.endswith("/mercados/precios-mercados-tiempo-real"):
            return httpx.Response(200, json=_price_payload())
        raise AssertionError(f"Unexpected REData path: {request.url}")

    return httpx.MockTransport(handler)


def test_normalize_redata_payload_averages_spot_prices_hourly() -> None:
    payload = {"carbon": _carbon_payload(), "price": _price_payload()}

    records = normalize_redata_payload(payload)

    assert len(records) == 24
    first = records[0]
    last = records[-1]
    assert first.timestamp_utc == datetime.fromisoformat("2026-12-16T23:00:00+00:00")
    assert first.carbon_date == date(2026, 12, 17)
    assert first.carbon_intensity_gco2_kwh == pytest.approx(174.5)
    assert first.electricity_price_eur_mwh == pytest.approx(106.0)
    assert first.price_interval_minutes == 15
    assert first.carbon_resolution_hours == 24
    assert last.timestamp_utc == datetime.fromisoformat("2026-12-17T22:00:00+00:00")
    assert last.electricity_price_eur_mwh == pytest.approx(129.0)


def test_normalize_rejects_missing_series_and_implausible_values() -> None:
    with pytest.raises(ReeRedataValidationError, match="included"):
        normalize_redata_payload({"carbon": {}, "price": _price_payload()})

    with pytest.raises(ReeRedataValidationError, match="plausible range"):
        normalize_redata_payload(
            {
                "carbon": _carbon_payload(factor_tco2_per_mwh=5.0),
                "price": _price_payload(),
            }
        )

    negative_extreme = _price_payload()
    negative_extreme["included"][0]["attributes"]["values"][0]["value"] = -5_000.0
    with pytest.raises(ReeRedataValidationError, match="plausible range"):
        normalize_redata_payload(
            {"carbon": _carbon_payload(), "price": negative_extreme}
        )


def test_live_mode_fetches_both_endpoints_and_persists_snapshot(
    tmp_path: Path,
) -> None:
    seen: list[str] = []
    client = ReeRedataClient(
        snapshot_dir=tmp_path,
        transport=_live_transport(seen),
        backoff_base_seconds=0.0,
    )

    snapshot = client.fetch("live", end_date=date(2026, 12, 17), lookback_days=1)

    assert snapshot.mode == "live"
    assert snapshot.requested_mode == "live"
    assert snapshot.degraded is False
    assert snapshot.attempts == 2
    assert len(snapshot.records) == 24
    assert seen == [
        "/es/datos/generacion/no-renovables-detalle-emisiones-CO2",
        "/es/datos/mercados/precios-mercados-tiempo-real",
    ]
    assert (tmp_path / SNAPSHOT_FILENAME).exists()
    manifest = json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8"))
    entry = manifest["snapshots"][SNAPSHOT_FILENAME]
    assert entry["sha256"] == snapshot.snapshot_sha256
    assert entry["source_date"] == "2026-12-17"

    offline = ReeRedataClient(
        snapshot_dir=tmp_path,
        transport=httpx.MockTransport(_unexpected_network),
    ).fetch("snapshot")
    assert offline.mode == "snapshot"
    assert offline.requested_mode == "snapshot"
    assert offline.degraded is False
    assert offline.attempts == 0
    assert offline.records == snapshot.records
    assert offline.snapshot_sha256 == snapshot.snapshot_sha256


def test_snapshot_mode_is_offline_and_uses_real_redata_snapshot() -> None:
    client = ReeRedataClient(
        snapshot_dir=SNAPSHOT_DIR,
        transport=httpx.MockTransport(_unexpected_network),
    )

    snapshot = client.fetch("snapshot")

    assert snapshot.feed == "ree_redata_grid"
    assert snapshot.mode == "snapshot"
    assert snapshot.degraded is False
    assert len(snapshot.records) == 72
    assert {record.carbon_date for record in snapshot.records} == {
        date(2026, 12, 15),
        date(2026, 12, 16),
        date(2026, 12, 17),
    }
    assert {record.carbon_intensity_gco2_kwh for record in snapshot.records} == {
        190.678,
        182.711,
        174.494,
    }
    assert all(
        100.0 < record.electricity_price_eur_mwh < 400.0 for record in snapshot.records
    )
    assert all(record.price_interval_minutes == 15 for record in snapshot.records)
    assert snapshot.records[0].timestamp_utc < snapshot.records[-1].timestamp_utc
    manifest = json.loads((SNAPSHOT_DIR / "manifest.json").read_text(encoding="utf-8"))
    assert (
        snapshot.snapshot_sha256 == manifest["snapshots"][SNAPSHOT_FILENAME]["sha256"]
    )


def test_live_failure_retries_then_falls_back_to_snapshot_degraded() -> None:
    sleeps: list[float] = []

    def failing(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"error": "unavailable"})

    client = ReeRedataClient(
        snapshot_dir=SNAPSHOT_DIR,
        transport=httpx.MockTransport(failing),
        max_attempts=3,
        backoff_base_seconds=0.5,
        sleep=sleeps.append,
    )

    snapshot = client.fetch("live")

    assert snapshot.requested_mode == "live"
    assert snapshot.mode == "snapshot"
    assert snapshot.degraded is True
    assert snapshot.attempts == 3
    assert snapshot.error is not None
    assert len(snapshot.records) == 72
    assert sleeps == [0.5, 1.0]


def test_invalid_live_payload_falls_back_to_snapshot_degraded() -> None:
    def invalid(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"included": []})

    client = ReeRedataClient(
        snapshot_dir=SNAPSHOT_DIR,
        transport=httpx.MockTransport(invalid),
        max_attempts=1,
        backoff_base_seconds=0.0,
    )

    snapshot = client.fetch("live")

    assert snapshot.requested_mode == "live"
    assert snapshot.mode == "snapshot"
    assert snapshot.degraded is True
    assert snapshot.error is not None
    assert len(snapshot.records) == 72


def test_snapshot_tampering_and_missing_file_fail_closed(tmp_path: Path) -> None:
    shutil.copy(SNAPSHOT_DIR / SNAPSHOT_FILENAME, tmp_path / SNAPSHOT_FILENAME)
    shutil.copy(SNAPSHOT_DIR / "manifest.json", tmp_path / "manifest.json")
    snapshot_path = tmp_path / SNAPSHOT_FILENAME
    snapshot_path.write_text(
        snapshot_path.read_text(encoding="utf-8") + " ",
        encoding="utf-8",
    )

    tampered = ReeRedataClient(snapshot_dir=tmp_path)
    with pytest.raises(RedataSnapshotIntegrityError, match="SHA-256 mismatch"):
        tampered.fetch("snapshot")

    empty_dir = tmp_path / "missing"
    empty_dir.mkdir()
    missing = ReeRedataClient(snapshot_dir=empty_dir)
    with pytest.raises(RedataSnapshotNotFoundError, match="does not exist"):
        missing.fetch("snapshot")
