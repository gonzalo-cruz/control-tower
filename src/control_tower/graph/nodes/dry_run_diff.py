"""Dry-run SQL diff + auto-drafted legal packet node (F2-06, D17).

This module computes, in parallel and without mutating PostgreSQL:

1. A Git-style unified SQL diff over the exact ``erp.shipments``,
   ``erp.allocations`` and ``erp.inventory`` mutations of a selected plan. The
   SQL diff is canonical (stable column order, fixed timestamp precision and
   sorted row order), so identical requests produce byte-identical output and
   an identical ``diff_sha256``.
2. An auto-drafted legal dispatch packet (Force Majeure notice or waiver
   invocation) embedding verbatim bbox-grounded contract citations and the
   SHA-256 digests of the raw DGT DATEX II and Open-Meteo snapshots, yielding a
   deterministic ``legal_notice_sha256``.

The executor (``erp_executor.py``) persists the structured mutation plan with
these two digests in the same ACID transaction as the ``erp.*`` writes.
"""

from __future__ import annotations

import difflib
import hashlib
import logging
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Final, Literal

import psycopg
from psycopg import sql
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from control_tower.config import Settings
from control_tower.db.postgres import connect
from control_tower.external.dgt_datex2 import FEED_NAME as DGT_FEED_NAME
from control_tower.external.dgt_datex2 import load_raw_snapshot
from control_tower.external.open_meteo import FEED_NAME as OPEN_METEO_FEED_NAME
from control_tower.external.open_meteo import (
    SNAPSHOT_FILENAME as OPEN_METEO_SNAPSHOT_FILENAME,
)
from control_tower.external.snapshots import DEFAULT_SNAPSHOT_DIR, load_snapshot

logger = logging.getLogger(__name__)

ErpTable = Literal["erp.shipments", "erp.allocations", "erp.inventory"]
ErpOperation = Literal["INSERT", "UPDATE", "DELETE"]
LegalNoticeType = Literal["INVOKE_FORCE_MAJEURE", "APPLY_WAIVER"]
JsonScalar = str | int | float | bool | None

ERP_TABLES: Final[tuple[ErpTable, ...]] = (
    "erp.shipments",
    "erp.allocations",
    "erp.inventory",
)

ERP_TABLE_KEY_COLUMNS: Final[dict[str, tuple[str, ...]]] = {
    "erp.shipments": ("shipment_id",),
    "erp.allocations": ("allocation_id",),
    "erp.inventory": ("node_id", "sku_id"),
}

ERP_TABLE_COLUMNS: Final[dict[str, tuple[str, ...]]] = {
    "erp.shipments": (
        "shipment_id",
        "order_id",
        "origin_node_id",
        "destination_node_id",
        "mode",
        "sku_id",
        "quantity_t",
        "depart_at",
        "eta_at",
        "status",
        "created_at",
        "updated_at",
    ),
    "erp.allocations": (
        "allocation_id",
        "order_id",
        "shipment_id",
        "node_id",
        "sku_id",
        "quantity_t",
        "status",
        "allocated_at",
        "updated_at",
    ),
    "erp.inventory": (
        "node_id",
        "sku_id",
        "quantity_t",
        "reserved_t",
        "updated_at",
    ),
}

_INSERT_COLUMNS: Final[dict[str, tuple[str, ...]]] = {
    "erp.shipments": (
        "order_id",
        "origin_node_id",
        "destination_node_id",
        "mode",
        "sku_id",
        "quantity_t",
        "depart_at",
        "eta_at",
        "status",
    ),
    "erp.allocations": (
        "order_id",
        "shipment_id",
        "node_id",
        "sku_id",
        "quantity_t",
        "status",
    ),
    "erp.inventory": (
        "quantity_t",
        "reserved_t",
    ),
}

_INSERT_REQUIRED_COLUMNS: Final[dict[str, tuple[str, ...]]] = {
    "erp.shipments": (
        "order_id",
        "origin_node_id",
        "destination_node_id",
        "mode",
        "sku_id",
        "quantity_t",
    ),
    "erp.allocations": (
        "order_id",
        "node_id",
        "sku_id",
        "quantity_t",
    ),
    "erp.inventory": ("quantity_t",),
}

_INSERT_DEFAULTS: Final[dict[str, dict[str, JsonScalar]]] = {
    "erp.shipments": {
        "depart_at": None,
        "eta_at": None,
        "status": "PLANNED",
    },
    "erp.allocations": {
        "shipment_id": None,
        "status": "PLANNED",
    },
    "erp.inventory": {
        "reserved_t": 0.0,
    },
}

