"""Typed normalized records produced by the external Iberian feeds (D14)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

ExternalFeedsMode = Literal["live", "snapshot"]


class ProvinceFuelPrice(BaseModel):
    """Provincial Gasoleo A retail price aggregated from MITECO stations."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    province_id: str = Field(min_length=2, max_length=2)
    province_name: str
    product_id: str = "4"
    product_name: str = "Gasóleo A"
    price_eur_per_l: float = Field(gt=0.0, lt=10.0)
    min_price_eur_per_l: float = Field(gt=0.0, lt=10.0)
    max_price_eur_per_l: float = Field(gt=0.0, lt=10.0)
    station_count: int = Field(gt=0)
    observed_at: datetime


class WeatherObservation(BaseModel):
    """Current weather and marine conditions at one Iberian network node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    node_id: str
    node_name: str
    province: str
    latitude: float
    longitude: float
    coastal: bool
    observed_at: datetime
    temperature_c: float | None = None
    wind_speed_kmh: float | None = None
    wind_gusts_kmh: float | None = None
    precipitation_mm: float | None = None
    rain_mm: float | None = None
    wave_height_m: float | None = None
    wind_wave_height_m: float | None = None
    swell_wave_height_m: float | None = None
    wave_period_s: float | None = None
    raw_weather_json: str
    raw_marine_json: str


class LineStringGeometry(BaseModel):
    """GeoJSON LineString polyline returned by OSRM."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    type: Literal["LineString"]
    coordinates: tuple[tuple[float, float], ...] = Field(min_length=2)


class OsrmRoute(BaseModel):
    """Real road distance, driving duration and GeoJSON polyline for a lane."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    route_id: str
    source_node_id: str
    target_node_id: str
    corridor: str
    distance_km: float = Field(gt=0.0)
    duration_hours: float = Field(gt=0.0)
    geometry: LineStringGeometry


class FeedSnapshot[FeedT](BaseModel):
    """Feed records bundled with live/snapshot provenance and SHA-256 proof."""

    model_config = ConfigDict(frozen=True)

    feed: str
    requested_mode: ExternalFeedsMode
    mode: ExternalFeedsMode
    degraded: bool = False
    attempts: int = Field(default=0, ge=0)
    error: str | None = None
    source_url: str
    fetched_at: datetime
    snapshot_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    records: tuple[FeedT, ...]
