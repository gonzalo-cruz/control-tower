"""SHA-256 manifest and fallback snapshot store for external feeds (D14).

Each snapshot is a canonical JSON envelope written atomically under
``data/external/snapshots/``. The manifest records the SHA-256 of the exact
file bytes so Replay, CI and Force Majeure notices can verify telemetry
provenance and fail closed on tampering.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .errors import SnapshotIntegrityError, SnapshotNotFoundError

logger = logging.getLogger(__name__)

DEFAULT_SNAPSHOT_DIR = Path("data/external/snapshots")
MANIFEST_FILENAME = "manifest.json"
LOCK_FILENAME = ".manifest.lock"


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


def _manifest_path(snapshot_dir: Path) -> Path:
    return snapshot_dir / MANIFEST_FILENAME


@contextmanager
def _manifest_lock(snapshot_dir: Path) -> Iterator[None]:
    """Serialize manifest read-modify-write cycles across concurrent writers."""
    snapshot_dir.mkdir(parents=True, exist_ok=True)
    lock_path = snapshot_dir / LOCK_FILENAME
    with lock_path.open("a+", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def load_manifest(snapshot_dir: Path = DEFAULT_SNAPSHOT_DIR) -> SnapshotManifest:
    """Load the snapshot manifest, returning an empty manifest when absent."""
    path = _manifest_path(snapshot_dir)
    if not path.exists():
        return SnapshotManifest()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return SnapshotManifest.model_validate(raw)
    except (OSError, json.JSONDecodeError, ValidationError, TypeError) as exc:
        raise SnapshotIntegrityError(
            f"Invalid snapshot manifest {path}: {exc}"
        ) from exc


def _save_manifest(manifest: SnapshotManifest, snapshot_dir: Path) -> None:
    snapshot_dir.mkdir(parents=True, exist_ok=True)
    path = _manifest_path(snapshot_dir)
    temp_path = path.with_suffix(".json.tmp")
    rendered = json.dumps(
        manifest.model_dump(mode="json"),
        ensure_ascii=False,
        indent=2,
        sort_keys=True,
    )
    temp_path.write_text(rendered + "\n", encoding="utf-8")
    temp_path.replace(path)


def serialize_envelope(envelope: SnapshotEnvelope) -> bytes:
    """Serialize a snapshot envelope to canonical UTF-8 JSON bytes."""
    return json.dumps(
        envelope.model_dump(mode="json"),
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")


def write_snapshot(
    *,
    snapshot_dir: Path,
    feed: str,
    filename: str,
    payload: dict[str, Any],
    source_url: str,
    fetched_at: datetime | None = None,
    source_date: str | None = None,
) -> SnapshotEntry:
    """Persist a canonical snapshot file atomically and update its manifest."""
    timestamp = fetched_at or datetime.now(tz=UTC)
    envelope = SnapshotEnvelope(
        feed=feed,
        fetched_at=timestamp,
        source_url=source_url,
        payload=payload,
    )
    data = serialize_envelope(envelope)
    entry = SnapshotEntry(
        feed=feed,
        filename=filename,
        sha256=sha256_bytes(data),
        bytes=len(data),
        source_url=source_url,
        fetched_at=timestamp,
        source_date=source_date,
    )
    with _manifest_lock(snapshot_dir):
        manifest = load_manifest(snapshot_dir)
        path = snapshot_dir / filename
        temp_path = path.with_suffix(path.suffix + ".tmp")
        temp_path.write_bytes(data)
        temp_path.replace(path)
        manifest.snapshots[filename] = entry
        _save_manifest(manifest, snapshot_dir)
    logger.info("Persisted snapshot %s (%s)", filename, entry.sha256[:12])
    return entry


def load_snapshot(
    *,
    snapshot_dir: Path,
    feed: str,
    filename: str,
) -> tuple[SnapshotEnvelope, SnapshotEntry]:
    """Load and verify a snapshot against its manifest SHA-256 digest."""
    path = snapshot_dir / filename
    if not path.exists():
        raise SnapshotNotFoundError(
            f"Snapshot file {path} for feed {feed!r} does not exist"
        )
    manifest = load_manifest(snapshot_dir)
    entry = manifest.snapshots.get(filename)
    if entry is None:
        raise SnapshotIntegrityError(
            f"Snapshot {filename!r} is not registered in {MANIFEST_FILENAME}"
        )
    actual_sha256 = sha256_file(path)
    if actual_sha256 != entry.sha256:
        raise SnapshotIntegrityError(
            f"Snapshot {filename!r} SHA-256 mismatch: "
            f"expected {entry.sha256}, got {actual_sha256}"
        )
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        envelope = SnapshotEnvelope.model_validate(raw)
    except (OSError, json.JSONDecodeError, ValidationError, TypeError) as exc:
        raise SnapshotIntegrityError(f"Invalid snapshot payload {path}: {exc}") from exc
    if envelope.feed != feed:
        raise SnapshotIntegrityError(
            f"Snapshot {filename!r} belongs to feed {envelope.feed!r}, not {feed!r}"
        )
    return envelope, entry


def verify_all_snapshots(
    snapshot_dir: Path = DEFAULT_SNAPSHOT_DIR,
) -> list[SnapshotEntry]:
    """Verify every manifest entry exists and matches its recorded digest."""
    manifest = load_manifest(snapshot_dir)
    verified: list[SnapshotEntry] = []
    for filename, entry in sorted(manifest.snapshots.items()):
        path = snapshot_dir / filename
        if not path.exists():
            raise SnapshotNotFoundError(f"Missing snapshot listed in manifest: {path}")
        actual = sha256_file(path)
        if actual != entry.sha256:
            raise SnapshotIntegrityError(
                f"Snapshot {filename!r} SHA-256 mismatch: "
                f"expected {entry.sha256}, got {actual}"
            )
        verified.append(entry)
    return verified
