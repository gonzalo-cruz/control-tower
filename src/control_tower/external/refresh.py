"""Reproducible snapshot refresh tooling for the external Iberian feeds (D14).

Run ``python -m control_tower.external.refresh --miteco-source-date 2026-12-15``
to regenerate the committed MITECO historical snapshot and refresh the live
Open-Meteo and OSRM snapshots through the same connector code used at runtime.
"""

from __future__ import annotations

import argparse
import logging
import time
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime
from pathlib import Path

import httpx
from pydantic import ValidationError

from .errors import (
    FeedFetchError,
    FeedValidationError,
)
from .http import JsonHttpFetcher
from .miteco import (
    DEFAULT_BASE_URLS,
    MitecoFuelClient,
    group_target_province_responses,
)
from .miteco import FEED_NAME as MITECO_FEED
from .miteco import (
    SNAPSHOT_FILENAME as MITECO_SNAPSHOT,
)
from .open_meteo import OpenMeteoClient
from .osrm import OsrmRouteClient
from .snapshots import (
    DEFAULT_SNAPSHOT_DIR,
    SnapshotEntry,
    load_manifest,
    write_snapshot,
)

logger = logging.getLogger(__name__)


def refresh_miteco_historical_snapshot(
    *,
    snapshot_dir: Path = DEFAULT_SNAPSHOT_DIR,
    source_date: str = "2026-12-15",
    base_urls: tuple[str, ...] = DEFAULT_BASE_URLS,
    transport: httpx.BaseTransport | None = None,
    timeout_seconds: float = 60.0,
    max_attempts: int = 3,
    backoff_base_seconds: float = 0.25,
    sleep: Callable[[float], None] = time.sleep,
    fetched_at: datetime | None = None,
) -> SnapshotEntry:
    """Fetch MITECO's official historical national dump into a snapshot."""
    parsed_date = date.fromisoformat(source_date)
    date_slug = parsed_date.strftime("%d-%m-%Y")
    timestamp = fetched_at or datetime.now(tz=UTC)
    fetcher = JsonHttpFetcher(
        timeout_seconds=timeout_seconds,
        max_attempts=max_attempts,
        backoff_base_seconds=backoff_base_seconds,
        sleep=sleep,
    )
    validator = MitecoFuelClient(
        snapshot_dir=snapshot_dir,
        transport=transport,
        timeout_seconds=timeout_seconds,
        max_attempts=max_attempts,
        backoff_base_seconds=backoff_base_seconds,
        sleep=sleep,
    )
    errors: list[str] = []
    with fetcher.new_client(transport) as client:
        for base_url in base_urls:
            url = f"{base_url.rstrip('/')}/EstacionesTerrestresHist/{date_slug}"
            try:
                payload, _attempts = fetcher.get_json(client, url)
            except FeedFetchError as exc:
                errors.append(f"{url}: {exc}")
                continue
            try:
                combined = group_target_province_responses(payload)
                validator._normalize_payload(combined, fetched_at=timestamp)
            except (
                FeedValidationError,
                ValidationError,
                ValueError,
                KeyError,
                TypeError,
            ) as exc:
                errors.append(f"{url}: invalid payload: {exc}")
                continue
            return write_snapshot(
                snapshot_dir=snapshot_dir,
                feed=MITECO_FEED,
                filename=MITECO_SNAPSHOT,
                payload=combined,
                source_url=url,
                fetched_at=timestamp,
                source_date=parsed_date.isoformat(),
            )
    raise FeedFetchError(
        "MITECO historical snapshot refresh failed: " + "; ".join(errors),
        attempts=max(1, len(errors)),
    )


def refresh_all_snapshots(
    *,
    snapshot_dir: Path = DEFAULT_SNAPSHOT_DIR,
    miteco_source_date: str | None = None,
    transport: httpx.BaseTransport | None = None,
    timeout_seconds: float = 60.0,
    max_attempts: int = 3,
    backoff_base_seconds: float = 0.25,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, SnapshotEntry]:
    """Refresh all three snapshots through the committed connector code."""
    entries: dict[str, SnapshotEntry] = {}
    if miteco_source_date is not None:
        entries[MITECO_FEED] = refresh_miteco_historical_snapshot(
            snapshot_dir=snapshot_dir,
            source_date=miteco_source_date,
            transport=transport,
            timeout_seconds=timeout_seconds,
            max_attempts=max_attempts,
            backoff_base_seconds=backoff_base_seconds,
            sleep=sleep,
        )
    else:
        miteco_snapshot = MitecoFuelClient(
            snapshot_dir=snapshot_dir,
            transport=transport,
            timeout_seconds=timeout_seconds,
            max_attempts=max_attempts,
            backoff_base_seconds=backoff_base_seconds,
            sleep=sleep,
        ).fetch("live")
        if miteco_snapshot.mode != "live":
            logger.warning("MITECO live refresh degraded to existing snapshot")
        entries[MITECO_FEED] = load_manifest(snapshot_dir).snapshots[MITECO_SNAPSHOT]

    weather_client = OpenMeteoClient(
        snapshot_dir=snapshot_dir,
        transport=transport,
        timeout_seconds=timeout_seconds,
        max_attempts=max_attempts,
        backoff_base_seconds=backoff_base_seconds,
        sleep=sleep,
    )
    weather_snapshot = weather_client.fetch("live")
    manifest = load_manifest(snapshot_dir)
    entries[weather_snapshot.feed] = manifest.snapshots[
        weather_client.snapshot_filename
    ]

    osrm_client = OsrmRouteClient(
        snapshot_dir=snapshot_dir,
        transport=transport,
        timeout_seconds=timeout_seconds,
        max_attempts=max_attempts,
        backoff_base_seconds=backoff_base_seconds,
        sleep=sleep,
    )
    osrm_snapshot = osrm_client.fetch("live")
    manifest = load_manifest(snapshot_dir)
    entries[osrm_snapshot.feed] = manifest.snapshots[osrm_client.snapshot_filename]
    return entries


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point for reproducible snapshot refreshes."""
    parser = argparse.ArgumentParser(
        description="Refresh external Iberian telemetry snapshots (D14)."
    )
    parser.add_argument(
        "--snapshot-dir",
        type=Path,
        default=DEFAULT_SNAPSHOT_DIR,
        help="Directory containing manifest.json and snapshot files.",
    )
    parser.add_argument(
        "--miteco-source-date",
        default=None,
        help="Fetch MITECO historical dump for YYYY-MM-DD instead of live.",
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO)
    entries = refresh_all_snapshots(
        snapshot_dir=args.snapshot_dir,
        miteco_source_date=args.miteco_source_date,
    )
    for feed, entry in sorted(entries.items()):
        logger.info(
            "Refreshed %s -> %s (%s)",
            feed,
            entry.filename,
            entry.sha256[:12],
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