_MANAGED_TIMESTAMP_COLUMNS: Final[dict[str, tuple[str, ...]]] = {
    "erp.shipments": ("created_at", "updated_at"),
    "erp.allocations": ("allocated_at", "updated_at"),
    "erp.inventory": ("updated_at",),
}

_NUMERIC_COLUMNS: Final[frozenset[str]] = frozenset({"quantity_t", "reserved_t"})
_TIMESTAMP_COLUMNS: Final[frozenset[str]] = frozenset(
    {"depart_at", "eta_at", "created_at", "updated_at", "allocated_at"}
)
_NULLABLE_COLUMNS: Final[frozenset[tuple[str, str]]] = frozenset(
    {
        ("erp.shipments", "depart_at"),
        ("erp.shipments", "eta_at"),
        ("erp.allocations", "shipment_id"),
    }
)
_ALLOWED_MODES: Final[frozenset[str]] = frozenset({"TRUCK", "RAIL", "SEA"})
REQUIRED_TELEMETRY_FEEDS: Final[tuple[str, ...]] = (
    DGT_FEED_NAME,
    OPEN_METEO_FEED_NAME,
)
_NUMERIC_QUANTUM = Decimal("0.001")
_DEFAULT_SNAPSHOT_DIR: Final[Path] = DEFAULT_SNAPSHOT_DIR

_FROZEN = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)


class DryRunDiffError(RuntimeError):
    """Raised when the current ERP state cannot satisfy a mutation plan."""


def _ensure_utc(value: datetime) -> datetime:
    """Normalize a datetime to timezone-aware UTC (naive values assumed UTC)."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _normalize_optional_utc(value: datetime | None) -> datetime | None:
    """Normalize an optional datetime to UTC."""
    return None if value is None else _ensure_utc(value)


def sha256_text(text: str) -> str:
    """Return the lowercase SHA-256 hex digest of UTF-8 ``text``."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def resolve_idempotency_key(
    *,
    incident_id: str,
    branch_id: str,
    plan_id: str,
    override: str | None = None,
) -> str:
    """Resolve the deterministic idempotency key for an execution.

    Defaults to ``f"{incident_id}:{branch_id}:{plan_id}"`` as specified in the
    demo/idempotency contract (D17).
    """
    if override is not None:
        if not override.strip():
            raise ValueError("idempotency_key override must be non-empty")
        return override
    return f"{incident_id}:{branch_id}:{plan_id}"


class LegalCitation(BaseModel):
    """Bbox-grounded verbatim contract citation embedded in the legal packet."""

    model_config = _FROZEN

    pdf_id: str = Field(min_length=1)
    doc_type: Literal["MSA", "ADDENDUM", "CARRIER_TARIFF", "ADR_ESG_CHARTER"]
    entity_id: str = Field(min_length=1)
    clause_id: str = Field(min_length=1)
    page_number: int = Field(ge=1)
    bbox_json: tuple[float, float, float, float]
    verbatim_quote: str = Field(min_length=1)
    section_title: str | None = None

    @model_validator(mode="after")
    def _validate_bbox(self) -> LegalCitation:
        x0, y0, x1, y1 = self.bbox_json
        if not all(0.0 <= coordinate <= 1.0 for coordinate in self.bbox_json):
            raise ValueError(f"Citation {self.pdf_id} bbox outside [0, 1]")
        if x0 >= x1 or y0 >= y1:
            raise ValueError(f"Citation {self.pdf_id} bbox has non-positive area")
        if not self.verbatim_quote.strip():
            raise ValueError(f"Citation {self.pdf_id} needs a verbatim quote")
        return self


class TelemetryProof(BaseModel):
    """SHA-256 provenance proof for a raw DGT/Open-Meteo snapshot payload."""

    model_config = _FROZEN

    feed: str = Field(min_length=1)
    filename: str = Field(min_length=1)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    bytes: int = Field(ge=0)
    source_url: str = Field(min_length=1)
    fetched_at: datetime
    publication_time: datetime | None = None

    @field_validator("fetched_at")
    @classmethod
    def _normalize_fetched_at(cls, value: datetime) -> datetime:
        return _ensure_utc(value)

    @field_validator("publication_time")
    @classmethod
    def _normalize_publication_time(cls, value: datetime | None) -> datetime | None:
        return _normalize_optional_utc(value)


