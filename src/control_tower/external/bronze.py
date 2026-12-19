"""Bronze Delta ingestion for the three zero-key Iberian external feeds (D14)."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pyarrow as pa
from deltalake import write_deltalake
from pydantic import BaseModel, ConfigDict

from control_tower.config import Settings

from .errors import ExternalFeedError
from .miteco import MitecoFuelClient
from .models import (
    ExternalFeedsMode,
    FeedSnapshot,
    OsrmRoute,
    ProvinceFuelPrice,
    WeatherObservation,
)
from .open_meteo import OpenMeteoClient
from .osrm import OsrmRouteClient
from .snapshots import DEFAULT_SNAPSHOT_DIR

FUEL_TABLE = "external_fuel_prices_raw"
WEATHER_TABLE = "external_weather_raw"
OSRM_TABLE = "external_osrm_routes_raw"

FUEL_SCHEMA = pa.schema(
    [
        pa.field("province_id", pa.string()),
        pa.field("province_name", pa.string()),
        pa.field("product_id", pa.string()),
        pa.field("product_name", pa.string()),
        pa.field("price_eur_per_l", pa.float64()),
        pa.field("min_price_eur_per_l", pa.float64()),
        pa.field("max_price_eur_per_l", pa.float64()),
        pa.field("station_count", pa.int64()),
        pa.field("observed_at", pa.timestamp("us", tz="UTC")),
        pa.field("source", pa.string()),
        pa.field("source_url", pa.string()),
        pa.field("requested_mode", pa.string()),
        pa.field("fetch_mode", pa.string()),
        pa.field("degraded", pa.bool_()),
        pa.field("snapshot_sha256", pa.string()),
        pa.field("fetched_at", pa.timestamp("us", tz="UTC")),
        pa.field("ingested_at", pa.timestamp("us", tz="UTC")),
    ]
)

WEATHER_SCHEMA = pa.schema(
    [
        pa.field("node_id", pa.string()),
        pa.field("node_name", pa.string()),
        pa.field("province", pa.string()),
        pa.field("latitude", pa.float64()),
        pa.field("longitude", pa.float64()),
        pa.field("coastal", pa.bool_()),
        pa.field("observed_at", pa.timestamp("us", tz="UTC")),
        pa.field("temperature_c", pa.float64()),
        pa.field("wind_speed_kmh", pa.float64()),
        pa.field("wind_gusts_kmh", pa.float64()),
        pa.field("precipitation_mm", pa.float64()),
        pa.field("rain_mm", pa.float64()),
        pa.field("wave_height_m", pa.float64()),
        pa.field("wind_wave_height_m", pa.float64()),
        pa.field("swell_wave_height_m", pa.float64()),
        pa.field("wave_period_s", pa.float64()),
        pa.field("raw_weather_json", pa.string()),
        pa.field("raw_marine_json", pa.string()),
        pa.field("source", pa.string()),
        pa.field("source_url", pa.string()),
        pa.field("requested_mode", pa.string()),
        pa.field("fetch_mode", pa.string()),
        pa.field("degraded", pa.bool_()),
        pa.field("snapshot_sha256", pa.string()),
        pa.field("fetched_at", pa.timestamp("us", tz="UTC")),
        pa.field("ingested_at", pa.timestamp("us", tz="UTC")),
    ]
)

OSRM_SCHEMA = pa.schema(
    [
        pa.field("route_id", pa.string()),
        pa.field("source_node_id", pa.string()),
        pa.field("target_node_id", pa.string()),
        pa.field("corridor", pa.string()),
        pa.field("distance_km", pa.float64()),
        pa.field("duration_hours", pa.float64()),
        pa.field("geometry_geojson", pa.string()),
        pa.field("source", pa.string()),
        pa.field("source_url", pa.string()),
        pa.field("requested_mode", pa.string()),
        pa.field("fetch_mode", pa.string()),
        pa.field("degraded", pa.bool_()),
        pa.field("snapshot_sha256", pa.string()),
        pa.field("fetched_at", pa.timestamp("us", tz="UTC")),
        pa.field("ingested_at", pa.timestamp("us", tz="UTC")),
    ]
)


class FeedBronzeStatus(BaseModel):
    """Delta Bronze write summary for one external feed."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    feed: str
    table: str
    table_path: str
    ok: bool = True
    row_count: int = 0
    requested_mode: ExternalFeedsMode
    mode: ExternalFeedsMode | None = None
    degraded: bool = False
    snapshot_sha256: str | None = None
    source_url: str | None = None
    fetched_at: datetime | None = None
    error: str | None = None


