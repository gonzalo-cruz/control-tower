"""DGT DATEX II XML connector with Force Majeure signals and quarantine (D14).

The Spanish Directorate-General for Traffic (DGT) publishes active highway
incidents on the National Access Point (``nap.dgt.es``) as a DATEX II v3.7
XML ``SituationPublication``. This module:

* fetches the official XML feed in ``live`` mode with bounded retries and
  falls back to a SHA-256 verified raw XML snapshot in
  ``data/external/snapshots/`` when HTTP fails (Chaos ``CH-01``);
* parses active ``situationRecord`` entries, extracts severity, cause and
  road-management data, and maps each record's coordinates to the nearest
  Iberian network corridor by geographic proximity;
* classifies full/partial closures and flags only ``NEGRO`` (highest severity
  or full closure) and ``ROJO`` (high severity) closures as Force Majeure
  eligible signals for the legal dispatch packet;
* isolates malformed XML documents and records without valid coordinates or
  without a nearby network corridor into ``silver.quarantine_records``-shaped
  records instead of dropping or silently accepting them.

The raw XML SHA-256 is embedded in every incident and returned by the feed
snapshot so Force Majeure notices can cite verifiable telemetry provenance.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import logging
import math
import os
import time
import uuid
import xml.etree.ElementTree as ET
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

from control_tower.config import ExternalFeedsMode

logger = logging.getLogger(__name__)

FEED_NAME = "dgt_datex2"
DEFAULT_FEED_URL = (
    "https://nap.dgt.es/datex2/v3/dgt/SituationPublication/datex2_v37.xml"
)
DEFAULT_SNAPSHOT_DIR = Path("data/external/snapshots")
SNAPSHOT_FILENAME = "dgt_datex2.xml"
MANIFEST_FILENAME = "dgt_datex2.manifest.json"
SOURCE_TABLE = "external_dgt_incidents_raw"
DEFAULT_CORRIDOR_PROXIMITY_KM = 40.0

_XSI_TYPE = "{http://www.w3.org/2001/XMLSchema-instance}type"
_USER_AGENT = "control-tower/0.1 (+zero-key-public-telemetry)"
_EARTH_RADIUS_KM = 6371.0088
_FROZEN = ConfigDict(frozen=True, extra="forbid")

AlertLevel = Literal["NEGRO", "ROJO", "NARANJA", "AMARILLO", "BLANCO"]

_CLOSURE_MANAGEMENT_TYPES = frozenset(
    {
        "roadClosed",
        "carriagewayClosures",
        "laneClosures",
        "intermittentShortTermClosures",
    }
)
_FULL_CLOSURE_MANAGEMENT_TYPES = frozenset(
    {
        "roadClosed",
        "carriagewayClosures",
    }
)
_FORCE_MAJEURE_LEVELS = frozenset({"NEGRO", "ROJO"})


class DgtFeedError(RuntimeError):
    """Base error raised by the DGT DATEX II connector."""


class DgtFeedFetchError(DgtFeedError):
    """Live DGT XML retrieval failed after exhausting retry attempts."""

    def __init__(self, message: str, *, attempts: int) -> None:
        """Store the upstream error message and consumed attempt count."""
        super().__init__(message)
        self.attempts = attempts


class DgtSnapshotNotFoundError(DgtFeedError):
    """The fallback DGT XML snapshot is missing from the snapshot directory."""


class DgtSnapshotIntegrityError(DgtFeedError):
    """The DGT snapshot does not match its recorded SHA-256 digest."""


class DgtCorridor(BaseModel):
    """Iberian road corridor approximated by geographically ordered waypoints."""

    model_config = _FROZEN

    corridor_id: str
    name: str
    road_aliases: tuple[str, ...]
    waypoints: tuple[tuple[float, float], ...] = Field(min_length=2)


class DgtIncident(BaseModel):
    """One active DGT incident mapped to an Iberian network corridor."""

    model_config = _FROZEN

    incident_id: str
    situation_id: str | None
    record_type: str
    road_name: str
    corridor_id: str
    distance_to_corridor_km: float = Field(ge=0.0)
    latitude: float
    longitude: float
    province: str | None = None
    municipality: str | None = None
    kilometer_point: float | None = None
    cause_type: str | None = None
    detailed_cause_type: str | None = None
    management_type: str | None = None
    lane_usage: str | None = None
    severity: str | None = None
    alert_level: AlertLevel
    is_closure: bool
    is_full_closure: bool
    force_majeure_eligible: bool
    validity_status: str
    started_at: datetime | None = None
    ends_at: datetime | None = None
    updated_at: datetime | None = None
    telemetry_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class QuarantineRecord(BaseModel):
    """Row shape matching ``silver.quarantine_records`` for rejected XML data."""

    model_config = _FROZEN

    quarantine_id: str
    source_table: str
    record_pk: str
    rejection_rule: str
    raw_payload_json: str
    detected_at: datetime


class DgtParseResult(BaseModel):
    """Parsed active incidents plus quarantined rows and raw XML digest."""

    model_config = _FROZEN

    telemetry_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    publication_time: datetime | None = None
    incidents: tuple[DgtIncident, ...]
    quarantine_records: tuple[QuarantineRecord, ...]

    @property
    def force_majeure_incidents(self) -> tuple[DgtIncident, ...]:
        """Return active NEGRO/ROJO closures eligible for Force Majeure."""
        return tuple(
            incident for incident in self.incidents if incident.force_majeure_eligible
        )


class DgtFeedSnapshot(BaseModel):
    """DGT incidents bundled with live/snapshot provenance and SHA-256 proof."""

    model_config = _FROZEN

    feed: str
    requested_mode: ExternalFeedsMode
    mode: ExternalFeedsMode
    degraded: bool = False
    attempts: int = Field(default=0, ge=0)
    error: str | None = None
    source_url: str
    fetched_at: datetime
    snapshot_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    publication_time: datetime | None = None
    incidents: tuple[DgtIncident, ...]
    quarantine_records: tuple[QuarantineRecord, ...]

    @property
    def force_majeure_incidents(self) -> tuple[DgtIncident, ...]:
        """Return active NEGRO/ROJO closures eligible for Force Majeure."""
        return tuple(
            incident for incident in self.incidents if incident.force_majeure_eligible
        )


class DgtSnapshotManifest(BaseModel):
    """Sidecar manifest recording the exact bytes hash of the DGT snapshot."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    version: int = 1
    feed: str = FEED_NAME
    filename: str = SNAPSHOT_FILENAME
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    bytes: int = Field(ge=0)
    source_url: str
    fetched_at: datetime
    publication_time: datetime | None = None


