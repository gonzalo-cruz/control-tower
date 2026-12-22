"""Versioned cached SEA-lane GeoJSON loader (D22, v2.1 digital twin).

Maritime cabotage corridors are stored as a SHA-256-verified GeoJSON
``FeatureCollection`` under ``data/external/snapshots`` so Replay, CI and
offline deployments never depend on live routing services. Each feature is
keyed by its ``EDGE-...-SEA`` identifier and carries an offshore waypoint
polyline (never a straight-line chord) plus the Open-Meteo marine basin.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .errors import FeedValidationError, SnapshotIntegrityError, SnapshotNotFoundError
from .snapshots import DEFAULT_SNAPSHOT_DIR, load_manifest, sha256_file

SEA_LANES_FEED = "sea_lanes"
SEA_LANES_FILENAME = "sea_lanes.geojson"
SEA_LANES_VERSION = "2026.1"


class SeaLaneGeometry(BaseModel):
    """GeoJSON LineString geometry for one maritime corridor."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    type: str = "LineString"
    coordinates: tuple[tuple[float, float], ...] = Field(min_length=2)

    @model_validator(mode="after")
    def _validate_line(self) -> SeaLaneGeometry:
        if self.type != "LineString":
            raise ValueError("Sea-lane geometry must be a LineString")
        for lon, lat in self.coordinates:
            if not -180.0 <= lon <= 180.0 or not -90.0 <= lat <= 90.0:
                raise ValueError(f"Out-of-range sea-lane coordinate ({lon}, {lat})")
        if len(set(self.coordinates)) < 2:
            raise ValueError("Sea-lane geometry must have two distinct points")
        return self


class SeaLaneProperties(BaseModel):
    """Typed metadata attached to one cached maritime corridor feature."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    edge_id: str = Field(pattern=r"^EDGE-.*-SEA$")
    source_node_id: str
    target_node_id: str
    corridor: str
    basin: str = "ATLANTIC"
    version: str = SEA_LANES_VERSION


class SeaLaneFeature(BaseModel):
    """One GeoJSON Feature describing a SEA network edge."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    type: str = "Feature"
    id: str
    properties: SeaLaneProperties
    geometry: SeaLaneGeometry

    @model_validator(mode="after")
    def _validate_feature(self) -> SeaLaneFeature:
        if self.type != "Feature":
            raise ValueError("Sea-lane entry must be a GeoJSON Feature")
        if self.id != self.properties.edge_id:
            raise ValueError(
                f"Sea-lane feature id {self.id!r} must match properties.edge_id"
            )
        return self


class SeaLaneCollection(BaseModel):
    """Validated versioned Sea-Lane ``FeatureCollection``."""

    model_config = ConfigDict(frozen=True, extra="allow")

    type: str = "FeatureCollection"
    name: str = "iberia-sea-lanes"
    version: str = SEA_LANES_VERSION
    schema_version: str = "1.0.0"
    source: str = "open_meteo_marine + offline offshore waypoints"
    features: tuple[SeaLaneFeature, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_collection(self) -> SeaLaneCollection:
        if self.type != "FeatureCollection":
            raise ValueError("Sea-lanes payload must be a FeatureCollection")
        ids = [feature.id for feature in self.features]
        if len(set(ids)) != len(ids):
            raise ValueError("Duplicate sea-lane edge_id features")
        return self

    @property
    def by_edge_id(self) -> dict[str, SeaLaneFeature]:
        """Return a lookup map keyed by network edge id."""
        return {feature.id: feature for feature in self.features}

    def coordinates_for(self, edge_id: str) -> tuple[tuple[float, float], ...]:
        """Return the cached offshore polyline for ``edge_id`` or raise."""
        feature = self.by_edge_id.get(edge_id)
        if feature is None:
            raise KeyError(f"No cached sea lane for edge {edge_id!r}")
        return feature.geometry.coordinates


def load_sea_lanes(*, snapshot_dir: Path = DEFAULT_SNAPSHOT_DIR) -> SeaLaneCollection:
    """Load and SHA-256 verify the cached Sea-Lanes GeoJSON snapshot."""
    path = snapshot_dir / SEA_LANES_FILENAME
    if not path.exists():
        raise SnapshotNotFoundError(f"Missing cached sea-lanes file: {path}")
    manifest = load_manifest(snapshot_dir)
    entry = manifest.snapshots.get(SEA_LANES_FILENAME)
    if entry is None:
        raise SnapshotIntegrityError(
            f"{SEA_LANES_FILENAME!r} is not registered in snapshot manifest"
        )
    actual = sha256_file(path)
    if actual != entry.sha256:
        raise SnapshotIntegrityError(
            f"Sea-lanes SHA-256 mismatch: expected {entry.sha256}, got {actual}"
        )
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        collection = SeaLaneCollection.model_validate(raw)
    except (OSError, json.JSONDecodeError, ValueError, TypeError) as exc:
        raise FeedValidationError(f"Invalid sea-lanes GeoJSON {path}: {exc}") from exc
    if collection.version != SEA_LANES_VERSION:
        raise FeedValidationError(
            f"Sea-lanes version {collection.version!r} != {SEA_LANES_VERSION!r}"
        )
    return collection


def sea_lane_status_by_node_weather(
    collection: SeaLaneCollection,
    weather_by_node: Mapping[str, Mapping[str, float | None]],
    *,
    wave_threshold_m: float = 3.5,
    wind_gust_threshold_kmh: float = 90.0,
) -> dict[str, bool]:
    """Return ``edge_id -> closed`` from Open-Meteo marine weather per node."""
    closed: dict[str, bool] = {}
    for feature in collection.features:
        endpoints = (
            feature.properties.source_node_id,
            feature.properties.target_node_id,
        )
        stormy = False
        for node_id in endpoints:
            obs = weather_by_node.get(node_id) or {}
            wave = obs.get("wave_height_m")
            gust = obs.get("wind_gusts_kmh")
            if (wave is not None and wave >= wave_threshold_m) or (
                gust is not None and gust >= wind_gust_threshold_kmh
            ):
                stormy = True
                break
        closed[feature.id] = stormy
    return closed


__all__ = [
    "SEA_LANES_FEED",
    "SEA_LANES_FILENAME",
    "SEA_LANES_VERSION",
    "SeaLaneCollection",
    "SeaLaneFeature",
    "SeaLaneGeometry",
    "SeaLaneProperties",
    "load_sea_lanes",
    "sea_lane_status_by_node_weather",
]
