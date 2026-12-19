"""End-to-end Medallion lakehouse pipeline orchestrator (F1-06).

``make pipeline`` runs the deterministic closed sequence:

1. Fetch the five zero-key Iberian external feeds (MITECO fuel prices,
   Open-Meteo weather/marine, OSRM routes, DGT DATEX II XML and REData grid
   carbon/price) in ``snapshot`` mode or ``live`` mode with SHA-256 snapshot
   fallback.
2. Build Bronze Delta tables with explicit ``v0 -> v1 -> v2`` commits.
3. Materialize Silver, Quarantine and Gold through ``dbt build`` (including all
   dbt contracts) against the DuckDB Medallion warehouse.
4. Produce the lakehouse health report (Delta diff, feed freshness and
   counterfactual quarantine impact) and write it to ``data/outputs``.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import httpx
from pydantic import BaseModel, ConfigDict

from control_tower.config import Settings
from control_tower.external.bronze import (
    build_fuel_price_rows,
    build_osrm_rows,
    build_weather_rows,
)
from control_tower.external.dgt_datex2 import (
    DgtFeedError,
    DgtTrafficClient,
    load_raw_snapshot,
)
from control_tower.external.errors import ExternalFeedError
from control_tower.external.miteco import MitecoFuelClient
from control_tower.external.models import ExternalFeedsMode
from control_tower.external.open_meteo import OpenMeteoClient
from control_tower.external.osrm import OsrmRouteClient
from control_tower.external.ree_redata import (
    ReeRedataClient,
    ReeRedataError,
    build_grid_carbon_rows,
)
from control_tower.external.snapshots import DEFAULT_SNAPSHOT_DIR
from control_tower.lakehouse.dirty_injector import BRONZE_TABLES, build_bronze_history
from control_tower.lakehouse.health import (
    DEFAULT_WAREHOUSE_PATH,
    LakehouseHealthReport,
    build_lakehouse_health_report,
)
from control_tower.synthetic.generator import (
    DEFAULT_SEED,
    SyntheticDataset,
    generate_dataset,
)

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parents[3]
DBT_PROJECT_DIR = REPO_ROOT / "dbt_project"
DEFAULT_OUTPUT_DIR = Path("data/outputs")
PIPELINE_REPORT_FILENAME = "lakehouse_health.json"

_SITUATION_BLOCK = re.compile(
    r"<(?:[A-Za-z0-9_]+:)?situation\b[^>]*>.*?</(?:[A-Za-z0-9_]+:)?situation>",
    re.DOTALL,
)
_RECORD_BLOCK = re.compile(
    r"<(?:[A-Za-z0-9_]+:)?situationRecord\b[^>]*>"
    r".*?</(?:[A-Za-z0-9_]+:)?situationRecord>",
    re.DOTALL,
)
_ID_ATTRIBUTE = re.compile(r'\bid="([^"]*)"')


class PipelineError(RuntimeError):
    """Raised when a pipeline stage fails hard."""


class FeedIngestStatus(BaseModel):
    """Provenance summary for one external feed collected into Bronze v1."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    feed: str
    table: str
    row_count: int
    requested_mode: ExternalFeedsMode
    mode: ExternalFeedsMode
    degraded: bool
    snapshot_sha256: str
    source_url: str
    fetched_at: datetime
    error: str | None = None


