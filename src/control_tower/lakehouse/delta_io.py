"""Explicit versioned Delta Lake writer and ``VERSION AS OF`` reader (D2, F1-04).

Every Bronze table is committed with an explicit expected version (``v0``,
``v1``, ``v2``) so the ``_delta_log`` contains deterministic versioned JSON
commits (standard 20-digit names ``00000000000000000000.json`` ...). Readers
can inspect any historical snapshot through Delta Time Travel without
recomputing upstream data.
"""

from __future__ import annotations

import fcntl
import json
import re
from collections import Counter, defaultdict
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, time
from pathlib import Path
from typing import Any

import pyarrow as pa
from deltalake import DeltaTable, write_deltalake

_LOG_FILE_PATTERN = re.compile(r"^(\d{20})\.json$")
_TABLE_NAME_PATTERN = re.compile(r"^[a-z0-9_]+$")


class DeltaVersionError(RuntimeError):
    """Raised when a Delta table commit would skip or rewrite a version."""


@dataclass(frozen=True, slots=True)
class DeltaCommit:
    """Metadata for one explicit Delta commit written to ``_delta_log``."""

    table_name: str
    version: int
    table_path: str
    log_file: str
    row_count: int


@dataclass(frozen=True, slots=True)
class DeltaTableDiff:
    """Row-level difference between two versions of a Delta table."""

    table_name: str
    from_version: int
    to_version: int
    rows_before: int
    rows_after: int
    added_rows: tuple[dict[str, Any], ...]
    removed_rows: tuple[dict[str, Any], ...]
    changed_keys: tuple[str, ...]


def delta_log_versions(table_path: Path) -> tuple[int, ...]:
    """Return the sorted Delta commit versions present in ``_delta_log``."""
    log_dir = table_path / "_delta_log"
    if not log_dir.is_dir():
        return ()
    versions: list[int] = []
    for entry in sorted(log_dir.iterdir()):
        match = _LOG_FILE_PATTERN.match(entry.name)
        if match and entry.is_file():
            versions.append(int(match.group(1)))
    return tuple(sorted(versions))


def table_version(table_path: Path) -> int:
    """Return the latest committed Delta version of an existing table."""
    versions = delta_log_versions(table_path)
    if not versions:
        msg = f"Delta table at {table_path} has no _delta_log commits"
        raise FileNotFoundError(msg)
    return versions[-1]


@contextmanager
def _table_write_lock(table_path: Path) -> Iterator[None]:
    """Serialize check-then-commit writers for one Delta table."""
    log_dir = table_path / "_delta_log"
    log_dir.mkdir(parents=True, exist_ok=True)
    lock_path = log_dir / ".write.lock"
    with lock_path.open("a+") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def write_table_version(
    table_path: Path,
    table: pa.Table,
    *,
    expected_version: int,
    table_name: str | None = None,
) -> DeltaCommit:
    """Commit ``table`` at an explicitly expected Delta version.

    Args:
        table_path: Target table directory.
        table: PyArrow table to commit as the full table snapshot.
        expected_version: Exact version the commit must produce (0, 1, 2, ...).
        table_name: Optional logical table name for the returned metadata.

    Returns:
        Metadata describing the written commit.

    Raises:
        DeltaVersionError: If the commit would not advance the log exactly one
            version or would overwrite an existing log.
    """
    if expected_version < 0:
        raise DeltaVersionError(
            f"Expected version must be non-negative, got {expected_version}"
        )
    table_path.mkdir(parents=True, exist_ok=True)
    with _table_write_lock(table_path):
        current = delta_log_versions(table_path)
        current_latest = current[-1] if current else None
        if current_latest is None:
            if expected_version != 0:
                raise DeltaVersionError(
                    f"Cannot write v{expected_version} to empty table "
                    f"{table_path}; expected v0"
                )
        elif expected_version != current_latest + 1:
            raise DeltaVersionError(
                f"Cannot write v{expected_version} to {table_path}; "
                f"current version is v{current_latest} (expected "
                f"v{current_latest + 1})"
            )

        write_deltalake(
            str(table_path),
            table,
            mode="overwrite",
        )
        actual = table_version(table_path)
        if actual != expected_version:
            raise DeltaVersionError(
                f"Delta commit at {table_path} produced v{actual}, "
                f"expected v{expected_version}"
            )
    log_file = table_path / "_delta_log" / f"{expected_version:020d}.json"
    return DeltaCommit(
        table_name=table_name or table_path.name,
        version=expected_version,
        table_path=str(table_path),
        log_file=str(log_file),
        row_count=table.num_rows,
    )


def write_versioned_tables(
    bronze_dir: Path,
    tables: Mapping[str, pa.Table],
    *,
    expected_version: int,
) -> tuple[DeltaCommit, ...]:
    """Commit every named Bronze table at the same explicit lakehouse version."""
    commits: list[DeltaCommit] = []
    for table_name in sorted(tables):
        if not _TABLE_NAME_PATTERN.match(table_name):
            raise ValueError(f"Invalid Bronze table name: {table_name!r}")
        commits.append(
            write_table_version(
                bronze_dir / table_name,
                tables[table_name],
                expected_version=expected_version,
                table_name=table_name,
            )
        )
    return tuple(commits)


