"""Environment doctor: smoke-check toolchain, Postgres, MLflow and Delta.

Run with ``make doctor`` (or ``uv run python -m control_tower.doctor``). Every
check is independent and reports a clear pass/fail line; the process exits
non-zero when any required service or capability is unavailable.
"""

from __future__ import annotations

import logging
import shutil
import sys
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import psycopg
import pyarrow as pa
from deltalake import DeltaTable, write_deltalake
from pydantic import ValidationError

from control_tower.config import Settings
from control_tower.db.postgres import connect

logger = logging.getLogger(__name__)

_REQUIRED_SCHEMA_TABLES: tuple[tuple[str, str], ...] = (
    ("erp", "customers"),
    ("erp", "orders"),
    ("erp", "shipments"),
    ("erp", "allocations"),
    ("erp", "inventory"),
    ("erp", "execution_ledger"),
    ("rag", "contract_chunks"),
)
_MIN_PYTHON = (3, 12)
_MIN_MLFLOW_MAJOR = 3
_HTTP_TIMEOUT_SECONDS = 3.0


@dataclass(frozen=True, slots=True)
class CheckResult:
    """Outcome of a single doctor probe."""

    name: str
    ok: bool
    detail: str


CheckFunction = Callable[[Settings], CheckResult]


def _database_target(database_url: str) -> str:
    """Return a credential-free ``host:port/db`` description of a DSN."""
    parts = urlsplit(database_url)
    host = parts.hostname or "localhost"
    port = parts.port or 5432
    database = parts.path.lstrip("/") or "?"
    return f"{host}:{port}/{database}"


def check_toolchain(_settings: Settings) -> CheckResult:
    """Verify Python 3.12+, uv and docker CLIs are available."""
    python_version = ".".join(str(part) for part in sys.version_info[:3])
    missing: list[str] = []
    if sys.version_info[:2] < _MIN_PYTHON:
        missing.append(
            f"Python >= {_MIN_PYTHON[0]}.{_MIN_PYTHON[1]} (found {python_version})"
        )
    for executable in ("uv", "docker"):
        if shutil.which(executable) is None:
            missing.append(f"{executable} not on PATH")
    if missing:
        return CheckResult(
            name="toolchain",
            ok=False,
            detail="; ".join(missing),
        )
    return CheckResult(
        name="toolchain",
        ok=True,
        detail=f"Python {python_version}, uv and docker available",
    )


def check_postgres(settings: Settings) -> CheckResult:
    """Verify the configured PostgreSQL server accepts connections."""
    target = _database_target(settings.database_url)
    try:
        with connect(settings.database_url, autocommit=True, connect_timeout=3) as conn:
            row = conn.execute("SHOW server_version").fetchone()
    except (RuntimeError, psycopg.Error) as exc:
        return CheckResult(
            name="postgres",
            ok=False,
            detail=f"cannot connect to {target}: {exc}",
        )
    server_version = str(row[0]) if row else "unknown"
    return CheckResult(
        name="postgres",
        ok=True,
        detail=f"connected to {target} (PostgreSQL {server_version})",
    )


def check_pgvector(settings: Settings) -> CheckResult:
    """Verify the ``vector`` extension is installed in PostgreSQL."""
    target = _database_target(settings.database_url)
    try:
        with connect(settings.database_url, autocommit=True, connect_timeout=3) as conn:
            row = conn.execute(
                "SELECT extversion FROM pg_extension WHERE extname = 'vector'"
            ).fetchone()
    except (RuntimeError, psycopg.Error) as exc:
        return CheckResult(
            name="pgvector",
            ok=False,
            detail=f"cannot inspect {target}: {exc}",
        )
    if row is None:
        return CheckResult(
            name="pgvector",
            ok=False,
            detail="extension 'vector' is not installed (run migrations)",
        )
    return CheckResult(
        name="pgvector",
        ok=True,
        detail=f"extension 'vector' {row[0]} installed",
    )


def check_schema(settings: Settings) -> CheckResult:
    """Verify required ``erp.*`` and ``rag.*`` tables exist."""
    target = _database_target(settings.database_url)
    try:
        with connect(settings.database_url, autocommit=True, connect_timeout=3) as conn:
            rows = conn.execute(
                "SELECT table_schema, table_name FROM information_schema.tables "
                "WHERE table_schema IN ('erp', 'rag') "
                "AND table_type = 'BASE TABLE'"
            ).fetchall()
    except (RuntimeError, psycopg.Error) as exc:
        return CheckResult(
            name="schema",
            ok=False,
            detail=f"cannot inspect {target}: {exc}",
        )
    present = {(str(row[0]), str(row[1])) for row in rows}
    missing = [
        f"{schema}.{table}"
        for schema, table in _REQUIRED_SCHEMA_TABLES
        if (schema, table) not in present
    ]
    if missing:
        return CheckResult(
            name="schema",
            ok=False,
            detail=f"missing tables: {', '.join(missing)} (run migrations)",
        )
    return CheckResult(
        name="schema",
        ok=True,
        detail=(f"{len(_REQUIRED_SCHEMA_TABLES)} required erp/rag tables present"),
    )