class PipelineReport(BaseModel):
    """Deterministic report emitted by ``make pipeline``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    seed: int
    requested_mode: ExternalFeedsMode
    bronze_dir: str
    warehouse_path: str
    bronze_tables: tuple[str, ...]
    bronze_commits: int
    expected_quarantined_records: int
    feeds: tuple[FeedIngestStatus, ...]
    dbt_status: str
    health: LakehouseHealthReport
    healthy: bool


@dataclass(frozen=True, slots=True)
class RawDgtRecord:
    """Raw DATEX II record snippet preserved exactly from the DGT snapshot."""

    record_pk: str
    situation_id: str | None
    raw_xml: str


@dataclass(frozen=True, slots=True)
class ExternalFeedCollection:
    """Rows and provenance collected from the five external feeds."""

    requested_mode: ExternalFeedsMode
    rows: dict[str, list[dict[str, object]]]
    dgt_snapshot_sha256: str
    statuses: tuple[FeedIngestStatus, ...]


def _opening_id(fragment: str) -> str | None:
    """Extract the ``id`` attribute from the first opening tag in a snippet."""
    open_end = fragment.find(">")
    opening = fragment if open_end < 0 else fragment[: open_end + 1]
    match = _ID_ATTRIBUTE.search(opening)
    if match is None or not match.group(1).strip():
        return None
    return match.group(1).strip()


def extract_dgt_raw_records(raw_xml: bytes) -> tuple[RawDgtRecord, ...]:
    """Split a DGT DATEX II document into raw ``situationRecord`` snippets."""
    text = raw_xml.decode("utf-8", errors="replace")
    records: list[RawDgtRecord] = []
    for situation_match in _SITUATION_BLOCK.finditer(text):
        situation_block = situation_match.group(0)
        situation_id = _opening_id(situation_block)
        for index, record_match in enumerate(
            _RECORD_BLOCK.finditer(situation_block), start=1
        ):
            raw_record = record_match.group(0)
            record_id = _opening_id(raw_record)
            record_pk = record_id or f"{situation_id or 'unknown'}#{index}"
            records.append(
                RawDgtRecord(
                    record_pk=record_pk,
                    situation_id=situation_id,
                    raw_xml=raw_record,
                )
            )
    if not records:
        for index, record_match in enumerate(_RECORD_BLOCK.finditer(text), start=1):
            raw_record = record_match.group(0)
            record_id = _opening_id(raw_record)
            record_pk = record_id or f"unknown#{index}"
            records.append(
                RawDgtRecord(
                    record_pk=record_pk,
                    situation_id=None,
                    raw_xml=raw_record,
                )
            )
    return tuple(records)


def collect_external_feed_rows(
    *,
    mode: ExternalFeedsMode = "snapshot",
    snapshot_dir: Path = DEFAULT_SNAPSHOT_DIR,
    transport: httpx.BaseTransport | None = None,
    timeout_seconds: float = 60.0,
    max_attempts: int = 3,
    backoff_base_seconds: float = 0.25,
    sleep: Callable[[float], None] = time.sleep,
) -> ExternalFeedCollection:
    """Fetch all five Iberian feeds and convert them to Bronze row dicts.

    In ``snapshot`` mode zero HTTP requests are made. In ``live`` mode each
    connector retries and falls back to its SHA-256 snapshot on failure.
    """
    client_kwargs: dict[str, object] = {
        "snapshot_dir": snapshot_dir,
        "transport": transport,
        "timeout_seconds": timeout_seconds,
        "max_attempts": max_attempts,
        "backoff_base_seconds": backoff_base_seconds,
        "sleep": sleep,
    }
    statuses: list[FeedIngestStatus] = []
    rows: dict[str, list[dict[str, object]]] = {}

    try:
        fuel_snapshot = MitecoFuelClient(**client_kwargs).fetch(mode)  # type: ignore[arg-type]
        fuel_rows = build_fuel_price_rows(
            fuel_snapshot, ingested_at=fuel_snapshot.fetched_at
        )
        rows["external_fuel_prices_raw"] = fuel_rows
        statuses.append(
            FeedIngestStatus(
                feed="miteco_fuel_prices",
                table="external_fuel_prices_raw",
                row_count=len(fuel_rows),
                requested_mode=fuel_snapshot.requested_mode,
                mode=fuel_snapshot.mode,
                degraded=fuel_snapshot.degraded,
                snapshot_sha256=fuel_snapshot.snapshot_sha256,
                source_url=fuel_snapshot.source_url,
                fetched_at=fuel_snapshot.fetched_at,
                error=fuel_snapshot.error,
            )
        )

        weather_snapshot = OpenMeteoClient(**client_kwargs).fetch(mode)  # type: ignore[arg-type]
        weather_rows = build_weather_rows(
            weather_snapshot, ingested_at=weather_snapshot.fetched_at
        )
        rows["external_weather_raw"] = weather_rows
        statuses.append(
            FeedIngestStatus(
                feed="open_meteo_weather",
                table="external_weather_raw",
                row_count=len(weather_rows),
                requested_mode=weather_snapshot.requested_mode,
                mode=weather_snapshot.mode,
                degraded=weather_snapshot.degraded,
                snapshot_sha256=weather_snapshot.snapshot_sha256,
                source_url=weather_snapshot.source_url,
                fetched_at=weather_snapshot.fetched_at,
                error=weather_snapshot.error,
            )
        )

        osrm_snapshot = OsrmRouteClient(**client_kwargs).fetch(mode)  # type: ignore[arg-type]
        osrm_rows = build_osrm_rows(osrm_snapshot, ingested_at=osrm_snapshot.fetched_at)
        rows["external_osrm_routes_raw"] = osrm_rows
        statuses.append(
            FeedIngestStatus(
                feed="osrm_routes",
                table="external_osrm_routes_raw",
                row_count=len(osrm_rows),
                requested_mode=osrm_snapshot.requested_mode,
                mode=osrm_snapshot.mode,
                degraded=osrm_snapshot.degraded,
                snapshot_sha256=osrm_snapshot.snapshot_sha256,
                source_url=osrm_snapshot.source_url,
                fetched_at=osrm_snapshot.fetched_at,
                error=osrm_snapshot.error,
            )
        )

        grid_snapshot = ReeRedataClient(**client_kwargs).fetch(mode)  # type: ignore[arg-type]
        grid_rows = build_grid_carbon_rows(
            grid_snapshot, ingested_at=grid_snapshot.fetched_at
        )
        rows["external_grid_carbon_raw"] = grid_rows
        statuses.append(
            FeedIngestStatus(
                feed="ree_redata_grid",
                table="external_grid_carbon_raw",
                row_count=len(grid_rows),
                requested_mode=grid_snapshot.requested_mode,
                mode=grid_snapshot.mode,
                degraded=grid_snapshot.degraded,
                snapshot_sha256=grid_snapshot.snapshot_sha256,
                source_url=grid_snapshot.source_url,
                fetched_at=grid_snapshot.fetched_at,
                error=grid_snapshot.error,
            )
        )

        dgt_snapshot = DgtTrafficClient(
            snapshot_dir=snapshot_dir,
            transport=transport,
            timeout_seconds=timeout_seconds,
            max_attempts=max_attempts,
            backoff_base_seconds=backoff_base_seconds,
            sleep=sleep,
        ).fetch(mode)
        raw_xml, _manifest = load_raw_snapshot(snapshot_dir)
        raw_records = extract_dgt_raw_records(raw_xml)
        dgt_rows: list[dict[str, object]] = [
            {
                "record_pk": record.record_pk,
                "situation_id": record.situation_id,
                "record_id": record.record_pk,
                "raw_xml": record.raw_xml,
                "source": "DGT DATEX II",
                "source_url": dgt_snapshot.source_url,
                "requested_mode": dgt_snapshot.requested_mode,
                "fetch_mode": dgt_snapshot.mode,
                "degraded": dgt_snapshot.degraded,
                "snapshot_sha256": dgt_snapshot.snapshot_sha256,
                "fetched_at": dgt_snapshot.fetched_at,
                "ingested_at": dgt_snapshot.fetched_at,
            }
            for record in raw_records
        ]
        rows["external_dgt_incidents_raw"] = dgt_rows
        statuses.append(
            FeedIngestStatus(
                feed="dgt_datex2",
                table="external_dgt_incidents_raw",
                row_count=len(dgt_rows),
                requested_mode=dgt_snapshot.requested_mode,
                mode=dgt_snapshot.mode,
                degraded=dgt_snapshot.degraded,
                snapshot_sha256=dgt_snapshot.snapshot_sha256,
                source_url=dgt_snapshot.source_url,
                fetched_at=dgt_snapshot.fetched_at,
                error=dgt_snapshot.error,
            )
        )
    except (ExternalFeedError, DgtFeedError, ReeRedataError) as exc:
        raise PipelineError(f"External feed ingestion failed: {exc}") from exc

    return ExternalFeedCollection(
        requested_mode=mode,
        rows=rows,
        dgt_snapshot_sha256=dgt_snapshot.snapshot_sha256,
        statuses=tuple(statuses),
    )


def _dbt_executable() -> str:
    """Locate the dbt CLI installed alongside the active Python interpreter."""
    candidate = Path(sys.executable).with_name("dbt")
    if candidate.exists():
        return str(candidate)
    found = shutil.which("dbt")
    if found is not None:
        return found
    raise PipelineError("dbt executable not found; run `uv sync` first")


def run_dbt_build(
    settings: Settings,
    *,
    warehouse_path: Path,
    dbt_project_dir: Path = DBT_PROJECT_DIR,
    timeout_seconds: float = 120.0,
) -> None:
    """Run ``dbt build`` (seeds + models + tests) over the Medallion Bronze."""
    env = os.environ.copy()
    env["DUCKDB_PATH"] = str(warehouse_path.resolve())
    env["BRONZE_DELTA_DIR"] = str(settings.delta_bronze_dir.resolve())
    command = [
        _dbt_executable(),
        "build",
        "--profiles-dir",
        ".",
        "--project-dir",
        ".",
    ]
    try:
        result = subprocess.run(  # noqa: S603 - fixed executable and args
            command,
            cwd=dbt_project_dir,
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise PipelineError(f"dbt build could not complete: {exc}") from exc
    if result.returncode != 0:
        detail = (result.stdout + "\n" + result.stderr).strip()[-2000:]
        raise PipelineError(f"dbt build failed (exit {result.returncode}):\n{detail}")
    logger.info("dbt build completed successfully")


def run_pipeline(
    settings: Settings | None = None,
    *,
    mode: ExternalFeedsMode | None = None,
    snapshot_dir: Path = DEFAULT_SNAPSHOT_DIR,
    dataset: SyntheticDataset | None = None,
    transport: httpx.BaseTransport | None = None,
    timeout_seconds: float = 60.0,
    max_attempts: int = 3,
    backoff_base_seconds: float = 0.25,
    sleep: Callable[[float], None] = time.sleep,
    warehouse_path: Path | None = None,
    run_dbt: bool = True,
    write_report: bool = True,
    output_dir: Path = DEFAULT_OUTPUT_DIR,
    reference_time: datetime | None = None,
) -> PipelineReport:
    """Run the complete snapshot/live lakehouse pipeline and health check."""
    resolved_settings = settings if settings is not None else Settings()
    resolved_mode: ExternalFeedsMode = (
        mode if mode is not None else resolved_settings.external_feeds_mode
    )
    resolved_dataset = (
        dataset if dataset is not None else generate_dataset(seed=DEFAULT_SEED)
    )
    resolved_warehouse = (
        warehouse_path
        if warehouse_path is not None
        else (
            resolved_settings.delta_root.parent / "control_tower.duckdb"
            if resolved_settings.delta_root != Settings().delta_root
            else DEFAULT_WAREHOUSE_PATH
        )
    )

    collection = collect_external_feed_rows(
        mode=resolved_mode,
        snapshot_dir=snapshot_dir,
        transport=transport,
        timeout_seconds=timeout_seconds,
        max_attempts=max_attempts,
        backoff_base_seconds=backoff_base_seconds,
        sleep=sleep,
    )
    history = build_bronze_history(
        resolved_settings.delta_bronze_dir,
        dataset=resolved_dataset,
        external_rows=collection.rows,
        dgt_snapshot_sha256=collection.dgt_snapshot_sha256,
        overwrite=True,
    )
    if run_dbt:
        run_dbt_build(resolved_settings, warehouse_path=resolved_warehouse)

    health = build_lakehouse_health_report(
        resolved_settings,
        dataset=resolved_dataset,
        snapshot_dir=snapshot_dir,
        warehouse_path=resolved_warehouse,
        reference_time=reference_time,
    )
    report = PipelineReport(
        seed=resolved_dataset.seed,
        requested_mode=resolved_mode,
        bronze_dir=str(resolved_settings.delta_bronze_dir),
        warehouse_path=str(resolved_warehouse),
        bronze_tables=BRONZE_TABLES,
        bronze_commits=len(history.commits),
        expected_quarantined_records=history.dirty_report.expected_quarantined_total,
        feeds=collection.statuses,
        dbt_status="passed" if run_dbt else "skipped",
        health=health,
        healthy=health.healthy,
    )
    if write_report:
        output_dir.mkdir(parents=True, exist_ok=True)
        (output_dir / PIPELINE_REPORT_FILENAME).write_text(
            json.dumps(
                report.model_dump(mode="json"),
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
    return report


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point for ``make pipeline``."""
    parser = argparse.ArgumentParser(
        description="Run the Medallion lakehouse snapshot/live pipeline."
    )
    parser.add_argument(
        "--mode",
        choices=("snapshot", "live"),
        default=None,
        help="Override EXTERNAL_FEEDS_MODE.",
    )
    parser.add_argument(
        "--delta-root",
        type=Path,
        default=None,
        help="Override DELTA_ROOT.",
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
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help="Directory for the health JSON artifact.",
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    settings = Settings()
    if args.delta_root is not None:
        settings = settings.model_copy(update={"delta_root": args.delta_root})
    started = time.perf_counter()
    try:
        report = run_pipeline(
            settings,
            mode=args.mode,
            snapshot_dir=args.snapshot_dir,
            warehouse_path=args.warehouse,
            output_dir=args.output_dir,
        )
    except PipelineError as exc:
        logger.error("Pipeline failed: %s", exc)
        return 1
    elapsed = time.perf_counter() - started
    logger.info(
        "Pipeline complete in %.2fs: healthy=%s feeds=%d bronze_commits=%d",
        elapsed,
        report.healthy,
        len(report.feeds),
        report.bronze_commits,
    )
    if not report.healthy:
        logger.error("Lakehouse health report is not healthy")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