class LegalNoticeRequest(BaseModel):
    """Inputs required to draft a Force Majeure notice or waiver invocation."""

    model_config = _FROZEN

    notice_type: LegalNoticeType
    entity_id: str = Field(min_length=1)
    counterparty: str = Field(min_length=1)
    subject: str = Field(min_length=1)
    citations: tuple[LegalCitation, ...] = Field(min_length=1)
    telemetry_proofs: tuple[TelemetryProof, ...] = ()
    unlock_id: str | None = None
    fee_eur: float = Field(default=0.0, ge=0.0)
    gross_savings_eur: float | None = Field(default=None, ge=0.0)
    net_roi_eur: float | None = None
    declaration: str = ""

    @model_validator(mode="after")
    def _unique_telemetry_feeds(self) -> LegalNoticeRequest:
        feeds = [proof.feed for proof in self.telemetry_proofs]
        if len(feeds) != len(set(feeds)):
            raise ValueError("Duplicate telemetry proof feeds in legal notice")
        return self


class ErpMutation(BaseModel):
    """One exact row mutation against ``erp.shipments/allocations/inventory``."""

    model_config = _FROZEN

    table: ErpTable
    operation: ErpOperation
    key: dict[str, str]
    values: dict[str, JsonScalar] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_shape(self) -> ErpMutation:
        expected_key = set(ERP_TABLE_KEY_COLUMNS[self.table])
        if set(self.key) != expected_key:
            raise ValueError(f"{self.table} key must be exactly {sorted(expected_key)}")
        for column, value in self.key.items():
            if not value.strip() or "\n" in value or "\r" in value:
                raise ValueError(f"{self.table}.{column} key must be non-empty")
        for column in self.values:
            if "\n" in column or "\r" in column:
                raise ValueError("Invalid column name")
        allowed = set(_INSERT_COLUMNS[self.table])
        if self.operation == "DELETE":
            if self.values:
                raise ValueError("DELETE mutations must not carry values")
        elif self.operation == "INSERT":
            unknown = set(self.values) - allowed
            if unknown:
                raise ValueError(
                    f"{self.table} INSERT has unknown columns {sorted(unknown)}"
                )
            missing = set(_INSERT_REQUIRED_COLUMNS[self.table]) - set(self.values)
            if missing:
                raise ValueError(
                    f"{self.table} INSERT missing required columns {sorted(missing)}"
                )
        else:
            if not self.values:
                raise ValueError("UPDATE mutations must carry at least one change")
            unknown = set(self.values) - allowed
            if unknown:
                raise ValueError(
                    f"{self.table} UPDATE has unknown columns {sorted(unknown)}"
                )
        return self


class DryRunRequest(BaseModel):
    """Complete input for a side-effect-free dry-run diff + legal notice."""

    model_config = _FROZEN

    incident_id: str = Field(min_length=1)
    thread_id: str = Field(min_length=1)
    branch_id: str = Field(min_length=1)
    plan_id: str = Field(min_length=1)
    selected_plan: str | None = None
    idempotency_key: str | None = None
    effective_at: datetime
    mutations: tuple[ErpMutation, ...] = ()
    legal_notice: LegalNoticeRequest

    @field_validator("effective_at")
    @classmethod
    def _normalize_effective_at(cls, value: datetime) -> datetime:
        return _ensure_utc(value)

    @model_validator(mode="after")
    def _unique_mutations(self) -> DryRunRequest:
        seen: set[tuple[str, tuple[str, ...]]] = set()
        for mutation in self.mutations:
            identity = (mutation.table, canonical_key(mutation.table, mutation.key))
            if identity in seen:
                raise ValueError(
                    f"Duplicate mutation for {mutation.table} {identity[1]}"
                )
            seen.add(identity)
        return self


class LegalNoticePacket(BaseModel):
    """Rendered, hash-addressed Force Majeure / waiver dispatch packet."""

    model_config = _FROZEN

    notice_id: str
    notice_type: LegalNoticeType
    incident_id: str
    thread_id: str
    branch_id: str
    plan_id: str
    issued_at: datetime
    entity_id: str
    counterparty: str
    subject: str
    unlock_id: str | None = None
    citations: tuple[LegalCitation, ...]
    telemetry_proofs: tuple[TelemetryProof, ...]
    fee_eur: float
    gross_savings_eur: float | None = None
    net_roi_eur: float | None = None
    declaration: str
    notice_text: str
    legal_notice_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class DryRunDiffResult(BaseModel):
    """Deterministic dry-run artifacts ready for HITL approval and execution."""

    model_config = _FROZEN

    incident_id: str
    thread_id: str
    branch_id: str
    plan_id: str
    selected_plan: str
    idempotency_key: str
    effective_at: datetime
    sql_diff: str
    diff_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    legal_packet: LegalNoticePacket
    legal_notice_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    rows_affected: int = Field(ge=0)
    affected_tables: tuple[str, ...]
    mutation_count: int = Field(ge=0)
    mutations: tuple[ErpMutation, ...]

    @property
    def legal_notice_text(self) -> str:
        """Convenience accessor for the rendered legal notice text."""
        return self.legal_packet.notice_text