def check_mlflow(settings: Settings) -> CheckResult:
    """Verify an MLflow 3.x tracking server answers health and version."""
    base_url = settings.mlflow_tracking_uri.rstrip("/")
    if not base_url.startswith(("http://", "https://")):
        return CheckResult(
            name="mlflow",
            ok=False,
            detail=f"tracking URI must be http(s): {base_url}",
        )
    try:
        with httpx.Client(
            timeout=_HTTP_TIMEOUT_SECONDS, follow_redirects=True
        ) as client:
            health = client.get(f"{base_url}/health")
            health.raise_for_status()
            version_response = client.get(f"{base_url}/version")
            version_response.raise_for_status()
            version = version_response.text.strip()
    except httpx.HTTPError as exc:
        return CheckResult(
            name="mlflow",
            ok=False,
            detail=f"server unreachable at {base_url}: {exc}",
        )
    try:
        major = int(version.split(".", 1)[0])
    except ValueError:
        return CheckResult(
            name="mlflow",
            ok=False,
            detail=f"cannot parse MLflow version {version!r} from {base_url}",
        )
    if major < _MIN_MLFLOW_MAJOR:
        return CheckResult(
            name="mlflow",
            ok=False,
            detail=(
                f"MLflow {version} at {base_url}; "
                f"version {_MIN_MLFLOW_MAJOR}.x required"
            ),
        )
    return CheckResult(
        name="mlflow",
        ok=True,
        detail=f"MLflow {version} healthy at {base_url}",
    )


def check_delta(settings: Settings) -> CheckResult:
    """Verify local Delta write access by committing a probe table."""
    root = settings.delta_root
    try:
        root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=root, prefix=".doctor-") as temp_dir:
            table_path = Path(temp_dir) / "probe"
            write_deltalake(
                str(table_path),
                pa.table({"probe_id": [1]}),
                mode="overwrite",
            )
            delta_table = DeltaTable(str(table_path))
            version = delta_table.version()
            log_files = sorted((table_path / "_delta_log").glob("*.json"))
            if version != 0 or not log_files:
                return CheckResult(
                    name="delta",
                    ok=False,
                    detail=(
                        f"probe table at {table_path} lacks _delta_log commit "
                        f"(version={version})"
                    ),
                )
    except Exception as exc:
        return CheckResult(
            name="delta",
            ok=False,
            detail=f"cannot write Delta table under {root}: "
            f"{type(exc).__name__}: {exc}",
        )
    return CheckResult(
        name="delta",
        ok=True,
        detail=f"local Delta write OK at {root.resolve()} (probe commit v0)",
    )


DEFAULT_CHECKS: tuple[CheckFunction, ...] = (
    check_toolchain,
    check_postgres,
    check_pgvector,
    check_schema,
    check_mlflow,
    check_delta,
)


def _check_name(check: CheckFunction) -> str:
    return check.__name__.removeprefix("check_")


def run_doctor(
    settings: Settings,
    checks: Sequence[CheckFunction] = DEFAULT_CHECKS,
) -> list[CheckResult]:
    """Run every probe, isolating unexpected exceptions into failed results."""
    results: list[CheckResult] = []
    for check in checks:
        try:
            results.append(check(settings))
        except Exception as exc:
            results.append(
                CheckResult(
                    name=_check_name(check),
                    ok=False,
                    detail=f"unexpected error: {type(exc).__name__}: {exc}",
                )
            )
    return results


def format_results(results: Sequence[CheckResult]) -> list[str]:
    """Render one diagnostic line per probe result."""
    lines: list[str] = []
    for result in results:
        status = "PASS" if result.ok else "FAIL"
        lines.append(f"[{status}] {result.name}: {result.detail}")
    passed = sum(1 for result in results if result.ok)
    failed = len(results) - passed
    lines.append(f"Summary: {passed} passed, {failed} failed")
    return lines


def exit_code(results: Sequence[CheckResult]) -> int:
    """Return 0 only when at least one probe ran and all probes passed."""
    if not results:
        return 1
    return 0 if all(result.ok for result in results) else 1


def main(checks: Sequence[CheckFunction] | None = None) -> int:
    """CLI entry point for the doctor command."""
    logging.basicConfig(level=logging.INFO, format="%(message)s", force=True)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logger.info("== Control Tower doctor ==")
    try:
        settings = Settings()
    except ValidationError as exc:
        logger.info("[FAIL] config: %s", exc)
        return 1
    results = run_doctor(settings, DEFAULT_CHECKS if checks is None else checks)
    for line in format_results(results):
        logger.info(line)
    return exit_code(results)


if __name__ == "__main__":
    raise SystemExit(main())
