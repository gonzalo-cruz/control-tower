"""REData (``apidatos.ree.es``) grid carbon intensity and spot price connector.

The public zero-key REData API exposes the Spanish peninsular grid carbon
emission factor (``tCO2 eq./MWh``, published per day) and the real-time spot
electricity price (``EUR/MWh``, published at 15-minute granularity). This
module normalizes both series into hourly records in ``gCO2/kWh`` and
``EUR/MWh`` so Scope 3 electric-rail emissions can be compared against MITECO
diesel trucking.

Live fetches fall back to a SHA-256 manifest-verified snapshot under
``data/external/snapshots/`` (D14, D16) and write the Bronze Delta table
``external_grid_carbon_raw``.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import logging
import time
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo

import httpx
import pyarrow as pa
from deltalake import write_deltalake
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from control_tower.config import Settings

logger = logging.getLogger(__name__)

ExternalFeedsMode = Literal["live", "snapshot"]

DEFAULT_SNAPSHOT_DIR = Path("data/external/snapshots")
MANIFEST_FILENAME = "manifest.json"

FEED_NAME = "ree_redata_grid"
SNAPSHOT_FILENAME = "ree_redata_grid.json"
GRID_CARBON_TABLE = "external_grid_carbon_raw"

REE_BASE_URL = "https://apidatos.ree.es/es/datos"
CARBON_PATH = "/generacion/no-renovables-detalle-emisiones-CO2"
PRICE_PATH = "/mercados/precios-mercados-tiempo-real"
SOURCE_URL = f"{REE_BASE_URL}{CARBON_PATH} + {REE_BASE_URL}{PRICE_PATH}"
SOURCE = "ree_redata"
SPOT_SERIES_TYPE = "Precio mercado spot"
CO2_FACTOR_SERIES_TYPE = "tCO2 eq./MWh"

_MADRID_TZ = ZoneInfo("Europe/Madrid")
_USER_AGENT = "control-tower/0.1 (+zero-key-public-telemetry)"
_MIN_CARBON_G_PER_KWH = 1.0
_MAX_CARBON_G_PER_KWH = 1_500.0
_MIN_PRICE_EUR_PER_MWH = -1_000.0
_MAX_PRICE_EUR_PER_MWH = 5_000.0
_DEFAULT_LOOKBACK_DAYS = 3
_MIN_HOURS = 24


class ReeRedataError(RuntimeError):
    """Base error for REData fetch, validation, or snapshot failures."""


class ReeRedataFetchError(ReeRedataError):
    """A live REData HTTP fetch failed after the configured retry budget."""

    def __init__(self, message: str, *, attempts: int) -> None:
        """Store the upstream error message and consumed attempt count."""
        super().__init__(message)
        self.attempts = attempts


class ReeRedataValidationError(ReeRedataError):
    """Upstream REData payload did not match the expected public schema."""


class RedataSnapshotNotFoundError(ReeRedataError):
    """The fallback snapshot file is missing from the snapshot store."""


class RedataSnapshotIntegrityError(ReeRedataError):
    """A fallback snapshot does not match its manifest SHA-256 digest."""


class GridCarbonHour(BaseModel):
    """One hourly peninsular grid carbon intensity and spot price record."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    timestamp_utc: datetime
    carbon_date: date
    carbon_intensity_gco2_kwh: float = Field(
        gt=_MIN_CARBON_G_PER_KWH,
        le=_MAX_CARBON_G_PER_KWH,
    )
    electricity_price_eur_mwh: float = Field(
        gt=_MIN_PRICE_EUR_PER_MWH,
        lt=_MAX_PRICE_EUR_PER_MWH,
    )
    carbon_resolution_hours: int = Field(gt=0)
    price_interval_minutes: int = Field(gt=0)

    @field_validator("timestamp_utc")
    @classmethod
    def _normalize_timestamp_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("timestamp_utc must be timezone-aware")
        return value.astimezone(UTC)


class RedataFeedSnapshot(BaseModel):
    """Normalized REData records plus live/snapshot provenance and SHA-256."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    feed: str
    requested_mode: ExternalFeedsMode
    mode: ExternalFeedsMode
    degraded: bool = False
    attempts: int = Field(default=0, ge=0)
    error: str | None = None
    source_url: str
    fetched_at: datetime
    snapshot_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    records: tuple[GridCarbonHour, ...]


class SnapshotEntry(BaseModel):
    """Manifest record describing one immutable fallback snapshot file."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    feed: str
    filename: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    bytes: int = Field(ge=0)
    source_url: str
    fetched_at: datetime
    source_date: str | None = None


