"""Lakehouse health reader: Delta Time Travel, feed freshness and quarantine impact.

Exposes deterministic views over the Medallion lakehouse:

* ``DeltaHealthReport``: real ``_delta_log`` versions (``v0 -> v1 -> v2``) and
  row-level diffs for every Bronze table, including in-place key changes.
* ``FeedFreshnessReport``: per-feed provenance, SHA-256 manifest verification,
  degradation flags and freshness lag for the five Iberian public feeds.
* ``QuarantineImpactReport``: evidence that every injected corrupt row and
  malformed DGT XML record reached ``silver.quarantine_records`` and the
  counterfactual phantom shortfall / prevented misallocation it avoided.
"""

from __future__ import annotations

import argparse
import itertools
import json
import logging
import math
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import duckdb
from pydantic import BaseModel, ConfigDict

from control_tower.config import Settings
from control_tower.external.dgt_datex2 import DgtFeedError, load_raw_snapshot
from control_tower.external.errors import SnapshotIntegrityError, SnapshotNotFoundError
from control_tower.external.snapshots import DEFAULT_SNAPSHOT_DIR, verify_all_snapshots
from control_tower.lakehouse.delta_io import (
    delta_log_versions,
    diff_tables,
    read_table_version,
)
from control_tower.lakehouse.dirty_injector import (
    BRONZE_TABLES,
    canonical_schema_faults,
)
from control_tower.synthetic.generator import SyntheticDataset, generate_dataset

logger = logging.getLogger(__name__)

DEFAULT_WAREHOUSE_PATH = Path("data/control_tower.duckdb")

FEED_TABLES: tuple[tuple[str, str], ...] = (
    ("miteco_fuel_prices", "external_fuel_prices_raw"),
    ("open_meteo_weather", "external_weather_raw"),
    ("osrm_routes", "external_osrm_routes_raw"),
    ("dgt_datex2", "external_dgt_incidents_raw"),
    ("ree_redata_grid", "external_grid_carbon_raw"),
)

DEFAULT_KEY_COLUMNS: Mapping[str, tuple[str, ...]] = {
    "erp_orders_raw": ("order_id",),
    "erp_inventory_raw": ("node_id", "sku_id"),
    "erp_shipments_raw": ("shipment_id",),
    "telemetry_events_raw": ("event_id",),
    "contracts_manifest_raw": ("pdf_id",),
    "external_fuel_prices_raw": ("province_id", "product_id"),
    "external_weather_raw": ("node_id",),
    "external_osrm_routes_raw": ("route_id",),
    "external_dgt_incidents_raw": ("record_pk",),
    "external_grid_carbon_raw": ("timestamp_utc",),
}

FeedStatus = Literal["ok", "stale", "degraded", "unverified", "missing"]


class _FrozenModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class TableDiffSummary(_FrozenModel):
    """Compact row-level diff between two Delta versions of one table."""

    table_name: str
    rows_before: int
    rows_after: int
    added_rows: int
    removed_rows: int
    changed_keys: tuple[str, ...] = ()
    added_samples: tuple[dict[str, Any], ...] = ()
    removed_samples: tuple[dict[str, Any], ...] = ()


class DeltaTransitionReport(_FrozenModel):
    """Summary of one version transition (for example ``v1 -> v2``)."""

    from_version: int
    to_version: int
    tables: tuple[TableDiffSummary, ...]
    added_rows_total: int
    removed_rows_total: int
    changed_tables: tuple[str, ...]


class DeltaTableState(_FrozenModel):
    """Delta ``_delta_log`` state for one Bronze table."""

    table_name: str
    versions: tuple[int, ...]
    log_files: tuple[str, ...]
    row_counts: dict[int, int]


class DeltaHealthReport(_FrozenModel):
    """Delta ``_delta_log`` Time-Travel health for all Bronze tables."""

    bronze_dir: str
    expected_versions: tuple[int, ...]
    latest_version: int | None
    tables: tuple[DeltaTableState, ...]
    transitions: tuple[DeltaTransitionReport, ...]
    healthy: bool


