"""Zero-key public Iberian telemetry connectors and Bronze ingestion (D14)."""

from .bronze import (
    BronzeIngestReport,
    FeedBronzeStatus,
    ingest_external_feeds,
)
from .errors import (
    ExternalFeedError,
    FeedFetchError,
    FeedValidationError,
    SnapshotIntegrityError,
    SnapshotNotFoundError,
)
from .miteco import MitecoFuelClient
from .models import (
    FeedSnapshot,
    LineStringGeometry,
    OsrmRoute,
    ProvinceFuelPrice,
    WeatherObservation,
)
from .open_meteo import OpenMeteoClient
from .osrm import OsrmRouteClient
from .refresh import (
    refresh_all_snapshots,
    refresh_miteco_historical_snapshot,
)
from .snapshots import (
    DEFAULT_SNAPSHOT_DIR,
    SnapshotEntry,
    SnapshotEnvelope,
    SnapshotManifest,
    load_snapshot,
    verify_all_snapshots,
    write_snapshot,
)

__all__ = [
    "DEFAULT_SNAPSHOT_DIR",
    "BronzeIngestReport",
    "ExternalFeedError",
    "FeedBronzeStatus",
    "FeedFetchError",
    "FeedSnapshot",
    "FeedValidationError",
    "LineStringGeometry",
    "MitecoFuelClient",
    "OpenMeteoClient",
    "OsrmRoute",
    "OsrmRouteClient",
    "ProvinceFuelPrice",
    "SnapshotEntry",
    "SnapshotEnvelope",
    "SnapshotIntegrityError",
    "SnapshotManifest",
    "SnapshotNotFoundError",
    "WeatherObservation",
    "ingest_external_feeds",
    "load_snapshot",
    "refresh_all_snapshots",
    "refresh_miteco_historical_snapshot",
    "verify_all_snapshots",
    "write_snapshot",
]
