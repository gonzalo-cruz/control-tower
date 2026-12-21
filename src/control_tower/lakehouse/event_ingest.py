"""Append-only Delta Bronze ingestion for deterministic stochastic events.

Simulation events from :mod:`control_tower.domain.events` are persisted under
``<DELTA_ROOT>/bronze/sim_events_raw`` as an explicit Delta table with real
``_delta_log`` commits. Each POST to ``/sim/events`` appends one immutable
commit whose rows preserve the canonical event JSON, legal trigger, severity
curve, cascades and verifiable telemetry proof hash (V20-01).

The table is append-only and may accumulate multiple streams. The row dedup
key is ``event_id`` (built from the payload-unique ``stream_id`` covering all
generation inputs) or equivalently ``(stream_id, sequence)``; callers can pass
``stream_id`` to :func:`read_sim_events` to isolate one stream.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import pyarrow as pa
from pydantic import BaseModel, ConfigDict, Field

from control_tower.domain.events import (
    StochasticEvent,
    canonical_json,
    compute_events_sha256,
)
from control_tower.lakehouse.delta_io import (
    append_table_rows,
    delta_log_versions,
    read_table_version,
)

logger = logging.getLogger(__name__)

SIM_EVENTS_BRONZE_TABLE = "sim_events_raw"
SIM_EVENTS_SOURCE = "control_tower.domain.events"
_UTC_TIMESTAMP = pa.timestamp("us", tz="UTC")
_FROZEN = ConfigDict(frozen=True, extra="forbid")

SIM_EVENTS_SCHEMA = pa.schema(
    [
        pa.field("event_id", pa.string()),
        pa.field("stream_id", pa.string()),
        pa.field("sequence", pa.int64()),
        pa.field("event_type", pa.string()),
        pa.field("scenario", pa.string()),
        pa.field("seed", pa.int64()),
        pa.field("occurred_at", _UTC_TIMESTAMP),
        pa.field("duration_hours", pa.float64()),
        pa.field("severity", pa.string()),
        pa.field("severity_score", pa.float64()),
        pa.field("curve_shape", pa.string()),
        pa.field("severity_curve_json", pa.string()),
        pa.field("affected_node_ids_json", pa.string()),
        pa.field("affected_edge_ids_json", pa.string()),
        pa.field("affected_modes_json", pa.string()),
        pa.field("affected_sku_ids_json", pa.string()),
        pa.field("legal_trigger_json", pa.string()),
        pa.field("telemetry_measurements_json", pa.string()),
        pa.field("telemetry_proof_sha256", pa.string()),
        pa.field("cascades_json", pa.string()),
        pa.field("payload_json", pa.string()),
        pa.field("source", pa.string()),
        pa.field("ingested_at", _UTC_TIMESTAMP),
    ]
)


class SimEventIngestReport(BaseModel):
    """Provenance receipt for one Delta Bronze append of simulated events."""

    model_config = _FROZEN

    table_name: str
    table_path: str
    stream_id: str
    event_count: int = Field(ge=1)
    rows_written: int = Field(ge=1)
    version_before: int | None = None
    version_after: int = Field(ge=0)
    total_rows: int = Field(ge=1)
    events_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    ingested_at: datetime

    def __str__(self) -> str:
        """Return a concise audit summary for logging."""
        return (
            f"{self.table_name}@{self.version_after} "
            f"rows_written={self.rows_written} total_rows={self.total_rows}"
        )


def sim_events_table_path(
    bronze_dir: Path,
    *,
    table_name: str = SIM_EVENTS_BRONZE_TABLE,
) -> Path:
    """Return the Bronze Delta table directory for simulation events."""
    return bronze_dir / table_name


def _normalize_ingested_at(value: datetime | None) -> datetime:
    """Return a timezone-aware UTC ingestion timestamp."""
    if value is None:
        return datetime.now(UTC)
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def build_sim_events_table(
    events: Sequence[StochasticEvent],
    *,
    ingested_at: datetime | None = None,
) -> pa.Table:
    """Project immutable domain events into the Bronze PyArrow schema."""
    if not events:
        raise ValueError("at least one stochastic event is required")
    resolved_ingested_at = _normalize_ingested_at(ingested_at)
    rows: list[dict[str, object]] = []
    for event in events:
        payload = event.model_dump(mode="json")
        rows.append(
            {
                "event_id": event.event_id,
                "stream_id": event.stream_id,
                "sequence": event.sequence,
                "event_type": event.event_type.value,
                "scenario": event.scenario,
                "seed": event.seed,
                "occurred_at": event.occurred_at,
                "duration_hours": event.duration_hours,
                "severity": event.severity,
                "severity_score": event.severity_score,
                "curve_shape": event.curve_shape,
                "severity_curve_json": canonical_json(payload["severity_curve"]),
                "affected_node_ids_json": canonical_json(payload["affected_node_ids"]),
                "affected_edge_ids_json": canonical_json(payload["affected_edge_ids"]),
                "affected_modes_json": canonical_json(payload["affected_modes"]),
                "affected_sku_ids_json": canonical_json(payload["affected_sku_ids"]),
                "legal_trigger_json": canonical_json(payload["legal_trigger"]),
                "telemetry_measurements_json": canonical_json(
                    payload["telemetry_measurements"]
                ),
                "telemetry_proof_sha256": event.telemetry_proof_sha256,
                "cascades_json": canonical_json(payload["cascades"]),
                "payload_json": canonical_json(payload),
                "source": SIM_EVENTS_SOURCE,
                "ingested_at": resolved_ingested_at,
            }
        )
    return pa.Table.from_pylist(rows, schema=SIM_EVENTS_SCHEMA)


def ingest_sim_events(
    bronze_dir: Path,
    events: Sequence[StochasticEvent],
    *,
    ingested_at: datetime | None = None,
    table_name: str = SIM_EVENTS_BRONZE_TABLE,
) -> SimEventIngestReport:
    """Append a deterministic event batch to the Bronze Delta table."""
    if not events:
        raise ValueError("at least one stochastic event is required")
    stream_ids = {event.stream_id for event in events}
    if len(stream_ids) != 1:
        raise ValueError("a Bronze event commit must belong to one stream")
    resolved_ingested_at = _normalize_ingested_at(ingested_at)
    table_path = sim_events_table_path(bronze_dir, table_name=table_name)
    before_versions = delta_log_versions(table_path)
    table = build_sim_events_table(events, ingested_at=resolved_ingested_at)
    commit = append_table_rows(table_path, table, table_name=table_name)
    stored = read_table_version(table_path)
    report = SimEventIngestReport(
        table_name=table_name,
        table_path=str(table_path),
        stream_id=next(iter(stream_ids)),
        event_count=len(events),
        rows_written=commit.row_count,
        version_before=before_versions[-1] if before_versions else None,
        version_after=commit.version,
        total_rows=stored.num_rows,
        events_sha256=compute_events_sha256(events),
        ingested_at=resolved_ingested_at,
    )
    logger.info("Ingested simulated events into Bronze: %s", report)
    return report


def read_sim_events(
    bronze_dir: Path,
    *,
    version: int | None = None,
    stream_id: str | None = None,
    table_name: str = SIM_EVENTS_BRONZE_TABLE,
) -> tuple[StochasticEvent, ...]:
    """Read validated stochastic events from Bronze at a version or latest.

    Args:
        bronze_dir: Bronze Delta root containing ``sim_events_raw``.
        version: Optional Delta version for Time Travel (defaults to latest).
        stream_id: Optional exact stream filter; omit to read every stream in
            the append-only table. Dedup on ``event_id`` or
            ``(stream_id, sequence)``.
        table_name: Override for tests or alternate Bronze table names.
    """
    table_path = sim_events_table_path(bronze_dir, table_name=table_name)
    if not (table_path / "_delta_log").is_dir():
        return ()
    table = read_table_version(table_path, version=version)
    raw_payloads = table.column("payload_json").to_pylist()
    events = tuple(
        StochasticEvent.model_validate(json.loads(str(payload)))
        for payload in raw_payloads
    )
    if stream_id is None:
        return events
    return tuple(event for event in events if event.stream_id == stream_id)


def latest_sim_events_version(
    bronze_dir: Path,
    *,
    table_name: str = SIM_EVENTS_BRONZE_TABLE,
) -> int | None:
    """Return the latest Delta version of the simulation events table."""
    versions = delta_log_versions(
        sim_events_table_path(bronze_dir, table_name=table_name)
    )
    return versions[-1] if versions else None


__all__ = [
    "SIM_EVENTS_BRONZE_TABLE",
    "SIM_EVENTS_SCHEMA",
    "SIM_EVENTS_SOURCE",
    "SimEventIngestReport",
    "build_sim_events_table",
    "ingest_sim_events",
    "latest_sim_events_version",
    "read_sim_events",
    "sim_events_table_path",
]