class BronzeIngestReport(BaseModel):
    """Summary of one Bronze Delta ingestion across all three feeds."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ingested_at: datetime
    bronze_dir: str
    feeds: dict[str, FeedBronzeStatus]


def _common_provenance(
    snapshot: FeedSnapshot[Any],
    *,
    source: str,
    ingested_at: datetime,
) -> dict[str, object]:
    return {
        "source": source,
        "source_url": snapshot.source_url,
        "requested_mode": snapshot.requested_mode,
        "fetch_mode": snapshot.mode,
        "degraded": snapshot.degraded,
        "snapshot_sha256": snapshot.snapshot_sha256,
        "fetched_at": snapshot.fetched_at,
        "ingested_at": ingested_at,
    }


def build_fuel_price_rows(
    snapshot: FeedSnapshot[ProvinceFuelPrice], *, ingested_at: datetime
) -> list[dict[str, object]]:
    """Build Bronze row dicts for provincial MITECO fuel prices."""
    provenance = _common_provenance(snapshot, source="MITECO", ingested_at=ingested_at)
    rows: list[dict[str, object]] = []
    for record in snapshot.records:
        rows.append(
            {
                "province_id": record.province_id,
                "province_name": record.province_name,
                "product_id": record.product_id,
                "product_name": record.product_name,
                "price_eur_per_l": record.price_eur_per_l,
                "min_price_eur_per_l": record.min_price_eur_per_l,
                "max_price_eur_per_l": record.max_price_eur_per_l,
                "station_count": record.station_count,
                "observed_at": record.observed_at,
                **provenance,
            }
        )
    return rows


def build_weather_rows(
    snapshot: FeedSnapshot[WeatherObservation], *, ingested_at: datetime
) -> list[dict[str, object]]:
    """Build Bronze row dicts for Open-Meteo weather and marine observations."""
    provenance = _common_provenance(
        snapshot, source="Open-Meteo", ingested_at=ingested_at
    )
    rows: list[dict[str, object]] = []
    for record in snapshot.records:
        rows.append(
            {
                "node_id": record.node_id,
                "node_name": record.node_name,
                "province": record.province,
                "latitude": record.latitude,
                "longitude": record.longitude,
                "coastal": record.coastal,
                "observed_at": record.observed_at,
                "temperature_c": record.temperature_c,
                "wind_speed_kmh": record.wind_speed_kmh,
                "wind_gusts_kmh": record.wind_gusts_kmh,
                "precipitation_mm": record.precipitation_mm,
                "rain_mm": record.rain_mm,
                "wave_height_m": record.wave_height_m,
                "wind_wave_height_m": record.wind_wave_height_m,
                "swell_wave_height_m": record.swell_wave_height_m,
                "wave_period_s": record.wave_period_s,
                "raw_weather_json": record.raw_weather_json,
                "raw_marine_json": record.raw_marine_json,
                **provenance,
            }
        )
    return rows


def build_osrm_rows(
    snapshot: FeedSnapshot[OsrmRoute], *, ingested_at: datetime
) -> list[dict[str, object]]:
    """Build Bronze row dicts for OSRM route distances and GeoJSON geometry."""
    provenance = _common_provenance(snapshot, source="OSRM", ingested_at=ingested_at)
    rows: list[dict[str, object]] = []
    for route in snapshot.records:
        geometry_json = json.dumps(
            route.geometry.model_dump(mode="json"),
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        )
        rows.append(
            {
                "route_id": route.route_id,
                "source_node_id": route.source_node_id,
                "target_node_id": route.target_node_id,
                "corridor": route.corridor,
                "distance_km": route.distance_km,
                "duration_hours": route.duration_hours,
                "geometry_geojson": geometry_json,
                **provenance,
            }
        )
    return rows


def _write_table(
    path: Path,
    rows: list[dict[str, object]],
    schema: pa.Schema,
) -> None:
    table = pa.Table.from_pylist(rows, schema=schema)
    write_deltalake(
        str(path),
        table,
        mode="overwrite",
        schema_mode="overwrite",
    )


def _status(
    *,
    feed: str,
    table: str,
    path: Path,
    snapshot: FeedSnapshot[Any],
    row_count: int,
) -> FeedBronzeStatus:
    return FeedBronzeStatus(
        feed=feed,
        table=table,
        table_path=str(path),
        ok=True,
        row_count=row_count,
        requested_mode=snapshot.requested_mode,
        mode=snapshot.mode,
        degraded=snapshot.degraded,
        snapshot_sha256=snapshot.snapshot_sha256,
        source_url=snapshot.source_url,
        fetched_at=snapshot.fetched_at,
        error=snapshot.error,
    )


def _error_status(
    *,
    feed: str,
    table: str,
    path: Path,
    requested_mode: ExternalFeedsMode,
    error: str,
) -> FeedBronzeStatus:
    return FeedBronzeStatus(
        feed=feed,
        table=table,
        table_path=str(path),
        ok=False,
        requested_mode=requested_mode,
        error=error,
    )


def ingest_external_feeds(
    settings: Settings,
    *,
    mode: ExternalFeedsMode | None = None,
    snapshot_dir: Path = DEFAULT_SNAPSHOT_DIR,
    transport: httpx.BaseTransport | None = None,
    timeout_seconds: float = 60.0,
    max_attempts: int = 3,
    backoff_base_seconds: float = 0.25,
    sleep: Callable[[float], None] = time.sleep,
) -> BronzeIngestReport:
    """Fetch MITECO/Open-Meteo/OSRM feeds and write Bronze Delta tables.

    Each feed is isolated: a failure in one feed is reported with ``ok=False``
    while the remaining feeds are still ingested into Delta Bronze.
    """
    requested_mode: ExternalFeedsMode = mode or settings.external_feeds_mode
    ingested_at = datetime.now(tz=UTC)
    bronze_dir = settings.delta_bronze_dir
    bronze_dir.mkdir(parents=True, exist_ok=True)
    client_kwargs: dict[str, Any] = {
        "snapshot_dir": snapshot_dir,
        "transport": transport,
        "timeout_seconds": timeout_seconds,
        "max_attempts": max_attempts,
        "backoff_base_seconds": backoff_base_seconds,
        "sleep": sleep,
    }

    fuel_client = MitecoFuelClient(**client_kwargs)
    weather_client = OpenMeteoClient(**client_kwargs)
    osrm_client = OsrmRouteClient(**client_kwargs)

    fuel_path = bronze_dir / FUEL_TABLE
    weather_path = bronze_dir / WEATHER_TABLE
    osrm_path = bronze_dir / OSRM_TABLE
    feeds: dict[str, FeedBronzeStatus] = {}

    try:
        fuel_snapshot = fuel_client.fetch(requested_mode)
        fuel_rows = build_fuel_price_rows(fuel_snapshot, ingested_at=ingested_at)
        _write_table(fuel_path, fuel_rows, FUEL_SCHEMA)
        feeds["miteco_fuel_prices"] = _status(
            feed="miteco_fuel_prices",
            table=FUEL_TABLE,
            path=fuel_path,
            snapshot=fuel_snapshot,
            row_count=len(fuel_rows),
        )
    except ExternalFeedError as exc:
        feeds["miteco_fuel_prices"] = _error_status(
            feed="miteco_fuel_prices",
            table=FUEL_TABLE,
            path=fuel_path,
            requested_mode=requested_mode,
            error=str(exc),
        )

    try:
        weather_snapshot = weather_client.fetch(requested_mode)
        weather_rows = build_weather_rows(weather_snapshot, ingested_at=ingested_at)
        _write_table(weather_path, weather_rows, WEATHER_SCHEMA)
        feeds["open_meteo_weather"] = _status(
            feed="open_meteo_weather",
            table=WEATHER_TABLE,
            path=weather_path,
            snapshot=weather_snapshot,
            row_count=len(weather_rows),
        )
    except ExternalFeedError as exc:
        feeds["open_meteo_weather"] = _error_status(
            feed="open_meteo_weather",
            table=WEATHER_TABLE,
            path=weather_path,
            requested_mode=requested_mode,
            error=str(exc),
        )

    try:
        osrm_snapshot = osrm_client.fetch(requested_mode)
        osrm_rows = build_osrm_rows(osrm_snapshot, ingested_at=ingested_at)
        _write_table(osrm_path, osrm_rows, OSRM_SCHEMA)
        feeds["osrm_routes"] = _status(
            feed="osrm_routes",
            table=OSRM_TABLE,
            path=osrm_path,
            snapshot=osrm_snapshot,
            row_count=len(osrm_rows),
        )
    except ExternalFeedError as exc:
        feeds["osrm_routes"] = _error_status(
            feed="osrm_routes",
            table=OSRM_TABLE,
            path=osrm_path,
            requested_mode=requested_mode,
            error=str(exc),
        )

    return BronzeIngestReport(
        ingested_at=ingested_at,
        bronze_dir=str(bronze_dir),
        feeds=feeds,
    )