CurrentRows = Mapping[str, Mapping[tuple[str, ...], Mapping[str, Any]]]
TableKey = tuple[str, ...]


def canonical_key(table: str, key: Mapping[str, str]) -> TableKey:
    """Return the primary-key values in canonical schema order."""
    return tuple(key[column] for column in ERP_TABLE_KEY_COLUMNS[table])


def _qualified_table(table: str) -> sql.Identifier:
    """Return a safely quoted SQL identifier for an ``erp.<table>`` name."""
    schema, name = table.split(".", 1)
    return sql.Identifier(schema, name)


def _parse_timestamp(value: Any, *, column: str) -> datetime:
    """Parse a mutation/DB timestamp and normalize it to UTC."""
    if isinstance(value, bool):
        raise ValueError(f"{column} must be an ISO timestamp or datetime")
    if isinstance(value, datetime):
        return _ensure_utc(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            raise ValueError(f"{column} must not be empty")
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError as exc:
            raise ValueError(f"Invalid timestamp for {column}: {value!r}") from exc
        return _ensure_utc(parsed)
    raise ValueError(f"{column} must be an ISO timestamp or datetime")


def _normalize_value(table: str, column: str, value: Any) -> Any:
    """Validate and normalize one column value for a table mutation."""
    if column in _NUMERIC_COLUMNS:
        if value is None or isinstance(value, bool):
            raise ValueError(f"{table}.{column} must be numeric")
        try:
            numeric = Decimal(str(value))
            if not numeric.is_finite():
                raise InvalidOperation
            quantized = numeric.quantize(_NUMERIC_QUANTUM, rounding=ROUND_HALF_UP)
        except (
            InvalidOperation,
            OverflowError,
            ValueError,
        ) as exc:
            raise ValueError(
                f"{table}.{column} must be a finite numeric value "
                "representable with 0.001 precision"
            ) from exc
        if column == "quantity_t":
            if table == "erp.inventory" and quantized < 0:
                raise ValueError(f"{table}.quantity_t must be >= 0")
            if table != "erp.inventory" and quantized <= 0:
                raise ValueError(f"{table}.quantity_t must be > 0")
        if column == "reserved_t" and quantized < 0:
            raise ValueError(f"{table}.reserved_t must be >= 0")
        return quantized
    if column in _TIMESTAMP_COLUMNS:
        if value is None:
            if (table, column) in _NULLABLE_COLUMNS:
                return None
            raise ValueError(f"{table}.{column} must not be NULL")
        return _parse_timestamp(value, column=f"{table}.{column}")
    if value is None:
        if (table, column) in _NULLABLE_COLUMNS:
            return None
        raise ValueError(f"{table}.{column} must not be NULL")
    if not isinstance(value, str):
        raise ValueError(f"{table}.{column} must be a string")
    text = value.strip()
    if not text:
        raise ValueError(f"{table}.{column} must be non-empty")
    if "\n" in text or "\r" in text:
        raise ValueError(f"{table}.{column} must be single-line")
    if column == "mode" and text not in _ALLOWED_MODES:
        raise ValueError(f"Unsupported transport mode {text!r}")
    return text


def build_insert_row(
    mutation: ErpMutation,
    effective_at: datetime,
) -> dict[str, Any]:
    """Build the canonical full row for an INSERT mutation.

    Managed timestamp columns are pinned to ``effective_at`` so the SQL diff and
    the executed database row are byte-identical and reproducible.
    """
    table = mutation.table
    row: dict[str, Any] = {
        column: mutation.key[column] for column in ERP_TABLE_KEY_COLUMNS[table]
    }
    timestamp = _ensure_utc(effective_at)
    for column in _INSERT_COLUMNS[table]:
        if column in mutation.values:
            raw: Any = mutation.values[column]
        elif column in _INSERT_DEFAULTS[table]:
            raw = _INSERT_DEFAULTS[table][column]
        else:
            raise ValueError(f"{table}.{column} is required for INSERT")
        row[column] = _normalize_value(table, column, raw)
    for column in _MANAGED_TIMESTAMP_COLUMNS[table]:
        row[column] = timestamp
    return row


def build_update_values(
    mutation: ErpMutation,
    effective_at: datetime,
) -> dict[str, Any]:
    """Build the validated column change map for an UPDATE mutation."""
    table = mutation.table
    changes: dict[str, Any] = {}
    for column, raw in mutation.values.items():
        changes[column] = _normalize_value(table, column, raw)
    changes["updated_at"] = _ensure_utc(effective_at)
    return changes


def _format_sql_literal(value: Any) -> str:
    """Render a canonical Python value as a deterministic SQL literal."""
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, datetime):
        return "'" + _ensure_utc(value).isoformat() + "'"
    if isinstance(value, (int, float)):
        return str(value)
    text = str(value).replace("'", "''")
    return f"'{text}'"