class SnapshotManifest(BaseModel):
    """Versioned manifest mapping snapshot filenames to their SHA-256 entries."""

    model_config = ConfigDict(extra="forbid")

    version: int = 1
    snapshots: dict[str, SnapshotEntry] = Field(default_factory=dict)


class SnapshotEnvelope(BaseModel):
    """Canonical JSON payload stored inside a fallback snapshot file."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    feed: str
    fetched_at: datetime
    source_url: str
    payload: dict[str, Any]


class GridCarbonBronzeStatus(BaseModel):
    """Delta Bronze write summary for the REData grid carbon feed."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    feed: str
    table: str
    table_path: str
    row_count: int
    requested_mode: ExternalFeedsMode
    mode: ExternalFeedsMode
    degraded: bool
    snapshot_sha256: str
    source_url: str
    fetched_at: datetime
    error: str | None = None


GRID_CARBON_SCHEMA = pa.schema(
    [
        pa.field("timestamp_utc", pa.timestamp("us", tz="UTC")),
        pa.field("carbon_date", pa.date32()),
        pa.field("carbon_intensity_gco2_kwh", pa.float64()),
        pa.field("electricity_price_eur_mwh", pa.float64()),
        pa.field("carbon_resolution_hours", pa.int64()),
        pa.field("price_interval_minutes", pa.int64()),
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


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _load_manifest(snapshot_dir: Path) -> SnapshotManifest:
    path = snapshot_dir / MANIFEST_FILENAME
    if not path.exists():
        return SnapshotManifest()
    raw = json.loads(path.read_text(encoding="utf-8"))
    return SnapshotManifest.model_validate(raw)


def _save_manifest(manifest: SnapshotManifest, snapshot_dir: Path) -> None:
    snapshot_dir.mkdir(parents=True, exist_ok=True)
    path = snapshot_dir / MANIFEST_FILENAME
    temp_path = path.with_suffix(".json.tmp")
    rendered = json.dumps(
        manifest.model_dump(mode="json"),
        ensure_ascii=False,
        indent=2,
        sort_keys=True,
    )
    temp_path.write_text(rendered + "\n", encoding="utf-8")
    temp_path.replace(path)


def _serialize_envelope(envelope: SnapshotEnvelope) -> bytes:
    return json.dumps(
        envelope.model_dump(mode="json"),
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")


def _write_snapshot(
    *,
    snapshot_dir: Path,
    payload: dict[str, Any],
    fetched_at: datetime,
    source_date: str | None = None,
) -> SnapshotEntry:
    envelope = SnapshotEnvelope(
        feed=FEED_NAME,
        fetched_at=fetched_at,
        source_url=SOURCE_URL,
        payload=payload,
    )
    data = _serialize_envelope(envelope)
    snapshot_dir.mkdir(parents=True, exist_ok=True)
    path = snapshot_dir / SNAPSHOT_FILENAME
    temp_path = path.with_suffix(path.suffix + ".tmp")
    temp_path.write_bytes(data)
    temp_path.replace(path)

    entry = SnapshotEntry(
        feed=FEED_NAME,
        filename=SNAPSHOT_FILENAME,
        sha256=_sha256_bytes(data),
        bytes=len(data),
        source_url=SOURCE_URL,
        fetched_at=fetched_at,
        source_date=source_date,
    )
    manifest = _load_manifest(snapshot_dir)
    manifest.snapshots[SNAPSHOT_FILENAME] = entry
    _save_manifest(manifest, snapshot_dir)
    logger.info("Persisted snapshot %s (%s)", SNAPSHOT_FILENAME, entry.sha256[:12])
    return entry


def _load_snapshot(
    *, snapshot_dir: Path, feed: str = FEED_NAME
) -> tuple[SnapshotEnvelope, SnapshotEntry]:
    path = snapshot_dir / SNAPSHOT_FILENAME
    if not path.exists():
        raise RedataSnapshotNotFoundError(
            f"Snapshot file {path} for feed {feed!r} does not exist"
        )
    manifest = _load_manifest(snapshot_dir)
    entry = manifest.snapshots.get(SNAPSHOT_FILENAME)
    if entry is None:
        raise RedataSnapshotIntegrityError(
            f"Snapshot {SNAPSHOT_FILENAME!r} is not registered in {MANIFEST_FILENAME}"
        )
    actual_sha256 = _sha256_file(path)
    if actual_sha256 != entry.sha256:
        raise RedataSnapshotIntegrityError(
            f"Snapshot {SNAPSHOT_FILENAME!r} SHA-256 mismatch: "
            f"expected {entry.sha256}, got {actual_sha256}"
        )
    raw = json.loads(path.read_text(encoding="utf-8"))
    envelope = SnapshotEnvelope.model_validate(raw)
    if envelope.feed != feed:
        raise RedataSnapshotIntegrityError(
            f"Snapshot {SNAPSHOT_FILENAME!r} belongs to feed "
            f"{envelope.feed!r}, not {feed!r}"
        )
    return envelope, entry


def _parse_iso_datetime(value: Any, *, label: str) -> datetime:
    if not isinstance(value, str):
        raise ReeRedataValidationError(f"{label} must be an ISO datetime string")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ReeRedataValidationError(
            f"{label} is not valid ISO datetime: {value!r}"
        ) from exc
    if parsed.tzinfo is None:
        raise ReeRedataValidationError(f"{label} must include a timezone offset")
    return parsed


def _parse_number(value: Any, *, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ReeRedataValidationError(f"{label} must be numeric, got {value!r}")
    return float(value)


def _iter_series_values(
    payload: dict[str, Any],
    *,
    series_type: str,
    match_magnitude: bool,
) -> list[dict[str, Any]]:
    included = payload.get("included")
    if not isinstance(included, list):
        raise ReeRedataValidationError("REData payload 'included' must be a list")
    for item in included:
        if not isinstance(item, dict):
            continue
        attributes = item.get("attributes")
        if not isinstance(attributes, dict):
            continue
        matches = item.get("type") == series_type
        if match_magnitude:
            matches = matches or attributes.get("magnitude") == series_type
        if not matches:
            continue
        values = attributes.get("values")
        if not isinstance(values, list) or not values:
            raise ReeRedataValidationError(
                f"REData series {series_type!r} has no values"
            )
        parsed: list[dict[str, Any]] = []
        for value in values:
            if not isinstance(value, dict):
                raise ReeRedataValidationError(
                    f"REData series {series_type!r} contains a non-object value"
                )
            parsed.append(value)
        return parsed
    raise ReeRedataValidationError(f"REData payload is missing series {series_type!r}")


def _extract_carbon_intensity(payload: dict[str, Any]) -> dict[date, float]:
    values = _iter_series_values(
        payload,
        series_type=CO2_FACTOR_SERIES_TYPE,
        match_magnitude=True,
    )
    by_date: dict[date, float] = {}
    for raw in values:
        observed = _parse_iso_datetime(raw.get("datetime"), label="carbon datetime")
        tco2_per_mwh = _parse_number(raw.get("value"), label="carbon factor")
        gco2_per_kwh = round(tco2_per_mwh * 1000.0, 3)
        if not (_MIN_CARBON_G_PER_KWH < gco2_per_kwh <= _MAX_CARBON_G_PER_KWH):
            raise ReeRedataValidationError(
                f"Carbon intensity {gco2_per_kwh} gCO2/kWh is outside the "
                "plausible range"
            )
        by_date[observed.date()] = gco2_per_kwh
    if not by_date:
        raise ReeRedataValidationError("REData carbon payload has no daily values")
    return by_date


def _extract_spot_prices(
    payload: dict[str, Any],
) -> list[tuple[datetime, date, float]]:
    values = _iter_series_values(
        payload,
        series_type=SPOT_SERIES_TYPE,
        match_magnitude=False,
    )
    samples: list[tuple[datetime, date, float]] = []
    for raw in values:
        local_dt = _parse_iso_datetime(raw.get("datetime"), label="price datetime")
        price = _parse_number(raw.get("value"), label="spot price")
        if not (_MIN_PRICE_EUR_PER_MWH < price < _MAX_PRICE_EUR_PER_MWH):
            raise ReeRedataValidationError(
                f"Spot price {price} EUR/MWh is outside the plausible range"
            )
        samples.append((local_dt, local_dt.date(), price))
    if not samples:
        raise ReeRedataValidationError("REData price payload has no values")
    return samples


def _price_interval_minutes(samples: list[tuple[datetime, date, float]]) -> int:
    ordered = sorted(sample[0] for sample in samples)
    if len(ordered) < 2:
        return 60
    for earlier, later in itertools.pairwise(ordered):
        delta_seconds = (later - earlier).total_seconds()
        if delta_seconds > 0:
            minutes = round(delta_seconds / 60.0)
            if minutes > 0:
                return minutes
    return 60


def normalize_redata_payload(
    payload: dict[str, Any],
) -> tuple[GridCarbonHour, ...]:
    """Validate paired REData raw payloads and emit hourly mixed records.

    Carbon intensity is published per day; it is broadcast to each hourly
    bucket of that local (Europe/Madrid) date. Spot price samples (typically
    15-minute intervals) are averaged into the same hourly UTC bucket.
    """
    carbon_payload = payload.get("carbon")
    price_payload = payload.get("price")
    if not isinstance(carbon_payload, dict) or not isinstance(price_payload, dict):
        raise ReeRedataValidationError(
            "REData payload must contain 'carbon' and 'price' objects"
        )
    carbon_by_date = _extract_carbon_intensity(carbon_payload)
    samples = _extract_spot_prices(price_payload)
    interval_minutes = _price_interval_minutes(samples)

    buckets: dict[datetime, list[float]] = {}
    local_dates: dict[datetime, date] = {}
    for local_dt, local_date, price in samples:
        hour_utc = local_dt.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
        buckets.setdefault(hour_utc, []).append(price)
        local_dates.setdefault(hour_utc, local_date)

    records: list[GridCarbonHour] = []
    for hour_utc in sorted(buckets):
        local_date = local_dates[hour_utc]
        # Match against Madrid local date explicitly to stay correct when the
        # UTC date and peninsular local date straddle midnight.
        madrid_date = hour_utc.astimezone(_MADRID_TZ).date()
        carbon = carbon_by_date.get(madrid_date, carbon_by_date.get(local_date))
        if carbon is None:
            # Boundary hours outside the carbon publication window are dropped.
            continue
        prices = buckets[hour_utc]
        mean_price = round(sum(prices) / len(prices), 3)
        records.append(
            GridCarbonHour(
                timestamp_utc=hour_utc,
                carbon_date=madrid_date,
                carbon_intensity_gco2_kwh=carbon,
                electricity_price_eur_mwh=mean_price,
                carbon_resolution_hours=24,
                price_interval_minutes=interval_minutes,
            )
        )
    if len(records) < _MIN_HOURS:
        raise ReeRedataValidationError(
            f"REData payload yielded {len(records)} hourly records; "
            f"expected at least {_MIN_HOURS}"
        )
    return tuple(records)


class ReeRedataClient:
    """Fetch paired REData grid carbon and spot price data live or offline."""

    def __init__(
        self,
        *,
        snapshot_dir: Path = DEFAULT_SNAPSHOT_DIR,
        transport: httpx.BaseTransport | None = None,
        timeout_seconds: float = 30.0,
        max_attempts: int = 3,
        backoff_base_seconds: float = 0.25,
        sleep: Callable[[float], None] = time.sleep,
        persist_snapshots: bool = True,
        base_url: str = REE_BASE_URL,
    ) -> None:
        """Configure snapshot storage, endpoint base URL and retry policy."""
        if max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        self._snapshot_dir = snapshot_dir
        self._transport = transport
        self._timeout_seconds = timeout_seconds
        self._max_attempts = max_attempts
        self._backoff_base_seconds = backoff_base_seconds
        self._sleep = sleep
        self._persist_snapshots = persist_snapshots
        self._base_url = base_url.rstrip("/")

    def fetch(
        self,
        mode: ExternalFeedsMode = "snapshot",
        *,
        end_date: date | None = None,
        lookback_days: int = _DEFAULT_LOOKBACK_DAYS,
    ) -> RedataFeedSnapshot:
        """Fetch in ``live`` mode with snapshot fallback, or offline snapshot."""
        if mode == "snapshot":
            return self._fetch_snapshot(
                requested_mode="snapshot",
                degraded=False,
                attempts=0,
                error=None,
            )
        try:
            return self._fetch_live(end_date=end_date, lookback_days=lookback_days)
        except ReeRedataError as live_error:
            attempts = (
                live_error.attempts
                if isinstance(live_error, ReeRedataFetchError)
                else 0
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
            except ReeRedataError as snapshot_error:
                raise ReeRedataError(
                    f"Live fetch for {FEED_NAME} failed ({live_error}) and "
                    f"snapshot fallback failed ({snapshot_error})"
                ) from live_error

    def _fetch_live(
        self, *, end_date: date | None, lookback_days: int
    ) -> RedataFeedSnapshot:
        if lookback_days < 1:
            raise ValueError("lookback_days must be at least 1")
        window_end = end_date or (datetime.now(tz=UTC).date() - timedelta(days=1))
        window_start = window_end - timedelta(days=lookback_days - 1)
        start_value = f"{window_start.isoformat()}T00:00"
        end_value = f"{window_end.isoformat()}T23:59"
        carbon_url = f"{self._base_url}{CARBON_PATH}"
        price_url = f"{self._base_url}{PRICE_PATH}"
        with httpx.Client(
            timeout=self._timeout_seconds,
            transport=self._transport,
            follow_redirects=True,
            headers={"Accept": "application/json", "User-Agent": _USER_AGENT},
        ) as client:
            carbon_payload, carbon_attempts = self._get_json(
                client,
                carbon_url,
                params={
                    "start_date": start_value,
                    "end_date": end_value,
                    "time_trunc": "day",
                },
            )
            price_payload, price_attempts = self._get_json(
                client,
                price_url,
                params={
                    "start_date": start_value,
                    "end_date": end_value,
                    "time_trunc": "hour",
                },
            )
        attempts = carbon_attempts + price_attempts
        payload: dict[str, Any] = {
            "carbon": carbon_payload,
            "price": price_payload,
            "window": {
                "start_date": window_start.isoformat(),
                "end_date": window_end.isoformat(),
            },
        }
        fetched_at = datetime.now(tz=UTC)
        try:
            records = normalize_redata_payload(payload)
        except (
            ReeRedataValidationError,
            ValidationError,
            ValueError,
            KeyError,
            TypeError,
        ) as exc:
            raise ReeRedataFetchError(
                f"Invalid live payload for {FEED_NAME}: {exc}",
                attempts=attempts,
            ) from exc
        entry = self._persist_live_snapshot(
            payload=payload,
            fetched_at=fetched_at,
            source_date=window_end.isoformat(),
        )
        return RedataFeedSnapshot(
            feed=FEED_NAME,
            requested_mode="live",
            mode="live",
            degraded=False,
            attempts=attempts,
            source_url=SOURCE_URL,
            fetched_at=entry.fetched_at,
            snapshot_sha256=entry.sha256,
            records=records,
        )

    def _get_json(
        self,
        client: httpx.Client,
        url: str,
        *,
        params: dict[str, str],
    ) -> tuple[dict[str, Any], int]:
        last_error: Exception | None = None
        for attempt in range(1, self._max_attempts + 1):
            try:
                response = client.get(url, params=params)
                response.raise_for_status()
                payload = response.json()
                if not isinstance(payload, dict):
                    raise ReeRedataValidationError(
                        f"Expected JSON object from {url}, got {type(payload).__name__}"
                    )
                return payload, attempt
            except (httpx.HTTPError, ValueError, ReeRedataValidationError) as exc:
                last_error = exc
                if attempt < self._max_attempts:
                    delay = self._backoff_base_seconds * (2 ** (attempt - 1))
                    logger.warning(
                        "HTTP attempt %d/%d failed for %s (%s); retrying in %.2fs",
                        attempt,
                        self._max_attempts,
                        url,
                        exc,
                        delay,
                    )
                    self._sleep(delay)
        raise ReeRedataFetchError(
            f"GET {url} failed after {self._max_attempts} attempts: {last_error}",
            attempts=self._max_attempts,
        ) from last_error

    def _persist_live_snapshot(
        self,
        *,
        payload: dict[str, Any],
        fetched_at: datetime,
        source_date: str | None,
    ) -> SnapshotEntry:
        if not self._persist_snapshots:
            envelope = SnapshotEnvelope(
                feed=FEED_NAME,
                fetched_at=fetched_at,
                source_url=SOURCE_URL,
                payload=payload,
            )
            data = _serialize_envelope(envelope)
            return SnapshotEntry(
                feed=FEED_NAME,
                filename=SNAPSHOT_FILENAME,
                sha256=_sha256_bytes(data),
                bytes=len(data),
                source_url=SOURCE_URL,
                fetched_at=fetched_at,
                source_date=source_date,
            )
        return _write_snapshot(
            snapshot_dir=self._snapshot_dir,
            payload=payload,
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
    ) -> RedataFeedSnapshot:
        envelope, entry = _load_snapshot(snapshot_dir=self._snapshot_dir)
        try:
            records = normalize_redata_payload(envelope.payload)
        except (
            ReeRedataValidationError,
            ValidationError,
            ValueError,
            KeyError,
            TypeError,
        ) as exc:
            raise ReeRedataValidationError(
                f"Invalid snapshot payload for {FEED_NAME}: {exc}"
            ) from exc
        return RedataFeedSnapshot(
            feed=FEED_NAME,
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


def build_grid_carbon_rows(
    snapshot: RedataFeedSnapshot, *, ingested_at: datetime
) -> list[dict[str, object]]:
    """Build Bronze row dicts for REData grid carbon and spot prices."""
    rows: list[dict[str, object]] = []
    for record in snapshot.records:
        rows.append(
            {
                "timestamp_utc": record.timestamp_utc,
                "carbon_date": record.carbon_date,
                "carbon_intensity_gco2_kwh": record.carbon_intensity_gco2_kwh,
                "electricity_price_eur_mwh": record.electricity_price_eur_mwh,
                "carbon_resolution_hours": record.carbon_resolution_hours,
                "price_interval_minutes": record.price_interval_minutes,
                "source": SOURCE,
                "source_url": snapshot.source_url,
                "requested_mode": snapshot.requested_mode,
                "fetch_mode": snapshot.mode,
                "degraded": snapshot.degraded,
                "snapshot_sha256": snapshot.snapshot_sha256,
                "fetched_at": snapshot.fetched_at,
                "ingested_at": ingested_at,
            }
        )
    return rows


def ingest_grid_carbon_feed(
    settings: Settings,
    *,
    mode: ExternalFeedsMode | None = None,
    snapshot_dir: Path = DEFAULT_SNAPSHOT_DIR,
    transport: httpx.BaseTransport | None = None,
    timeout_seconds: float = 30.0,
    max_attempts: int = 3,
    backoff_base_seconds: float = 0.25,
    sleep: Callable[[float], None] = time.sleep,
) -> GridCarbonBronzeStatus:
    """Fetch REData carbon/price data and write Bronze ``external_grid_carbon_raw``."""
    requested_mode: ExternalFeedsMode = mode or settings.external_feeds_mode
    ingested_at = datetime.now(tz=UTC)
    client = ReeRedataClient(
        snapshot_dir=snapshot_dir,
        transport=transport,
        timeout_seconds=timeout_seconds,
        max_attempts=max_attempts,
        backoff_base_seconds=backoff_base_seconds,
        sleep=sleep,
    )
    snapshot = client.fetch(requested_mode)
    bronze_dir = settings.delta_bronze_dir
    bronze_dir.mkdir(parents=True, exist_ok=True)
    table_path = bronze_dir / GRID_CARBON_TABLE
    rows = build_grid_carbon_rows(snapshot, ingested_at=ingested_at)
    table = pa.Table.from_pylist(rows, schema=GRID_CARBON_SCHEMA)
    write_deltalake(
        str(table_path),
        table,
        mode="overwrite",
        schema_mode="overwrite",
    )
    return GridCarbonBronzeStatus(
        feed=FEED_NAME,
        table=GRID_CARBON_TABLE,
        table_path=str(table_path),
        row_count=len(rows),
        requested_mode=snapshot.requested_mode,
        mode=snapshot.mode,
        degraded=snapshot.degraded,
        snapshot_sha256=snapshot.snapshot_sha256,
        source_url=snapshot.source_url,
        fetched_at=snapshot.fetched_at,
        error=snapshot.error,
    )