# Corridors mirror the truck lanes of the synthetic two-echelon Iberian network
# (docs/01-project-spec.md). Waypoints follow the real motorway alignments so
# DGT coordinates can be assigned by point-to-polyline proximity rather than
# brittle road-name string matching.
NETWORK_CORRIDORS: tuple[DgtCorridor, ...] = (
    DgtCorridor(
        corridor_id="AP-7",
        name="Autopista del Mediterraneo AP-7 / A-7",
        road_aliases=("AP-7", "A-7"),
        waypoints=(
            (41.118, 1.245),
            (40.0, 0.05),
            (39.654, -0.228),
            (38.345, -0.481),
            (37.992, -1.13),
            (37.605, -0.986),
        ),
    ),
    DgtCorridor(
        corridor_id="A-30",
        name="Autovia de Murcia A-30",
        road_aliases=("A-30",),
        waypoints=(
            (37.605, -0.986),
            (37.992, -1.13),
            (38.994, -1.858),
        ),
    ),
    DgtCorridor(
        corridor_id="A-4",
        name="Autovia del Sur A-4",
        road_aliases=("A-4",),
        waypoints=(
            (40.423, -3.561),
            (39.862, -4.027),
            (39.0, -3.37),
            (38.687, -4.107),
            (37.88, -4.78),
            (37.39, -5.98),
        ),
    ),
    DgtCorridor(
        corridor_id="A-3",
        name="Autovia del Este A-3",
        road_aliases=("A-3",),
        waypoints=(
            (40.423, -3.561),
            (40.0, -3.0),
            (39.5, -1.9),
            (39.654, -0.228),
        ),
    ),
    DgtCorridor(
        corridor_id="A-2",
        name="Autovia del Nordeste A-2",
        road_aliases=("A-2",),
        waypoints=(
            (40.423, -3.561),
            (40.633, -3.167),
            (41.2, -1.8),
            (41.648, -0.889),
            (41.5, 0.4),
            (41.118, 1.245),
        ),
    ),
    DgtCorridor(
        corridor_id="AP-68",
        name="Autopista Vasco-Aragonesa AP-68",
        road_aliases=("AP-68",),
        waypoints=(
            (41.118, 1.245),
            (41.648, -0.889),
            (42.463, -2.445),
            (43.263, -2.935),
        ),
    ),
    DgtCorridor(
        corridor_id="AP-2",
        name="Autopista Zaragoza-Mediterraneo AP-2",
        road_aliases=("AP-2",),
        waypoints=(
            (41.118, 1.245),
            (41.61, 0.62),
            (41.648, -0.889),
        ),
    ),
    DgtCorridor(
        corridor_id="A-23",
        name="Autovia Mudéjar A-23",
        road_aliases=("A-23",),
        waypoints=(
            (39.654, -0.228),
            (40.2, -0.9),
            (40.5, -1.1),
            (41.648, -0.889),
        ),
    ),
    DgtCorridor(
        corridor_id="A-43",
        name="Autovia del Guadiana A-43",
        road_aliases=("A-43",),
        waypoints=(
            (38.687, -4.107),
            (38.984, -3.929),
            (38.994, -1.858),
            (39.654, -0.228),
        ),
    ),
    DgtCorridor(
        corridor_id="A-41",
        name="Autovia Ciudad Real-Puertollano A-41",
        road_aliases=("A-41",),
        waypoints=(
            (38.687, -4.107),
            (38.984, -3.929),
            (39.862, -4.027),
            (40.423, -3.561),
        ),
    ),
    DgtCorridor(
        corridor_id="A-66",
        name="Autovia de la Plata A-66 / A-5",
        road_aliases=("A-66", "A-5"),
        waypoints=(
            (37.261, -6.944),
            (38.0, -6.5),
            (39.473, -6.372),
            (40.423, -3.561),
        ),
    ),
    DgtCorridor(
        corridor_id="A-1",
        name="Autovia del Norte A-1",
        road_aliases=("A-1",),
        waypoints=(
            (43.263, -2.935),
            (42.846, -2.671),
            (41.9, -3.6),
            (40.423, -3.561),
        ),
    ),
    DgtCorridor(
        corridor_id="A-6",
        name="Autovia del Noroeste A-6",
        road_aliases=("A-6",),
        waypoints=(
            (40.423, -3.561),
            (41.652, -4.724),
        ),
    ),
    DgtCorridor(
        corridor_id="A-42",
        name="Autovia de Toledo A-42",
        road_aliases=("A-42",),
        waypoints=(
            (40.423, -3.561),
            (39.862, -4.027),
        ),
    ),
    DgtCorridor(
        corridor_id="A-31",
        name="Autovia de Alicante A-31",
        road_aliases=("A-31",),
        waypoints=(
            (39.654, -0.228),
            (38.345, -0.481),
            (38.994, -1.858),
        ),
    ),
    DgtCorridor(
        corridor_id="AP-15",
        name="Autopista de Navarra AP-15",
        road_aliases=("AP-15",),
        waypoints=(
            (42.812, -1.645),
            (42.463, -2.445),
        ),
    ),
    DgtCorridor(
        corridor_id="AP-1",
        name="Autopista del Norte AP-1",
        road_aliases=("AP-1",),
        waypoints=(
            (42.846, -2.671),
            (42.463, -2.445),
            (42.14, -0.41),
        ),
    ),
    DgtCorridor(
        corridor_id="A-68",
        name="Autovia del Ebro A-68",
        road_aliases=("A-68",),
        waypoints=(
            (41.648, -0.889),
            (41.708, -0.997),
            (42.14, -0.41),
        ),
    ),
    DgtCorridor(
        corridor_id="AP-8",
        name="Autopista del Cantabrico AP-8",
        road_aliases=("AP-8",),
        waypoints=(
            (43.263, -2.935),
            (43.339, -1.789),
        ),
    ),
)