def render_row_sql(table: str, row: Mapping[str, Any]) -> str:
    """Render one full row as a canonical single-line SQL INSERT statement."""
    columns = ERP_TABLE_COLUMNS[table]
    column_list = ", ".join(columns)
    values = ", ".join(_format_sql_literal(row[column]) for column in columns)
    # Display-only canonical SQL for the unified diff; identifiers come from
    # the ERP_TABLE_COLUMNS whitelist and literals are individually escaped.
    return f"INSERT INTO {table} ({column_list}) VALUES ({values});"  # noqa: S608


def _normalize_db_row(table: str, raw: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize a row fetched from PostgreSQL to canonical Python values."""
    row: dict[str, Any] = {}
    for column in ERP_TABLE_COLUMNS[table]:
        value = raw.get(column)
        if column in _NUMERIC_COLUMNS:
            if value is None:
                raise DryRunDiffError(f"{table}.{column} unexpectedly NULL")
            row[column] = Decimal(str(value)).quantize(
                _NUMERIC_QUANTUM, rounding=ROUND_HALF_UP
            )
        elif column in _TIMESTAMP_COLUMNS:
            row[column] = (
                None
                if value is None
                else _parse_timestamp(value, column=f"{table}.{column}")
            )
        else:
            row[column] = value
    return row


def read_current_erp_rows(
    connection: psycopg.Connection[Any],
    mutations: Sequence[ErpMutation],
) -> dict[str, dict[TableKey, dict[str, Any]]]:
    """Read only the ERP rows touched by ``mutations`` (SELECT-only, no writes)."""
    grouped: dict[str, dict[TableKey, dict[str, str]]] = {}
    for mutation in mutations:
        table_keys = grouped.setdefault(mutation.table, {})
        table_keys[canonical_key(mutation.table, mutation.key)] = dict(mutation.key)

    state: dict[str, dict[TableKey, dict[str, Any]]] = {}
    with connection.cursor() as cursor:
        for table in ERP_TABLES:
            key_rows = grouped.get(table)
            if not key_rows:
                state[table] = {}
                continue
            key_columns = ERP_TABLE_KEY_COLUMNS[table]
            columns = ERP_TABLE_COLUMNS[table]
            ordered_keys = sorted(key_rows)
            params: list[str] = []
            if len(key_columns) == 1:
                placeholders = sql.SQL(", ").join(
                    sql.Placeholder() for _ in ordered_keys
                )
                where_clause = sql.SQL("{} IN ({})").format(
                    sql.Identifier(key_columns[0]), placeholders
                )
                params = [key[0] for key in ordered_keys]
            else:
                row_templates = sql.SQL(", ").join(
                    sql.SQL("({})").format(
                        sql.SQL(", ").join(sql.Placeholder() for _ in key_columns)
                    )
                    for _ in ordered_keys
                )
                where_clause = sql.SQL("({}) IN ({})").format(
                    sql.SQL(", ").join(
                        sql.Identifier(column) for column in key_columns
                    ),
                    row_templates,
                )
                params = [value for key in ordered_keys for value in key]
            query = sql.SQL("SELECT {} FROM {} WHERE {}").format(
                sql.SQL(", ").join(sql.Identifier(column) for column in columns),
                _qualified_table(table),
                where_clause,
            )
            cursor.execute(query, params)
            table_state: dict[TableKey, dict[str, Any]] = {}
            for record in cursor.fetchall():
                raw = dict(zip(columns, record, strict=True))
                normalized = _normalize_db_row(table, raw)
                table_key = tuple(str(normalized[column]) for column in key_columns)
                table_state[table_key] = normalized
            state[table] = table_state
    return state


def _render_sql_diff(
    mutations: Sequence[ErpMutation],
    current_rows: CurrentRows,
    effective_at: datetime,
) -> str:
    """Render the canonical unified SQL diff for all table mutations."""
    sections: list[str] = []
    for table in ERP_TABLES:
        table_mutations = sorted(
            (mutation for mutation in mutations if mutation.table == table),
            key=lambda item: canonical_key(table, item.key),
        )
        if not table_mutations:
            continue
        table_state = current_rows.get(table, {})
        before_lines: list[str] = []
        after_lines: list[str] = []
        for mutation in table_mutations:
            table_key = canonical_key(table, mutation.key)
            old_row = table_state.get(table_key)
            if mutation.operation == "INSERT":
                if old_row is not None:
                    raise DryRunDiffError(
                        f"INSERT target already exists: {table} {table_key}"
                    )
                new_row = build_insert_row(mutation, effective_at)
                after_lines.append(render_row_sql(table, new_row))
            elif mutation.operation == "UPDATE":
                if old_row is None:
                    raise DryRunDiffError(
                        f"UPDATE target not found: {table} {table_key}"
                    )
                changes = build_update_values(mutation, effective_at)
                new_row = {**old_row, **changes}
                before_lines.append(render_row_sql(table, old_row))
                after_lines.append(render_row_sql(table, new_row))
            else:
                if old_row is None:
                    raise DryRunDiffError(
                        f"DELETE target not found: {table} {table_key}"
                    )
                before_lines.append(render_row_sql(table, old_row))
        diff_lines = list(
            difflib.unified_diff(
                before_lines,
                after_lines,
                fromfile=f"a/{table}",
                tofile=f"b/{table}",
                lineterm="",
            )
        )
        header = f"diff --git a/{table} b/{table}"
        sections.append("\n".join([header, *diff_lines]))
    if not sections:
        return ""
    return "\n".join(sections) + "\n"


def load_default_telemetry_proofs(
    snapshot_dir: Path = _DEFAULT_SNAPSHOT_DIR,
) -> tuple[TelemetryProof, ...]:
    """Load SHA-256 provenance proofs for DGT and Open-Meteo snapshots."""
    _raw_xml, dgt_manifest = load_raw_snapshot(snapshot_dir)
    dgt_proof = TelemetryProof(
        feed=dgt_manifest.feed,
        filename=dgt_manifest.filename,
        sha256=dgt_manifest.sha256,
        bytes=dgt_manifest.bytes,
        source_url=dgt_manifest.source_url,
        fetched_at=dgt_manifest.fetched_at,
        publication_time=dgt_manifest.publication_time,
    )
    _envelope, weather_entry = load_snapshot(
        snapshot_dir=snapshot_dir,
        feed=OPEN_METEO_FEED_NAME,
        filename=OPEN_METEO_SNAPSHOT_FILENAME,
    )
    weather_proof = TelemetryProof(
        feed=OPEN_METEO_FEED_NAME,
        filename=weather_entry.filename,
        sha256=weather_entry.sha256,
        bytes=weather_entry.bytes,
        source_url=weather_entry.source_url,
        fetched_at=weather_entry.fetched_at,
    )
    return (dgt_proof, weather_proof)


def _ordered_telemetry_proofs(
    proofs: Sequence[TelemetryProof],
) -> tuple[TelemetryProof, ...]:
    """Require both DGT and Open-Meteo proofs and return deterministic order."""
    by_feed = {proof.feed: proof for proof in proofs}
    missing = [feed for feed in REQUIRED_TELEMETRY_FEEDS if feed not in by_feed]
    if missing:
        raise ValueError(f"Legal packet requires telemetry proofs for {missing}")
    ordered = [by_feed[feed] for feed in REQUIRED_TELEMETRY_FEEDS]
    extra_feeds = sorted(
        feed for feed in by_feed if feed not in REQUIRED_TELEMETRY_FEEDS
    )
    ordered.extend(by_feed[feed] for feed in extra_feeds)
    return tuple(ordered)


def resolve_telemetry_proofs(
    request: DryRunRequest,
    *,
    snapshot_dir: Path = _DEFAULT_SNAPSHOT_DIR,
) -> tuple[TelemetryProof, ...]:
    """Resolve request-supplied proofs or load verified default snapshots."""
    if request.legal_notice.telemetry_proofs:
        return _ordered_telemetry_proofs(request.legal_notice.telemetry_proofs)
    return _ordered_telemetry_proofs(load_default_telemetry_proofs(snapshot_dir))


def _format_bbox(bbox: tuple[float, float, float, float]) -> str:
    """Format a normalized bbox with stable six-decimal precision."""
    return "[" + ", ".join(f"{value:.6f}" for value in bbox) + "]"


def _default_declaration(notice_type: LegalNoticeType, entity_id: str) -> str:
    """Return the deterministic statutory declaration for a notice type."""
    if notice_type == "INVOKE_FORCE_MAJEURE":
        return (
            "Pursuant to the Force Majeure clause cited above, the undersigned "
            f"notifies {entity_id} that the qualifying event is invoked with "
            "the attached SHA-256 telemetry proof and requests immediate "
            "suspension of the affected contractual penalties."
        )
    return (
        "Pursuant to the waiver clause cited above, the undersigned invokes "
        f"the contractual waiver for {entity_id} under the stated fee and "
        "requests operational release of the affected rail minimum-lot "
        "constraint."
    )


def render_legal_notice_text(
    *,
    request: DryRunRequest,
    notice_id: str,
    proofs: Sequence[TelemetryProof],
    declaration: str,
) -> str:
    """Render the deterministic plain-text legal dispatch packet."""
    notice = request.legal_notice
    lines: list[str] = [
        "AUTO-DRAFTED LEGAL DISPATCH PACKET",
        f"Notice ID: {notice_id}",
        f"Notice Type: {notice.notice_type}",
        f"Incident: {request.incident_id}",
        f"Thread: {request.thread_id}",
        f"Branch: {request.branch_id}",
        f"Plan: {request.plan_id}",
        f"Issued At: {request.effective_at.isoformat()}",
        "",
        f"To: {notice.counterparty}",
        f"Entity: {notice.entity_id}",
        f"Subject: {notice.subject}",
        f"Unlock Move: {notice.unlock_id or 'N/A'}",
        "",
        "LEGAL BASIS AND VERBATIM CITATIONS",
    ]
    for index, citation in enumerate(notice.citations, start=1):
        section = f" | {citation.section_title}" if citation.section_title else ""
        lines.append(
            f"{index}. {citation.pdf_id} | {citation.doc_type} | "
            f"{citation.entity_id} | page {citation.page_number} | "
            f"Clause {citation.clause_id}{section} | "
            f"bbox {_format_bbox(citation.bbox_json)}"
        )
        lines.append(f'   "{citation.verbatim_quote}"')
    lines.append("")
    lines.append("TELEMETRY PROOF (SHA-256 OF RAW PAYLOAD)")
    for proof in proofs:
        publication = (
            proof.publication_time.isoformat()
            if proof.publication_time is not None
            else "N/A"
        )
        lines.append(
            f"- {proof.feed} | {proof.filename} | sha256={proof.sha256} | "
            f"bytes={proof.bytes} | fetched_at={proof.fetched_at.isoformat()} "
            f"| publication_time={publication} | source={proof.source_url}"
        )
    lines.extend(
        [
            "",
            "FINANCIAL TERMS",
            f"Fee: EUR {notice.fee_eur:,.2f}",
        ]
    )
    if notice.gross_savings_eur is not None:
        lines.append(f"Gross Savings: EUR {notice.gross_savings_eur:,.2f}")
    if notice.net_roi_eur is not None:
        lines.append(f"Net ROI: EUR {notice.net_roi_eur:,.2f}")
    lines.extend(["", "DECLARATION", declaration, ""])
    return "\n".join(lines)


def _render_legal_packet(
    request: DryRunRequest,
    proofs: Sequence[TelemetryProof],
) -> LegalNoticePacket:
    """Build and hash the legal notice packet."""
    notice = request.legal_notice
    notice_id = (
        f"LEGAL-{request.incident_id}-{request.branch_id}-"
        f"{request.plan_id}-{notice.notice_type}"
    )
    declaration = (
        notice.declaration.strip()
        if notice.declaration.strip()
        else _default_declaration(notice.notice_type, notice.entity_id)
    )
    notice_text = render_legal_notice_text(
        request=request,
        notice_id=notice_id,
        proofs=proofs,
        declaration=declaration,
    )
    return LegalNoticePacket(
        notice_id=notice_id,
        notice_type=notice.notice_type,
        incident_id=request.incident_id,
        thread_id=request.thread_id,
        branch_id=request.branch_id,
        plan_id=request.plan_id,
        issued_at=request.effective_at,
        entity_id=notice.entity_id,
        counterparty=notice.counterparty,
        subject=notice.subject,
        unlock_id=notice.unlock_id,
        citations=notice.citations,
        telemetry_proofs=tuple(proofs),
        fee_eur=notice.fee_eur,
        gross_savings_eur=notice.gross_savings_eur,
        net_roi_eur=notice.net_roi_eur,
        declaration=declaration,
        notice_text=notice_text,
        legal_notice_sha256=sha256_text(notice_text),
    )


def build_dry_run_diff(
    request: DryRunRequest,
    current_rows: CurrentRows,
    *,
    telemetry_proofs: Sequence[TelemetryProof],
) -> DryRunDiffResult:
    """Build the SQL diff and legal packet in parallel without touching the DB.

    ``current_rows`` is the read-only snapshot returned by
    :func:`read_current_erp_rows` for every table/key in the mutation plan.
    """
    proofs = _ordered_telemetry_proofs(telemetry_proofs)
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="dry-run-diff") as pool:
        sql_future = pool.submit(
            _render_sql_diff,
            request.mutations,
            current_rows,
            request.effective_at,
        )
        legal_future = pool.submit(_render_legal_packet, request, proofs)
        sql_diff = sql_future.result()
        legal_packet = legal_future.result()

    diff_sha256 = sha256_text(sql_diff)
    selected_plan = request.selected_plan or request.plan_id
    key = resolve_idempotency_key(
        incident_id=request.incident_id,
        branch_id=request.branch_id,
        plan_id=request.plan_id,
        override=request.idempotency_key,
    )
    affected_tables = tuple(
        table
        for table in ERP_TABLES
        if any(mutation.table == table for mutation in request.mutations)
    )
    return DryRunDiffResult(
        incident_id=request.incident_id,
        thread_id=request.thread_id,
        branch_id=request.branch_id,
        plan_id=request.plan_id,
        selected_plan=selected_plan,
        idempotency_key=key,
        effective_at=request.effective_at,
        sql_diff=sql_diff,
        diff_sha256=diff_sha256,
        legal_packet=legal_packet,
        legal_notice_sha256=legal_packet.legal_notice_sha256,
        rows_affected=len(request.mutations),
        affected_tables=affected_tables,
        mutation_count=len(request.mutations),
        mutations=request.mutations,
    )


def run_dry_run_diff(
    request: DryRunRequest,
    *,
    connection: psycopg.Connection[Any] | None = None,
    database_url: str | None = None,
    snapshot_dir: Path = _DEFAULT_SNAPSHOT_DIR,
) -> DryRunDiffResult:
    """Read ERP state and produce the dry-run diff + legal package.

    Only ``SELECT`` queries run against PostgreSQL. When no connection is
    supplied the owned connection is explicitly rolled back before returning,
    guaranteeing zero side effects on ``erp.*`` and the execution ledger.

    Args:
        request: Validated mutation plan and legal notice inputs.
        connection: Optional caller-owned connection (never committed here).
        database_url: Optional PostgreSQL URL override for owned connections.
        snapshot_dir: Snapshot directory used for default telemetry proofs.

    Returns:
        Deterministic :class:`DryRunDiffResult` with both SHA-256 digests.
    """
    proofs = resolve_telemetry_proofs(request, snapshot_dir=snapshot_dir)
    if connection is not None:
        current_rows = read_current_erp_rows(connection, request.mutations)
        return build_dry_run_diff(request, current_rows, telemetry_proofs=proofs)

    resolved_url = database_url if database_url is not None else Settings().database_url
    with connect(resolved_url) as owned_conn:
        try:
            current_rows = read_current_erp_rows(owned_conn, request.mutations)
        finally:
            owned_conn.rollback()
    logger.debug(
        "Computed dry-run diff for %s (%d mutation(s))",
        request.incident_id,
        len(request.mutations),
    )
    return build_dry_run_diff(request, current_rows, telemetry_proofs=proofs)


def dry_run_diff_node(
    request: DryRunRequest,
    *,
    connection: psycopg.Connection[Any] | None = None,
    database_url: str | None = None,
    snapshot_dir: Path = _DEFAULT_SNAPSHOT_DIR,
) -> DryRunDiffResult:
    """LangGraph-facing alias for :func:`run_dry_run_diff`."""
    return run_dry_run_diff(
        request,
        connection=connection,
        database_url=database_url,
        snapshot_dir=snapshot_dir,
    )