class FeedFreshness(_FrozenModel):
    """Freshness and provenance health for one external Iberian feed."""

    feed: str
    table: str
    row_count: int
    mode: str | None
    requested_mode: str | None
    degraded: bool
    degraded_row_count: int
    snapshot_sha256: tuple[str, ...]
    expected_snapshot_sha256: str | None
    snapshot_sha256_verified: bool
    source_url: str | None
    latest_fetched_at: datetime | None
    age_hours: float | None
    max_age_hours: float
    status: FeedStatus
    healthy: bool


class FeedFreshnessReport(_FrozenModel):
    """Freshness report covering all five external Iberian feeds."""

    reference_time: datetime
    max_age_hours: float
    feeds: tuple[FeedFreshness, ...]
    healthy: bool


class QuarantineImpactReport(_FrozenModel):
    """Counterfactual impact prevented by Silver quarantine of corrupt rows."""

    available: bool
    total_quarantine_records: int
    injected_expected_records: int
    injected_quarantined_records: int
    injected_corrupt_expected: int
    injected_corrupt_quarantined: int
    malformed_xml_expected: int
    malformed_xml_quarantined: int
    injected_missing_records: tuple[str, ...]
    extra_quarantine_records: int
    coverage_pct: float
    rejection_rule_counts: dict[str, int]
    source_table_counts: dict[str, int]
    phantom_shortfall_tonnes: float
    corrupt_negative_stock_value_t: float | None
    clean_inventory_quantity_t: float | None
    would_trigger_phantom_infeasible: bool
    prevented_misallocation_eur: float
    healthy: bool


class QuarantineRecordRow(_FrozenModel):
    """One row from ``silver.quarantine_records`` for forensic inspection."""

    quarantine_id: str
    source_table: str
    record_pk: str
    rejection_rule: str
    raw_payload_json: str
    detected_at: datetime | None = None


class QuarantineRecordsReport(_FrozenModel):
    """Filtered slice of ``silver.quarantine_records`` with totals."""

    available: bool
    total_count: int
    filtered_count: int
    returned_count: int
    source_table_counts: dict[str, int]
    rejection_rule_counts: dict[str, int]
    records: tuple[QuarantineRecordRow, ...]


class MedallionTableSummary(_FrozenModel):
    """Row-count summary for one table in a Medallion layer."""

    schema_name: Literal["bronze", "silver", "gold"]
    table_name: str
    row_count: int
    latest_version: int | None = None
    log_file: str | None = None


class MedallionLayerSummary(_FrozenModel):
    """Aggregated table and row counts for Bronze, Silver or Gold."""

    layer: Literal["bronze", "silver", "gold"]
    engine: str
    available: bool
    table_count: int
    total_rows: int
    tables: tuple[MedallionTableSummary, ...]


class MedallionFlowReport(_FrozenModel):
    """Real Medallion Bronze -> Silver -> Gold layer flow and table counts."""

    available: bool
    bronze_dir: str
    warehouse_path: str
    delta_versions: tuple[int, ...]
    latest_delta_version: int | None
    layers: tuple[MedallionLayerSummary, ...]


class LakehouseHealthReport(_FrozenModel):
    """Top-level lakehouse health artifact consumed by CLI, tests and the API."""

    healthy: bool
    delta: DeltaHealthReport
    feeds: FeedFreshnessReport
    quarantine: QuarantineImpactReport


