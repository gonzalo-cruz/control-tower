"""Shared live-with-SHA-256-snapshot-fallback behaviour for external feeds."""

from __future__ import annotations

import logging
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, ClassVar

import httpx
from pydantic import ValidationError

from .errors import (
    ExternalFeedError,
    FeedFetchError,
    FeedValidationError,
)
from .http import JsonHttpFetcher
from .models import ExternalFeedsMode, FeedSnapshot
from .snapshots import (
    DEFAULT_SNAPSHOT_DIR,
    SnapshotEntry,
    SnapshotEnvelope,
    load_snapshot,
    serialize_envelope,
    sha256_bytes,
    write_snapshot,
)

logger = logging.getLogger(__name__)


class BaseFeedClient[FeedT](ABC):
    """Fetch a public JSON feed live or from a verified offline snapshot."""

    feed_name: ClassVar[str]
    snapshot_filename: ClassVar[str]

    def __init__(
        self,
        *,
        snapshot_dir: Path = DEFAULT_SNAPSHOT_DIR,
        transport: httpx.BaseTransport | None = None,
        timeout_seconds: float = 60.0,
        max_attempts: int = 3,
        backoff_base_seconds: float = 0.25,
        sleep: Callable[[float], None] = time.sleep,
        persist_snapshots: bool = True,
    ) -> None:
        """Configure snapshot storage, HTTP retry policy and persistence."""
        self._snapshot_dir = snapshot_dir
        self._transport = transport
        self._persist_snapshots = persist_snapshots
        self._fetcher = JsonHttpFetcher(
            timeout_seconds=timeout_seconds,
            max_attempts=max_attempts,
            backoff_base_seconds=backoff_base_seconds,
            sleep=sleep,
        )

    @abstractmethod
    def _fetch_live_payload(
        self, client: httpx.Client
    ) -> tuple[dict[str, Any], str, int]:
        """Return ``(raw_payload, source_url, attempts)`` from live HTTP."""

    @abstractmethod
    def _normalize_payload(
        self, payload: dict[str, Any], *, fetched_at: datetime
    ) -> tuple[FeedT, ...]:
        """Validate the raw upstream payload and emit normalized records."""

    def _snapshot_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Return the canonical payload persisted in fallback snapshots."""
        return payload

    def _snapshot_source_date(self, payload: dict[str, Any]) -> str | None:
        """Return the optional source-date provenance label for the manifest."""
        del payload
        return None

    def fetch(self, mode: ExternalFeedsMode = "snapshot") -> FeedSnapshot[FeedT]:
        """Fetch in ``live`` mode with snapshot fallback, or offline snapshot."""
        if mode == "snapshot":
            return self._fetch_snapshot(
                requested_mode="snapshot",
                degraded=False,
                attempts=0,
                error=None,
            )
        try:
            with self._fetcher.new_client(self._transport) as client:
                payload, source_url, attempts = self._fetch_live_payload(client)
            fetched_at = datetime.now(tz=UTC)
            try:
                records = self._normalize_payload(payload, fetched_at=fetched_at)
            except (
                FeedValidationError,
                ValidationError,
                ValueError,
                KeyError,
                TypeError,
            ) as exc:
                raise FeedFetchError(
                    f"Invalid live payload for {self.feed_name}: {exc}",
                    attempts=attempts,
                ) from exc
            entry = self._persist_live_snapshot(
                payload=payload,
                source_url=source_url,
                fetched_at=fetched_at,
            )
            return FeedSnapshot[FeedT](
                feed=self.feed_name,
                requested_mode="live",
                mode="live",
                degraded=False,
                attempts=attempts,
                source_url=source_url,
                fetched_at=entry.fetched_at,
                snapshot_sha256=entry.sha256,
                records=records,
            )
        except ExternalFeedError as live_error:
            attempts = (
                live_error.attempts if isinstance(live_error, FeedFetchError) else 0
            )
            logger.warning(
                "Live fetch for %s failed (%s); falling back to snapshot %s",
                self.feed_name,
                live_error,
                self.snapshot_filename,
            )
            try:
                return self._fetch_snapshot(
                    requested_mode="live",
                    degraded=True,
                    attempts=attempts,
                    error=str(live_error),
                )
            except ExternalFeedError as snapshot_error:
                raise ExternalFeedError(
                    f"Live fetch for {self.feed_name} failed ({live_error}) and "
                    f"snapshot fallback failed ({snapshot_error})"
                ) from live_error

    def _persist_live_snapshot(
        self,
        *,
        payload: dict[str, Any],
        source_url: str,
        fetched_at: datetime,
    ) -> SnapshotEntry:
        snapshot_payload = self._snapshot_payload(payload)
        source_date = self._snapshot_source_date(payload)
        if self._persist_snapshots:
            return write_snapshot(
                snapshot_dir=self._snapshot_dir,
                feed=self.feed_name,
                filename=self.snapshot_filename,
                payload=snapshot_payload,
                source_url=source_url,
                fetched_at=fetched_at,
                source_date=source_date,
            )
        envelope = SnapshotEnvelope(
            feed=self.feed_name,
            fetched_at=fetched_at,
            source_url=source_url,
            payload=snapshot_payload,
        )
        data = serialize_envelope(envelope)
        return SnapshotEntry(
            feed=self.feed_name,
            filename=self.snapshot_filename,
            sha256=sha256_bytes(data),
            bytes=len(data),
            source_url=source_url,
            fetched_at=fetched_at,
            source_date=source_date,
        )

    def _fetch_snapshot(
        self,
        *,
        requested_mode: ExternalFeedsMode,
        degraded: bool,
        attempts: int,
        error: str | None,
    ) -> FeedSnapshot[FeedT]:
        envelope, entry = load_snapshot(
            snapshot_dir=self._snapshot_dir,
            feed=self.feed_name,
            filename=self.snapshot_filename,
        )
        try:
            records = self._normalize_payload(
                envelope.payload,
                fetched_at=envelope.fetched_at,
            )
        except (
            FeedValidationError,
            ValidationError,
            ValueError,
            KeyError,
            TypeError,
        ) as exc:
            raise FeedValidationError(
                f"Invalid snapshot payload for {self.feed_name}: {exc}"
            ) from exc
        return FeedSnapshot[FeedT](
            feed=self.feed_name,
            requested_mode=requested_mode,
            mode="snapshot",
            degraded=degraded,
            attempts=attempts,
            error=error,
            source_url=envelope.source_url,
            fetched_at=envelope.fetched_at,
            snapshot_sha256=entry.sha256,
            records=records,
        )