def sha256_bytes(data: bytes) -> str:
    """Return the lowercase hexadecimal SHA-256 digest of ``data``."""
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    """Return the SHA-256 digest of the exact bytes stored at ``path``."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _equirectangular_km(
    latitude: float,
    longitude: float,
    other_latitude: float,
    other_longitude: float,
) -> float:
    """Return the great-circle approximation between two coordinates in km."""
    mean_lat = math.radians((latitude + other_latitude) / 2.0)
    delta_lon = math.radians(other_longitude - longitude) * math.cos(mean_lat)
    delta_lat = math.radians(other_latitude - latitude)
    return _EARTH_RADIUS_KM * math.hypot(delta_lon, delta_lat)


def _point_to_segment_km(
    latitude: float,
    longitude: float,
    start: tuple[float, float],
    end: tuple[float, float],
) -> float:
    """Return the distance in km from a point to a corridor segment."""
    mean_lat = math.radians(latitude)
    scale_x = math.cos(mean_lat) * _EARTH_RADIUS_KM
    scale_y = _EARTH_RADIUS_KM
    ax = math.radians(start[1] - longitude) * scale_x
    ay = math.radians(start[0] - latitude) * scale_y
    bx = math.radians(end[1] - longitude) * scale_x
    by = math.radians(end[0] - latitude) * scale_y
    dx = bx - ax
    dy = by - ay
    length_sq = dx * dx + dy * dy
    if length_sq == 0.0:
        return math.hypot(ax, ay)
    t = max(0.0, min(1.0, -(ax * dx + ay * dy) / length_sq))
    return math.hypot(ax + t * dx, ay + t * dy)


def distance_to_waypoints_km(
    latitude: float,
    longitude: float,
    waypoints: Sequence[tuple[float, float]],
) -> float:
    """Return the minimum distance in km to a polyline of waypoints."""
    if not waypoints:
        return _equirectangular_km(latitude, longitude, latitude, longitude)
    if len(waypoints) == 1:
        return _equirectangular_km(
            latitude,
            longitude,
            waypoints[0][0],
            waypoints[0][1],
        )
    return min(
        _point_to_segment_km(latitude, longitude, start, end)
        for start, end in itertools.pairwise(waypoints)
    )


def map_point_to_corridor(
    latitude: float,
    longitude: float,
    *,
    corridors: Sequence[DgtCorridor] = NETWORK_CORRIDORS,
    proximity_km: float = DEFAULT_CORRIDOR_PROXIMITY_KM,
    road_name: str | None = None,
) -> tuple[DgtCorridor, float] | None:
    """Map a coordinate to the nearest corridor within ``proximity_km``.

    When the incident names a road that matches a known corridor alias and
    that corridor is within range, the alias wins over shared or adjacent
    alignments (for example ``AP-7`` near the shared ``A-31`` corridor).
    """
    distances = [
        (
            corridor,
            distance_to_waypoints_km(
                latitude,
                longitude,
                corridor.waypoints,
            ),
        )
        for corridor in corridors
    ]
    if road_name:
        normalized_road = road_name.strip().upper()
        for corridor, distance in distances:
            if distance > proximity_km:
                continue
            aliases = {alias.upper() for alias in corridor.road_aliases}
            if normalized_road in aliases:
                return corridor, distance
    best_corridor: DgtCorridor | None = None
    best_distance = math.inf
    for corridor, distance in distances:
        if distance < best_distance:
            best_corridor = corridor
            best_distance = distance
    if best_corridor is None or best_distance > proximity_km:
        return None
    return best_corridor, best_distance


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _descendants(element: Any, local_name: str) -> list[Any]:
    return [node for node in element.iter() if _local_name(node.tag) == local_name]


def _children(element: Any, local_name: str) -> list[Any]:
    return [child for child in list(element) if _local_name(child.tag) == local_name]


def _first_text(element: Any, local_name: str) -> str | None:
    for node in element.iter():
        if _local_name(node.tag) != local_name:
            continue
        text = (node.text or "").strip()
        if text:
            return text
    return None


def _first_child_text(element: Any, local_name: str) -> str | None:
    for child in list(element):
        if _local_name(child.tag) != local_name:
            continue
        text = (child.text or "").strip()
        if text:
            return text
    return None


def _parse_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _parse_float(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        parsed = float(value)
    except ValueError:
        return None
    if not math.isfinite(parsed):
        return None
    return parsed


def _extract_coordinates(
    record: Any,
) -> tuple[tuple[float, float], ...] | str:
    """Return a tuple of ``(lat, lon)`` points or a quarantine rejection rule."""
    coordinate_nodes = _descendants(record, "pointCoordinates")
    if not coordinate_nodes:
        return "missing_coordinates"
    points: list[tuple[float, float]] = []
    for node in coordinate_nodes:
        latitude = _parse_float(_first_child_text(node, "latitude"))
        longitude = _parse_float(_first_child_text(node, "longitude"))
        if latitude is None or longitude is None:
            return "invalid_coordinates"
        if not (-90.0 <= latitude <= 90.0 and -180.0 <= longitude <= 180.0):
            return "invalid_coordinates"
        points.append((latitude, longitude))
    if not points:
        return "missing_coordinates"
    return tuple(points)


def _extract_detailed_cause(record: Any) -> str | None:
    detailed_nodes = _descendants(record, "detailedCauseType")
    for detailed in detailed_nodes:
        for child in list(detailed):
            text = (child.text or "").strip()
            if text:
                return text
    return None


def _record_type(record: Any) -> str:
    raw_type = record.attrib.get(_XSI_TYPE, "")
    return raw_type.rsplit(":", 1)[-1] if raw_type else "UnknownSituationRecord"


def _serialize_record(
    situation_id: str | None,
    record_id: str | None,
    record: Any,
) -> str:
    return json.dumps(
        {
            "situation_id": situation_id,
            "record_id": record_id,
            "raw_xml": ET.tostring(record, encoding="unicode"),
        },
        ensure_ascii=False,
        sort_keys=True,
    )


def _quarantine_record(
    *,
    record_pk: str,
    rejection_rule: str,
    raw_payload_json: str,
    detected_at: datetime,
) -> QuarantineRecord:
    digest = sha256_bytes(
        f"{SOURCE_TABLE}|{record_pk}|{rejection_rule}|{raw_payload_json}".encode()
    )
    return QuarantineRecord(
        quarantine_id=f"QUAR-{digest[:16]}",
        source_table=SOURCE_TABLE,
        record_pk=record_pk,
        rejection_rule=rejection_rule,
        raw_payload_json=raw_payload_json,
        detected_at=detected_at,
    )


def _classify_incident(
    *,
    management_type: str | None,
    lane_usages: frozenset[str],
    severity: str | None,
) -> tuple[AlertLevel, bool, bool]:
    """Return ``(alert_level, is_closure, is_full_closure)`` for a record."""
    normalized_severity = severity.lower() if severity else None
    has_all_lanes_closed = "allLanesCompleteCarriageway" in lane_usages
    is_closure = management_type in _CLOSURE_MANAGEMENT_TYPES
    is_full_closure = management_type in _FULL_CLOSURE_MANAGEMENT_TYPES and (
        management_type == "roadClosed" or has_all_lanes_closed or not lane_usages
    )
    if normalized_severity == "highest":
        alert_level: AlertLevel = "NEGRO"
    elif normalized_severity == "high":
        alert_level = "ROJO"
    elif is_full_closure:
        alert_level = "NEGRO"
    elif normalized_severity in {"medium", "moderate"}:
        alert_level = "NARANJA"
    elif normalized_severity == "low":
        alert_level = "AMARILLO"
    else:
        alert_level = "AMARILLO"
    return alert_level, is_closure, is_full_closure


def _has_dtd_declaration(raw_xml: bytes) -> bool:
    """Return whether the XML prolog declares a DTD or entity definitions."""
    data = raw_xml
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    data = data.lstrip(b" \t\r\n")
    while data:
        if data.startswith(b"<?"):
            end = data.find(b"?>")
            if end == -1:
                return False
            data = data[end + 2 :].lstrip(b" \t\r\n")
        elif data.startswith(b"<!--"):
            end = data.find(b"-->")
            if end == -1:
                return False
            data = data[end + 3 :].lstrip(b" \t\r\n")
        else:
            prefix = data[:16].upper()
            return prefix.startswith(b"<!DOCTYPE") or prefix.startswith(b"<!ENTITY")
    return False


def parse_datex2_xml(
    raw_xml: bytes,
    *,
    fetched_at: datetime | None = None,
    corridor_proximity_km: float = DEFAULT_CORRIDOR_PROXIMITY_KM,
    corridors: Sequence[DgtCorridor] = NETWORK_CORRIDORS,
) -> DgtParseResult:
    """Parse a DGT DATEX II SituationPublication XML document.

    Malformed XML documents, wrong roots, records lacking valid coordinates
    and records that cannot be mapped to a nearby network corridor are
    quarantined with deterministic IDs. Inactive records are skipped.
    """
    detected_at = fetched_at or datetime.now(tz=UTC)
    telemetry_sha256 = sha256_bytes(raw_xml)
    if _has_dtd_declaration(raw_xml):
        quarantine = _quarantine_record(
            record_pk="feed",
            rejection_rule="malicious_xml_declaration",
            raw_payload_json=json.dumps(
                {"raw_xml": raw_xml.decode("utf-8", errors="replace")},
                ensure_ascii=False,
                sort_keys=True,
            ),
            detected_at=detected_at,
        )
        return DgtParseResult(
            telemetry_sha256=telemetry_sha256,
            incidents=(),
            quarantine_records=(quarantine,),
        )
    try:
        # DTD/entity declarations are rejected above; external entities cannot
        # be resolved by ElementTree but the guard keeps S314 honest.
        root = ET.fromstring(raw_xml)  # noqa: S314
    except ET.ParseError as exc:
        raw_text = raw_xml.decode("utf-8", errors="replace")
        quarantine = _quarantine_record(
            record_pk="feed",
            rejection_rule="malformed_xml",
            raw_payload_json=json.dumps(
                {"error": str(exc), "raw_xml": raw_text},
                ensure_ascii=False,
                sort_keys=True,
            ),
            detected_at=detected_at,
        )
        return DgtParseResult(
            telemetry_sha256=telemetry_sha256,
            incidents=(),
            quarantine_records=(quarantine,),
        )

    if _local_name(root.tag) != "payload":
        raw_text = raw_xml.decode("utf-8", errors="replace")
        quarantine = _quarantine_record(
            record_pk="feed",
            rejection_rule="invalid_root",
            raw_payload_json=json.dumps(
                {"root_tag": _local_name(root.tag), "raw_xml": raw_text},
                ensure_ascii=False,
                sort_keys=True,
            ),
            detected_at=detected_at,
        )
        return DgtParseResult(
            telemetry_sha256=telemetry_sha256,
            incidents=(),
            quarantine_records=(quarantine,),
        )

    publication_time = _parse_datetime(_first_text(root, "publicationTime"))
    incidents: list[DgtIncident] = []
    quarantines: list[QuarantineRecord] = []

    for situation in _descendants(root, "situation"):
        situation_id = situation.attrib.get("id")
        records = _children(situation, "situationRecord")
        for record_index, record in enumerate(records, start=1):
            record_id = record.attrib.get("id")
            record_pk = record_id or f"{situation_id or 'unknown'}#{record_index}"
            raw_record = _serialize_record(situation_id, record_id, record)

            validity_status = _first_text(record, "validityStatus") or "active"
            if validity_status.lower() != "active":
                continue

            if not record_id:
                quarantines.append(
                    _quarantine_record(
                        record_pk=record_pk,
                        rejection_rule="missing_record_id",
                        raw_payload_json=raw_record,
                        detected_at=detected_at,
                    )
                )
                continue

            coordinates = _extract_coordinates(record)
            if isinstance(coordinates, str):
                quarantines.append(
                    _quarantine_record(
                        record_pk=record_pk,
                        rejection_rule=coordinates,
                        raw_payload_json=raw_record,
                        detected_at=detected_at,
                    )
                )
                continue

            latitude = sum(point[0] for point in coordinates) / len(coordinates)
            longitude = sum(point[1] for point in coordinates) / len(coordinates)
            road_name = _first_text(record, "roadName") or ""
            match = map_point_to_corridor(
                latitude,
                longitude,
                corridors=corridors,
                proximity_km=corridor_proximity_km,
                road_name=road_name,
            )
            if match is None:
                quarantines.append(
                    _quarantine_record(
                        record_pk=record_pk,
                        rejection_rule="unmappable_corridor",
                        raw_payload_json=raw_record,
                        detected_at=detected_at,
                    )
                )
                continue

            corridor, distance_km = match
            severity = _first_text(record, "severity")
            management_type = _first_text(
                record,
                "roadOrCarriagewayOrLaneManagementType",
            )
            lane_usages = frozenset(
                text
                for text in (
                    (node.text or "").strip()
                    for node in _descendants(record, "laneUsage")
                )
                if text
            )
            alert_level, is_closure, is_full_closure = _classify_incident(
                management_type=management_type,
                lane_usages=lane_usages,
                severity=severity,
            )
            lane_usage = _first_text(record, "laneUsage")
            validity_node = next(
                (node for node in _descendants(record, "validityTimeSpecification")),
                None,
            )
            started_at = _parse_datetime(
                _first_text(validity_node, "overallStartTime")
                if validity_node is not None
                else _first_text(record, "overallStartTime")
            )
            ends_at = _parse_datetime(
                _first_text(validity_node, "overallEndTime")
                if validity_node is not None
                else _first_text(record, "overallEndTime")
            )
            updated_at = _parse_datetime(
                _first_text(record, "situationRecordVersionTime")
            )
            incidents.append(
                DgtIncident(
                    incident_id=record_id,
                    situation_id=situation_id,
                    record_type=_record_type(record),
                    road_name=road_name,
                    corridor_id=corridor.corridor_id,
                    distance_to_corridor_km=round(distance_km, 3),
                    latitude=round(latitude, 6),
                    longitude=round(longitude, 6),
                    province=_first_text(record, "province"),
                    municipality=_first_text(record, "municipality"),
                    kilometer_point=_parse_float(_first_text(record, "kilometerPoint")),
                    cause_type=_first_text(record, "causeType"),
                    detailed_cause_type=_extract_detailed_cause(record),
                    management_type=management_type,
                    lane_usage=lane_usage,
                    severity=severity.lower() if severity else None,
                    alert_level=alert_level,
                    is_closure=is_closure,
                    is_full_closure=is_full_closure,
                    force_majeure_eligible=(
                        is_closure and alert_level in _FORCE_MAJEURE_LEVELS
                    ),
                    validity_status=validity_status.lower(),
                    started_at=started_at,
                    ends_at=ends_at,
                    updated_at=updated_at,
                    telemetry_sha256=telemetry_sha256,
                )
            )

    return DgtParseResult(
        telemetry_sha256=telemetry_sha256,
        publication_time=publication_time,
        incidents=tuple(incidents),
        quarantine_records=tuple(quarantines),
    )


def _manifest_path(snapshot_dir: Path) -> Path:
    return snapshot_dir / MANIFEST_FILENAME


def write_raw_snapshot(
    *,
    snapshot_dir: Path,
    raw_xml: bytes,
    source_url: str,
    fetched_at: datetime,
    publication_time: datetime | None,
) -> DgtSnapshotManifest:
    """Persist raw DGT XML bytes and their SHA-256 sidecar manifest atomically."""
    snapshot_dir.mkdir(parents=True, exist_ok=True)
    digest = sha256_bytes(raw_xml)
    token = f"{os.getpid()}-{uuid.uuid4().hex}"
    snapshot_path = snapshot_dir / SNAPSHOT_FILENAME
    temp_snapshot = snapshot_path.with_name(f".{snapshot_path.name}.{token}.tmp")
    temp_snapshot.write_bytes(raw_xml)
    temp_snapshot.replace(snapshot_path)

    manifest = DgtSnapshotManifest(
        sha256=digest,
        bytes=len(raw_xml),
        source_url=source_url,
        fetched_at=fetched_at,
        publication_time=publication_time,
    )
    manifest_path = _manifest_path(snapshot_dir)
    temp_manifest = manifest_path.with_name(f".{manifest_path.name}.{token}.tmp")
    rendered = json.dumps(
        manifest.model_dump(mode="json"),
        ensure_ascii=False,
        indent=2,
        sort_keys=True,
    )
    temp_manifest.write_text(rendered + "\n", encoding="utf-8")
    temp_manifest.replace(manifest_path)
    logger.info("Persisted DGT snapshot %s (%s)", SNAPSHOT_FILENAME, digest[:12])
    return manifest


def load_raw_snapshot(
    snapshot_dir: Path = DEFAULT_SNAPSHOT_DIR,
) -> tuple[bytes, DgtSnapshotManifest]:
    """Load and SHA-256 verify the DGT XML snapshot and sidecar manifest."""
    snapshot_path = snapshot_dir / SNAPSHOT_FILENAME
    if not snapshot_path.exists():
        raise DgtSnapshotNotFoundError(f"DGT snapshot {snapshot_path} does not exist")
    manifest_path = _manifest_path(snapshot_dir)
    if not manifest_path.exists():
        raise DgtSnapshotIntegrityError(
            f"DGT snapshot manifest {manifest_path} does not exist"
        )
    manifest = DgtSnapshotManifest.model_validate_json(
        manifest_path.read_text(encoding="utf-8")
    )
    if manifest.feed != FEED_NAME or manifest.filename != SNAPSHOT_FILENAME:
        raise DgtSnapshotIntegrityError(
            f"Snapshot manifest {manifest_path} does not describe {SNAPSHOT_FILENAME}"
        )
    raw_xml = snapshot_path.read_bytes()
    actual_sha256 = sha256_bytes(raw_xml)
    if actual_sha256 != manifest.sha256:
        raise DgtSnapshotIntegrityError(
            f"DGT snapshot {SNAPSHOT_FILENAME} SHA-256 mismatch: "
            f"expected {manifest.sha256}, got {actual_sha256}"
        )
    if len(raw_xml) != manifest.bytes:
        raise DgtSnapshotIntegrityError(
            f"DGT snapshot {SNAPSHOT_FILENAME} size mismatch: "
            f"expected {manifest.bytes}, got {len(raw_xml)}"
        )
    return raw_xml, manifest


class DgtTrafficClient:
    """Fetch, parse and snapshot DGT DATEX II traffic incidents."""

    def __init__(
        self,
        *,
        feed_url: str = DEFAULT_FEED_URL,
        snapshot_dir: Path = DEFAULT_SNAPSHOT_DIR,
        transport: httpx.BaseTransport | None = None,
        timeout_seconds: float = 60.0,
        max_attempts: int = 3,
        backoff_base_seconds: float = 0.25,
        sleep: Callable[[float], None] = time.sleep,
        persist_snapshots: bool = True,
        corridor_proximity_km: float = DEFAULT_CORRIDOR_PROXIMITY_KM,
        corridors: Sequence[DgtCorridor] = NETWORK_CORRIDORS,
    ) -> None:
        """Configure endpoints, retry policy, snapshot storage and mapping."""
        if max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        self._feed_url = feed_url
        self._snapshot_dir = snapshot_dir
        self._transport = transport
        self._timeout_seconds = timeout_seconds
        self._max_attempts = max_attempts
        self._backoff_base_seconds = backoff_base_seconds
        self._sleep = sleep
        self._persist_snapshots = persist_snapshots
        self._corridor_proximity_km = corridor_proximity_km
        self._corridors = corridors

    def fetch(
        self,
        mode: ExternalFeedsMode = "snapshot",
    ) -> DgtFeedSnapshot:
        """Fetch DGT incidents in ``live`` mode with snapshot fallback."""
        if mode == "snapshot":
            return self._fetch_snapshot(
                requested_mode="snapshot",
                degraded=False,
                attempts=0,
                error=None,
            )
        try:
            raw_xml, attempts = self._fetch_live_raw()
            fetched_at = datetime.now(tz=UTC)
            parsed = parse_datex2_xml(
                raw_xml,
                fetched_at=fetched_at,
                corridor_proximity_km=self._corridor_proximity_km,
                corridors=self._corridors,
            )
            digest = parsed.telemetry_sha256
            if self._persist_snapshots:
                manifest = write_raw_snapshot(
                    snapshot_dir=self._snapshot_dir,
                    raw_xml=raw_xml,
                    source_url=self._feed_url,
                    fetched_at=fetched_at,
                    publication_time=parsed.publication_time,
                )
                digest = manifest.sha256
            return DgtFeedSnapshot(
                feed=FEED_NAME,
                requested_mode="live",
                mode="live",
                degraded=False,
                attempts=attempts,
                source_url=self._feed_url,
                fetched_at=fetched_at,
                snapshot_sha256=digest,
                publication_time=parsed.publication_time,
                incidents=parsed.incidents,
                quarantine_records=parsed.quarantine_records,
            )
        except DgtFeedError as live_error:
            attempts = (
                live_error.attempts if isinstance(live_error, DgtFeedFetchError) else 0
            )
            logger.warning(
                "Live fetch for %s failed (%s); falling back to snapshot %s",
                FEED_NAME,
                live_error,
                SNAPSHOT_FILENAME,
            )
            try:
                return self._fetch_snapshot(
                    requested_mode="live",
                    degraded=True,
                    attempts=attempts,
                    error=str(live_error),
                )
            except DgtFeedError as snapshot_error:
                raise DgtFeedError(
                    f"Live fetch for {FEED_NAME} failed ({live_error}) and "
                    f"snapshot fallback failed ({snapshot_error})"
                ) from live_error

    def _new_client(self) -> httpx.Client:
        return httpx.Client(
            timeout=self._timeout_seconds,
            transport=self._transport,
            follow_redirects=True,
            headers={
                "Accept": "application/xml, text/xml;q=0.9, */*;q=0.1",
                "User-Agent": _USER_AGENT,
            },
        )

    def _fetch_live_raw(self) -> tuple[bytes, int]:
        last_error: Exception | None = None
        for attempt in range(1, self._max_attempts + 1):
            try:
                with self._new_client() as client:
                    response = client.get(self._feed_url)
                    response.raise_for_status()
                    raw_xml = response.content
                if not raw_xml.strip():
                    raise ValueError("empty DGT XML response")
                return raw_xml, attempt
            except (httpx.HTTPError, ValueError) as exc:
                last_error = exc
                if attempt < self._max_attempts:
                    delay = self._backoff_base_seconds * (2 ** (attempt - 1))
                    logger.warning(
                        "DGT HTTP attempt %d/%d failed (%s); retrying in %.2fs",
                        attempt,
                        self._max_attempts,
                        exc,
                        delay,
                    )
                    self._sleep(delay)
        raise DgtFeedFetchError(
            f"GET {self._feed_url} failed after {self._max_attempts} attempts: "
            f"{last_error}",
            attempts=self._max_attempts,
        ) from last_error

    def _fetch_snapshot(
        self,
        *,
        requested_mode: ExternalFeedsMode,
        degraded: bool,
        attempts: int,
        error: str | None,
    ) -> DgtFeedSnapshot:
        raw_xml, manifest = load_raw_snapshot(self._snapshot_dir)
        parsed = parse_datex2_xml(
            raw_xml,
            fetched_at=manifest.fetched_at,
            corridor_proximity_km=self._corridor_proximity_km,
            corridors=self._corridors,
        )
        return DgtFeedSnapshot(
            feed=FEED_NAME,
            requested_mode=requested_mode,
            mode="snapshot",
            degraded=degraded,
            attempts=attempts,
            error=error,
            source_url=manifest.source_url,
            fetched_at=manifest.fetched_at,
            snapshot_sha256=manifest.sha256,
            publication_time=parsed.publication_time,
            incidents=parsed.incidents,
            quarantine_records=parsed.quarantine_records,
        )