def _json_value(value: Any) -> Any:
    """Normalize Arrow/Python values to deterministic JSON-safe values."""
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, (list, tuple)):
        return [_json_value(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _json_value(item) for key, item in value.items()}
    return value


def _trim_row(
    row: Mapping[str, Any], *, max_string_length: int = 160
) -> dict[str, Any]:
    """Trim long text fields in a sample row so reports stay compact."""
    trimmed: dict[str, Any] = {}
    for key, value in row.items():
        normalized = _json_value(value)
        if isinstance(normalized, str) and len(normalized) > max_string_length:
            normalized = normalized[:max_string_length] + "..."
        trimmed[str(key)] = normalized
    return trimmed


def build_delta_health_report(
    bronze_dir: Path,
    *,
    tables: Sequence[str] = BRONZE_TABLES,
    versions: Sequence[int] = (0, 1, 2),
    key_columns: Mapping[str, Sequence[str]] = DEFAULT_KEY_COLUMNS,
    max_samples: int = 3,
) -> DeltaHealthReport:
    """Inspect ``_delta_log`` versions and compute ``v0..v2`` row diffs."""
    expected_versions = tuple(versions)
    states: list[DeltaTableState] = []
    per_transition: dict[tuple[int, int], list[TableDiffSummary]] = {
        (left, right): [] for left, right in itertools.pairwise(expected_versions)
    }
    healthy = True
    latest_versions: list[int] = []

    for table_name in tables:
        table_path = bronze_dir / table_name
        present_versions = delta_log_versions(table_path)
        if not present_versions:
            healthy = False
            states.append(
                DeltaTableState(
                    table_name=table_name,
                    versions=(),
                    log_files=(),
                    row_counts={},
                )
            )
            continue
        if tuple(expected_versions) and not set(expected_versions) <= set(
            present_versions
        ):
            healthy = False
        latest_versions.append(present_versions[-1])
        snapshot_tables = {
            version: read_table_version(table_path, version=version)
            for version in present_versions
        }
        row_counts = {
            version: snapshot_tables[version].num_rows for version in present_versions
        }
        states.append(
            DeltaTableState(
                table_name=table_name,
                versions=present_versions,
                log_files=tuple(f"{version:020d}.json" for version in present_versions),
                row_counts=row_counts,
            )
        )
        table_keys = tuple(key_columns.get(table_name, ()))
        for left, right in per_transition:
            if left not in present_versions or right not in present_versions:
                continue
            diff = diff_tables(
                table_name,
                snapshot_tables[left],
                snapshot_tables[right],
                from_version=left,
                to_version=right,
                key_columns=table_keys,
            )
            per_transition[(left, right)].append(
                TableDiffSummary(
                    table_name=table_name,
                    rows_before=diff.rows_before,
                    rows_after=diff.rows_after,
                    added_rows=len(diff.added_rows),
                    removed_rows=len(diff.removed_rows),
                    changed_keys=diff.changed_keys,
                    added_samples=tuple(
                        _trim_row(row) for row in diff.added_rows[:max_samples]
                    ),
                    removed_samples=tuple(
                        _trim_row(row) for row in diff.removed_rows[:max_samples]
                    ),
                )
            )

    transitions = tuple(
        DeltaTransitionReport(
            from_version=left,
            to_version=right,
            tables=tuple(summaries),
            added_rows_total=sum(item.added_rows for item in summaries),
            removed_rows_total=sum(item.removed_rows for item in summaries),
            changed_tables=tuple(
                item.table_name
                for item in summaries
                if item.added_rows or item.removed_rows or item.changed_keys
            ),
        )
        for (left, right), summaries in per_transition.items()
    )
    latest_version = max(latest_versions) if latest_versions else None
    if expected_versions and latest_version != expected_versions[-1]:
        healthy = False
    return DeltaHealthReport(
        bronze_dir=str(bronze_dir),
        expected_versions=expected_versions,
        latest_version=latest_version,
        tables=tuple(states),
        transitions=transitions,
        healthy=healthy,
    )


def _column_values(table: Any, column: str) -> list[Any]:
    """Return Python values for a column or an empty list when absent."""
    if column not in table.column_names:
        return []
    values: list[Any] = table.column(column).to_pylist()
    return values


def _expected_snapshot_hashes(snapshot_dir: Path) -> dict[str, str]:
    """Return verified ``feed -> SHA-256`` digests from committed snapshots."""
    hashes: dict[str, str] = {}
    try:
        for entry in verify_all_snapshots(snapshot_dir):
            hashes[entry.feed] = entry.sha256
    except (SnapshotIntegrityError, SnapshotNotFoundError) as exc:
        logger.warning("Snapshot manifest verification failed: %s", exc)
    try:
        _raw_xml, dgt_manifest = load_raw_snapshot(snapshot_dir)
        hashes[dgt_manifest.feed] = dgt_manifest.sha256
    except DgtFeedError as exc:
        logger.warning("DGT snapshot verification failed: %s", exc)
    return hashes


def build_feed_freshness_report(
    bronze_dir: Path,
    *,
    snapshot_dir: Path = DEFAULT_SNAPSHOT_DIR,
    reference_time: datetime | None = None,
    max_age_hours: float = 48.0,
) -> FeedFreshnessReport:
    """Compute provenance verification and freshness for the five feeds.

    When ``reference_time`` is omitted the newest ``fetched_at`` across feeds
    is used so snapshot-mode reports stay deterministic; callers serving a live
    UI can pass ``datetime.now(tz=UTC)`` for wall-clock age.
    """
    expected_hashes = _expected_snapshot_hashes(snapshot_dir)
    pending: list[dict[str, Any]] = []

    for feed, table_name in FEED_TABLES:
        table_path = bronze_dir / table_name
        present_versions = delta_log_versions(table_path)
        if not present_versions:
            pending.append(
                {
                    "feed": feed,
                    "table": table_name,
                    "row_count": 0,
                    "mode": None,
                    "requested_mode": None,
                    "degraded": False,
                    "degraded_row_count": 0,
                    "snapshot_sha256": (),
                    "expected_snapshot_sha256": expected_hashes.get(feed),
                    "snapshot_sha256_verified": False,
                    "source_url": None,
                    "latest_fetched_at": None,
                    "data_present": False,
                }
            )
            continue
        table = read_table_version(table_path, version=present_versions[-1])
        row_count = table.num_rows
        fetched_values = [
            value
            for value in _column_values(table, "fetched_at")
            if isinstance(value, datetime)
        ]
        latest_fetched_at = max(fetched_values) if fetched_values else None
        observed_shas = tuple(
            sorted(
                {
                    str(value)
                    for value in _column_values(table, "snapshot_sha256")
                    if value
                }
            )
        )
        expected_sha = expected_hashes.get(feed)
        verified = (
            row_count > 0
            and expected_sha is not None
            and observed_shas == (expected_sha,)
        )
        mode_values = tuple(
            sorted(
                {str(value) for value in _column_values(table, "fetch_mode") if value}
            )
        )
        requested_values = tuple(
            sorted(
                {
                    str(value)
                    for value in _column_values(table, "requested_mode")
                    if value
                }
            )
        )
        degraded_count = sum(
            1 for value in _column_values(table, "degraded") if value is True
        )
        source_urls = [
            str(value)
            for value in _column_values(table, "source_url")
            if isinstance(value, str) and value
        ]
        pending.append(
            {
                "feed": feed,
                "table": table_name,
                "row_count": row_count,
                "mode": mode_values[0]
                if len(mode_values) == 1
                else ("mixed" if mode_values else None),
                "requested_mode": requested_values[0]
                if len(requested_values) == 1
                else ("mixed" if requested_values else None),
                "degraded": degraded_count > 0,
                "degraded_row_count": degraded_count,
                "snapshot_sha256": observed_shas,
                "expected_snapshot_sha256": expected_sha,
                "snapshot_sha256_verified": verified,
                "source_url": source_urls[0] if source_urls else None,
                "latest_fetched_at": latest_fetched_at,
                "data_present": row_count > 0 and latest_fetched_at is not None,
            }
        )

    known_times = [
        item["latest_fetched_at"]
        for item in pending
        if isinstance(item["latest_fetched_at"], datetime)
    ]
    resolved_reference = (
        reference_time
        if reference_time is not None
        else (max(known_times) if known_times else datetime.now(tz=UTC))
    )
    feeds: list[FeedFreshness] = []
    for item in pending:
        latest = item["latest_fetched_at"]
        age_hours: float | None = None
        if isinstance(latest, datetime):
            age_hours = max(
                0.0, round((resolved_reference - latest).total_seconds() / 3600.0, 4)
            )
        if not item["data_present"] or age_hours is None:
            status: FeedStatus = "missing"
        elif not item["snapshot_sha256_verified"]:
            status = "unverified"
        elif item["degraded"]:
            status = "degraded"
        elif age_hours > max_age_hours:
            status = "stale"
        else:
            status = "ok"
        feeds.append(
            FeedFreshness(
                feed=str(item["feed"]),
                table=str(item["table"]),
                row_count=int(item["row_count"]),
                mode=item["mode"],
                requested_mode=item["requested_mode"],
                degraded=bool(item["degraded"]),
                degraded_row_count=int(item["degraded_row_count"]),
                snapshot_sha256=tuple(item["snapshot_sha256"]),
                expected_snapshot_sha256=item["expected_snapshot_sha256"],
                snapshot_sha256_verified=bool(item["snapshot_sha256_verified"]),
                source_url=item["source_url"],
                latest_fetched_at=latest,
                age_hours=age_hours,
                max_age_hours=max_age_hours,
                status=status,
                healthy=status in {"ok", "degraded"},
            )
        )
    return FeedFreshnessReport(
        reference_time=resolved_reference,
        max_age_hours=max_age_hours,
        feeds=tuple(feeds),
        healthy=all(feed.healthy for feed in feeds),
    )


def _clean_inventory_quantity(bronze_dir: Path, record_pk: str) -> float | None:
    """Return the clean ``v1`` inventory quantity for a ``node:sku`` PK."""
    if ":" not in record_pk:
        return None
    node_id, sku_id = record_pk.split(":", 1)
    table_path = bronze_dir / "erp_inventory_raw"
    present_versions = delta_log_versions(table_path)
    if 1 not in present_versions:
        return None
    rows = read_table_version(table_path, version=1).to_pylist()
    for row in rows:
        if row.get("node_id") == node_id and row.get("sku_id") == sku_id:
            value = row.get("quantity_t")
            if isinstance(value, (int, float)):
                return float(value)
    return None


def build_quarantine_impact_report(
    warehouse_path: Path,
    *,
    dataset: SyntheticDataset | None = None,
    bronze_dir: Path | None = None,
) -> QuarantineImpactReport:
    """Validate Silver quarantine coverage and compute counterfactual impact."""
    resolved_dataset = dataset if dataset is not None else generate_dataset()
    faults = canonical_schema_faults(resolved_dataset)
    impact = faults.counterfactual_impact
    corrupt_expected = tuple(
        (spec.source_table, spec.record_pk, spec.rejection_rule)
        for spec in faults.corrupt_records
    )
    malformed_expected = tuple(
        (spec.source_table, spec.record_pk, spec.rejection_rule)
        for spec in faults.malformed_dgt_xml_records
    )
    expected = corrupt_expected + malformed_expected
    expected_set = set(expected)

    base_fields: dict[str, Any] = {
        "available": False,
        "total_quarantine_records": 0,
        "injected_expected_records": len(expected),
        "injected_quarantined_records": 0,
        "injected_corrupt_expected": len(corrupt_expected),
        "injected_corrupt_quarantined": 0,
        "malformed_xml_expected": len(malformed_expected),
        "malformed_xml_quarantined": 0,
        "injected_missing_records": tuple(
            f"{source_table}:{record_pk}:{rule}"
            for source_table, record_pk, rule in expected
        ),
        "extra_quarantine_records": 0,
        "coverage_pct": 0.0,
        "rejection_rule_counts": {},
        "source_table_counts": {},
        "phantom_shortfall_tonnes": 0.0,
        "corrupt_negative_stock_value_t": None,
        "clean_inventory_quantity_t": None,
        "would_trigger_phantom_infeasible": False,
        "prevented_misallocation_eur": impact.prevented_misallocation_eur,
        "healthy": False,
    }
    if not warehouse_path.exists():
        logger.warning(
            "Warehouse %s does not exist; quarantine report unavailable", warehouse_path
        )
        return QuarantineImpactReport(**base_fields)
    try:
        with duckdb.connect(str(warehouse_path), read_only=True) as conn:
            rows = conn.execute(
                "SELECT source_table, record_pk, rejection_rule, raw_payload_json "
                "FROM silver.quarantine_records"
            ).fetchall()
    except duckdb.Error as exc:
        logger.warning("Could not read silver.quarantine_records: %s", exc)
        return QuarantineImpactReport(**base_fields)

    found_triples = {(str(row[0]), str(row[1]), str(row[2])) for row in rows}
    missing = tuple(
        f"{source_table}:{record_pk}:{rule}"
        for source_table, record_pk, rule in expected
        if (source_table, record_pk, rule) not in found_triples
    )
    corrupt_found = sum(1 for triple in corrupt_expected if triple in found_triples)
    malformed_found = sum(1 for triple in malformed_expected if triple in found_triples)
    injected_found = corrupt_found + malformed_found
    extra_records = sum(
        1 for row in rows if (str(row[0]), str(row[1]), str(row[2])) not in expected_set
    )

    phantom_shortfall = 0.0
    negative_stock_value: float | None = None
    negative_stock_pk: str | None = None
    for _source_table, record_pk, rule, raw_payload in rows:
        if str(rule) != "negative_stock":
            continue
        try:
            payload = json.loads(str(raw_payload))
        except json.JSONDecodeError:
            continue
        if not isinstance(payload, dict):
            continue
        quantity = payload.get("quantity_t")
        if isinstance(quantity, (int, float)) and quantity < 0:
            negative_stock_value = float(quantity)
            negative_stock_pk = str(record_pk)
            phantom_shortfall += abs(float(quantity))

    clean_inventory = (
        _clean_inventory_quantity(bronze_dir, negative_stock_pk)
        if bronze_dir is not None and negative_stock_pk is not None
        else None
    )
    shortfall_matches = math.isclose(
        phantom_shortfall,
        impact.phantom_shortfall_tonnes,
        rel_tol=1e-9,
        abs_tol=1e-6,
    )
    coverage = round(injected_found / len(expected) * 100.0, 2) if expected else 100.0
    would_trigger = bool(
        negative_stock_value is not None
        and phantom_shortfall > 0.0
        and impact.would_trigger_phantom_infeasible
    )
    healthy = (
        bool(rows)
        and not missing
        and shortfall_matches
        and would_trigger
        and corrupt_found == len(corrupt_expected)
        and malformed_found == len(malformed_expected)
    )
    return QuarantineImpactReport(
        available=True,
        total_quarantine_records=len(rows),
        injected_expected_records=len(expected),
        injected_quarantined_records=injected_found,
        injected_corrupt_expected=len(corrupt_expected),
        injected_corrupt_quarantined=corrupt_found,
        malformed_xml_expected=len(malformed_expected),
        malformed_xml_quarantined=malformed_found,
        injected_missing_records=missing,
        extra_quarantine_records=extra_records,
        coverage_pct=coverage,
        rejection_rule_counts=dict(
            sorted(Counter(str(row[2]) for row in rows).items())
        ),
        source_table_counts=dict(sorted(Counter(str(row[0]) for row in rows).items())),
        phantom_shortfall_tonnes=round(phantom_shortfall, 3),
        corrupt_negative_stock_value_t=negative_stock_value,
        clean_inventory_quantity_t=clean_inventory,
        would_trigger_phantom_infeasible=would_trigger,
        prevented_misallocation_eur=impact.prevented_misallocation_eur,
        healthy=healthy,
    )


def read_quarantine_records(
    warehouse_path: Path,
    *,
    limit: int = 100,
    source_table: str | None = None,
    rejection_rule: str | None = None,
) -> QuarantineRecordsReport:
    """Read individual rows from ``silver.quarantine_records`` in DuckDB."""
    if not warehouse_path.exists():
        return QuarantineRecordsReport(
            available=False,
            total_count=0,
            filtered_count=0,
            returned_count=0,
            source_table_counts={},
            rejection_rule_counts={},
            records=(),
        )
    bounded_limit = max(1, min(int(limit), 500))
    source_filter = (
        source_table.strip()
        if source_table is not None and source_table.strip()
        else None
    )
    rule_filter = (
        rejection_rule.strip()
        if rejection_rule is not None and rejection_rule.strip()
        else None
    )

    try:
        with duckdb.connect(str(warehouse_path), read_only=True) as conn:
            total_row = conn.execute(
                "SELECT COUNT(*) FROM silver.quarantine_records"
            ).fetchone()
            total_count = int(total_row[0]) if total_row is not None else 0
            source_rows = conn.execute(
                "SELECT source_table, COUNT(*) FROM silver.quarantine_records "
                "GROUP BY source_table ORDER BY source_table"
            ).fetchall()
            rule_rows = conn.execute(
                "SELECT rejection_rule, COUNT(*) FROM silver.quarantine_records "
                "GROUP BY rejection_rule ORDER BY rejection_rule"
            ).fetchall()
            filtered_row = conn.execute(
                "SELECT COUNT(*) FROM silver.quarantine_records "
                "WHERE (? IS NULL OR source_table = ?) "
                "AND (? IS NULL OR rejection_rule = ?)",
                [source_filter, source_filter, rule_filter, rule_filter],
            ).fetchone()
            filtered_count = int(filtered_row[0]) if filtered_row is not None else 0
            rows = conn.execute(
                "SELECT quarantine_id, source_table, record_pk, rejection_rule, "
                "raw_payload_json, detected_at FROM silver.quarantine_records "
                "WHERE (? IS NULL OR source_table = ?) "
                "AND (? IS NULL OR rejection_rule = ?) "
                "ORDER BY detected_at DESC NULLS LAST, quarantine_id ASC LIMIT ?",
                [
                    source_filter,
                    source_filter,
                    rule_filter,
                    rule_filter,
                    bounded_limit,
                ],
            ).fetchall()
    except duckdb.Error as exc:
        logger.warning("Could not query silver.quarantine_records rows: %s", exc)
        return QuarantineRecordsReport(
            available=False,
            total_count=0,
            filtered_count=0,
            returned_count=0,
            source_table_counts={},
            rejection_rule_counts={},
            records=(),
        )

    records = tuple(
        QuarantineRecordRow(
            quarantine_id=str(row[0]),
            source_table=str(row[1]),
            record_pk=str(row[2]),
            rejection_rule=str(row[3]),
            raw_payload_json=str(row[4]),
            detected_at=row[5] if isinstance(row[5], datetime) else None,
        )
        for row in rows
    )
    return QuarantineRecordsReport(
        available=True,
        total_count=total_count,
        filtered_count=filtered_count,
        returned_count=len(records),
        source_table_counts={str(r[0]): int(r[1]) for r in source_rows},
        rejection_rule_counts={str(r[0]): int(r[1]) for r in rule_rows},
        records=records,
    )


def build_medallion_flow_report(
    bronze_dir: Path,
    warehouse_path: Path,
    *,
    tables: Sequence[str] = BRONZE_TABLES,
) -> MedallionFlowReport:
    """Summarize live Bronze Delta + Silver/Gold DuckDB layer table counts."""
    bronze_tables: list[MedallionTableSummary] = []
    all_versions: set[int] = set()
    for table_name in tables:
        table_path = bronze_dir / table_name
        present_versions = delta_log_versions(table_path)
        if not present_versions:
            continue
        all_versions.update(present_versions)
        latest = present_versions[-1]
        row_count = read_table_version(table_path, version=latest).num_rows
        bronze_tables.append(
            MedallionTableSummary(
                schema_name="bronze",
                table_name=table_name,
                row_count=int(row_count),
                latest_version=latest,
                log_file=f"{latest:020d}.json",
            )
        )
    bronze_layer = MedallionLayerSummary(
        layer="bronze",
        engine="Delta Lake (_delta_log)",
        available=bool(bronze_tables),
        table_count=len(bronze_tables),
        total_rows=sum(item.row_count for item in bronze_tables),
        tables=tuple(bronze_tables),
    )

    duck_tables: dict[Literal["silver", "gold"], list[MedallionTableSummary]] = {
        "silver": [],
        "gold": [],
    }
    duck_available = False
    if warehouse_path.exists():
        try:
            with duckdb.connect(str(warehouse_path), read_only=True) as conn:
                discovered = conn.execute(
                    "SELECT table_schema, table_name "
                    "FROM information_schema.tables "
                    "WHERE table_schema IN ('silver', 'gold') "
                    "ORDER BY table_schema, table_name"
                ).fetchall()
                for raw_schema, raw_name in discovered:
                    schema_str = str(raw_schema)
                    if schema_str not in ("silver", "gold"):
                        continue
                    schema_lit: Literal["silver", "gold"] = (
                        "silver" if schema_str == "silver" else "gold"
                    )
                    table_name = str(raw_name)
                    count_row = (
                        conn.table(f"{schema_lit}.{table_name}")
                        .aggregate("count(*)")
                        .fetchone()
                    )
                    row_count = int(count_row[0]) if count_row is not None else 0
                    duck_tables[schema_lit].append(
                        MedallionTableSummary(
                            schema_name=schema_lit,
                            table_name=table_name,
                            row_count=row_count,
                        )
                    )
            duck_available = True
        except duckdb.Error as exc:
            logger.warning("Could not inspect Silver/Gold DuckDB tables: %s", exc)

    silver_layer = MedallionLayerSummary(
        layer="silver",
        engine="dbt-duckdb (cleansed + quarantine)",
        available=duck_available and bool(duck_tables["silver"]),
        table_count=len(duck_tables["silver"]),
        total_rows=sum(item.row_count for item in duck_tables["silver"]),
        tables=tuple(duck_tables["silver"]),
    )
    gold_layer = MedallionLayerSummary(
        layer="gold",
        engine="dbt-duckdb (exposure + graph)",
        available=duck_available and bool(duck_tables["gold"]),
        table_count=len(duck_tables["gold"]),
        total_rows=sum(item.row_count for item in duck_tables["gold"]),
        tables=tuple(duck_tables["gold"]),
    )
    sorted_versions = tuple(sorted(all_versions))
    return MedallionFlowReport(
        available=bronze_layer.available
        or silver_layer.available
        or gold_layer.available,
        bronze_dir=str(bronze_dir),
        warehouse_path=str(warehouse_path),
        delta_versions=sorted_versions,
        latest_delta_version=sorted_versions[-1] if sorted_versions else None,
        layers=(bronze_layer, silver_layer, gold_layer),
    )


def build_lakehouse_health_report(
    settings: Settings | None = None,
    *,
    dataset: SyntheticDataset | None = None,
    snapshot_dir: Path = DEFAULT_SNAPSHOT_DIR,
    warehouse_path: Path | None = None,
    reference_time: datetime | None = None,
    max_age_hours: float = 48.0,
) -> LakehouseHealthReport:
    """Build the full lakehouse health report after a pipeline run."""
    resolved_settings = settings if settings is not None else Settings()
    resolved_dataset = dataset if dataset is not None else generate_dataset()
    resolved_warehouse = (
        warehouse_path
        if warehouse_path is not None
        else resolved_settings.delta_root.parent / "control_tower.duckdb"
    )
    delta = build_delta_health_report(resolved_settings.delta_bronze_dir)
    feeds = build_feed_freshness_report(
        resolved_settings.delta_bronze_dir,
        snapshot_dir=snapshot_dir,
        reference_time=reference_time,
        max_age_hours=max_age_hours,
    )
    quarantine = build_quarantine_impact_report(
        resolved_warehouse,
        dataset=resolved_dataset,
        bronze_dir=resolved_settings.delta_bronze_dir,
    )
    return LakehouseHealthReport(
        healthy=delta.healthy and feeds.healthy and quarantine.healthy,
        delta=delta,
        feeds=feeds,
        quarantine=quarantine,
    )


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point emitting the lakehouse health report as JSON."""
    parser = argparse.ArgumentParser(
        description="Inspect Delta v0..v2 diffs, feed freshness and quarantine impact."
    )
    parser.add_argument(
        "--delta-root",
        type=Path,
        default=None,
        help="Delta lake root (defaults to Settings.delta_root).",
    )
    parser.add_argument(
        "--snapshot-dir",
        type=Path,
        default=DEFAULT_SNAPSHOT_DIR,
        help="External feed snapshot directory.",
    )
    parser.add_argument(
        "--warehouse",
        type=Path,
        default=None,
        help="DuckDB Medallion warehouse path.",
    )
    parser.add_argument(
        "--max-age-hours",
        type=float,
        default=48.0,
        help="Freshness threshold per external feed.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Optional path to write the JSON health report.",
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    settings = Settings()
    if args.delta_root is not None:
        settings = settings.model_copy(update={"delta_root": args.delta_root})
    report = build_lakehouse_health_report(
        settings,
        snapshot_dir=args.snapshot_dir,
        warehouse_path=args.warehouse,
        max_age_hours=args.max_age_hours,
    )
    rendered = report.model_dump_json(indent=2)
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered + "\n", encoding="utf-8")
    sys.stdout.write(rendered + "\n")
    return 0 if report.healthy else 1


if __name__ == "__main__":
    raise SystemExit(main())