def append_table_rows(
    table_path: Path,
    table: pa.Table,
    *,
    table_name: str | None = None,
) -> DeltaCommit:
    """Append ``table`` rows as the next Delta commit (creating v0 if needed)."""
    table_path.mkdir(parents=True, exist_ok=True)
    with _table_write_lock(table_path):
        current = delta_log_versions(table_path)
        expected_version = 0 if not current else current[-1] + 1
        write_deltalake(
            str(table_path),
            table,
            mode="append" if current else "overwrite",
        )
        actual = table_version(table_path)
        if actual != expected_version:
            raise DeltaVersionError(
                f"Delta append at {table_path} produced v{actual}, "
                f"expected v{expected_version}"
            )
    log_file = table_path / "_delta_log" / f"{actual:020d}.json"
    return DeltaCommit(
        table_name=table_name or table_path.name,
        version=actual,
        table_path=str(table_path),
        log_file=str(log_file),
        row_count=table.num_rows,
    )


def read_table_version(table_path: Path, version: int | None = None) -> pa.Table:
    """Read a Delta table at a specific version (``VERSION AS OF``) or latest."""
    if not (table_path / "_delta_log").is_dir():
        raise FileNotFoundError(f"Delta table not found at {table_path}")
    delta_table = (
        DeltaTable(str(table_path), version=version)
        if version is not None
        else DeltaTable(str(table_path))
    )
    return delta_table.to_pyarrow_table(engine="datafusion")


def read_bronze_version(
    bronze_dir: Path,
    version: int,
) -> dict[str, pa.Table]:
    """Read all Delta tables under ``bronze_dir`` as of ``version``."""
    if not bronze_dir.is_dir():
        raise FileNotFoundError(f"Bronze directory not found at {bronze_dir}")
    tables: dict[str, pa.Table] = {}
    for entry in sorted(bronze_dir.iterdir()):
        if entry.is_dir() and (entry / "_delta_log").is_dir():
            tables[entry.name] = read_table_version(entry, version=version)
    return tables


def _json_safe(value: Any) -> Any:
    """Normalize Arrow/Python values into deterministic JSON-compatible values."""
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return value


def _canonical_row(row: Mapping[str, Any]) -> str:
    """Serialize a normalized row into a canonical string for multiset diffs."""
    return json.dumps(
        _json_safe(dict(row)),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _key_token(key: Sequence[Any]) -> str:
    """Render a row key tuple as a stable string identifier."""
    return ":".join(str(_json_safe(part)) for part in key)


def diff_table_versions(
    table_path: Path,
    from_version: int,
    to_version: int,
    *,
    key_columns: Sequence[str] = (),
) -> DeltaTableDiff:
    """Compute a deterministic row-level diff between two Delta versions.

    Added and removed rows are reported as multisets, so duplicate rows are
    preserved. When ``key_columns`` identify unique rows, rows whose key is
    present in both snapshots with different content are also reported in
    ``changed_keys``.
    """
    before_table = read_table_version(table_path, version=from_version)
    after_table = read_table_version(table_path, version=to_version)
    return diff_tables(
        table_path.name,
        before_table,
        after_table,
        from_version=from_version,
        to_version=to_version,
        key_columns=key_columns,
    )


def diff_tables(
    table_name: str,
    before_table: pa.Table,
    after_table: pa.Table,
    *,
    from_version: int,
    to_version: int,
    key_columns: Sequence[str] = (),
) -> DeltaTableDiff:
    """Compute a deterministic row-level diff between two in-memory snapshots."""
    before_rows = [_json_safe(row) for row in before_table.to_pylist()]
    after_rows = [_json_safe(row) for row in after_table.to_pylist()]

    before_counter = Counter(_canonical_row(row) for row in before_rows)
    after_counter = Counter(_canonical_row(row) for row in after_rows)
    added_counter = after_counter - before_counter
    removed_counter = before_counter - after_counter

    added_rows = tuple(json.loads(token) for token in sorted(added_counter.elements()))
    removed_rows = tuple(
        json.loads(token) for token in sorted(removed_counter.elements())
    )

    changed_keys: list[str] = []
    if key_columns:
        before_by_key: dict[str, list[str]] = defaultdict(list)
        after_by_key: dict[str, list[str]] = defaultdict(list)
        for row in before_rows:
            row_key = tuple(row.get(column) for column in key_columns)
            before_by_key[_key_token(row_key)].append(_canonical_row(row))
        for row in after_rows:
            row_key = tuple(row.get(column) for column in key_columns)
            after_by_key[_key_token(row_key)].append(_canonical_row(row))
        for token in sorted(set(before_by_key) & set(after_by_key)):
            if sorted(before_by_key[token]) != sorted(after_by_key[token]):
                changed_keys.append(token)

    return DeltaTableDiff(
        table_name=table_name,
        from_version=from_version,
        to_version=to_version,
        rows_before=before_table.num_rows,
        rows_after=after_table.num_rows,
        added_rows=added_rows,
        removed_rows=removed_rows,
        changed_keys=tuple(changed_keys),
    )
