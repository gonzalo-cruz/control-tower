"""PostgreSQL access layer (psycopg 3) and idempotent SQL migrations.

The migration runner applies every ``*.sql`` file under ``db/migrations`` in
lexicographic order, records its SHA-256 in ``public.schema_migrations`` and is
safe to invoke repeatedly. The SQL files themselves are also idempotent so
re-executing them outside the runner does not fail or duplicate objects.
"""

from __future__ import annotations

import hashlib
import logging
import os
from pathlib import Path
from typing import Any

import psycopg

logger = logging.getLogger(__name__)

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"
MIGRATION_LOCK_KEY = "control_tower.schema_migrations"

_CREATE_SCHEMA_MIGRATIONS = """
CREATE TABLE IF NOT EXISTS public.schema_migrations (
    migration_id TEXT PRIMARY KEY,
    sha256 CHAR(64) NOT NULL,
    applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
)
"""


def get_database_url(database_url: str | None = None) -> str:
    """Resolve the PostgreSQL URL from an argument or ``DATABASE_URL``.

    Args:
        database_url: Explicit connection URL; falls back to ``DATABASE_URL``.

    Returns:
        The resolved PostgreSQL connection URL.

    Raises:
        RuntimeError: If neither an explicit URL nor ``DATABASE_URL`` is set.
    """
    url = database_url or os.environ.get("DATABASE_URL")
    if not url:
        msg = "DATABASE_URL is not set and no database_url was provided"
        raise RuntimeError(msg)
    return url


def connect(
    database_url: str | None = None,
    *,
    autocommit: bool = False,
    connect_timeout: int = 5,
) -> psycopg.Connection[Any]:
    """Open a psycopg 3 connection using ``DATABASE_URL`` or an explicit URL.

    Args:
        database_url: Optional connection URL override.
        autocommit: Whether to connect in autocommit mode.
        connect_timeout: Connection timeout in seconds.

    Returns:
        An open psycopg 3 connection.
    """
    return psycopg.connect(
        get_database_url(database_url),
        autocommit=autocommit,
        connect_timeout=connect_timeout,
    )


def migration_files(migrations_dir: Path = MIGRATIONS_DIR) -> list[Path]:
    """Return the sorted list of SQL migration files.

    Args:
        migrations_dir: Directory containing migration SQL files.

    Returns:
        Migration paths sorted by filename.

    Raises:
        RuntimeError: If the directory contains no SQL files.
    """
    files = sorted(migrations_dir.glob("*.sql"))
    if not files:
        msg = f"No SQL migrations found in {migrations_dir}"
        raise RuntimeError(msg)
    return files


def get_applied_migrations(conn: psycopg.Connection[Any]) -> dict[str, str]:
    """Return ``{migration_id: sha256}`` for applied migrations.

    Args:
        conn: Open PostgreSQL connection.

    Returns:
        Mapping of applied migration filenames to stored SHA-256 digests.
    """
    conn.execute(_CREATE_SCHEMA_MIGRATIONS)
    rows = conn.execute(
        "SELECT migration_id, sha256 FROM public.schema_migrations"
    ).fetchall()
    return {str(row[0]): str(row[1]) for row in rows}


def apply_migrations(
    conn: psycopg.Connection[Any],
    *,
    migrations_dir: Path = MIGRATIONS_DIR,
) -> list[str]:
    """Apply pending SQL migrations atomically and idempotently.

    Each migration runs inside a transaction guarded by a PostgreSQL advisory
    lock. Already-applied migrations are skipped after verifying their checksum
    still matches the file on disk.

    Args:
        conn: Open PostgreSQL connection. With ``autocommit=False`` the caller
            owns the outer transaction and must commit it.
        migrations_dir: Directory containing migration SQL files.

    Returns:
        List of migration filenames newly applied in this call.

    Raises:
        RuntimeError: If a previously applied migration changed on disk.
    """
    files = migration_files(migrations_dir)
    newly_applied: list[str] = []

    with conn.transaction():
        conn.execute(
            "SELECT pg_advisory_xact_lock(hashtext(%s))",
            (MIGRATION_LOCK_KEY,),
        )
        conn.execute(_CREATE_SCHEMA_MIGRATIONS)
        applied = get_applied_migrations(conn)

        for path in files:
            sql = path.read_text(encoding="utf-8")
            digest = hashlib.sha256(sql.encode("utf-8")).hexdigest()
            migration_id = path.name

            if migration_id in applied:
                if applied[migration_id] != digest:
                    msg = (
                        f"Migration {migration_id} changed on disk after being "
                        "applied; create a new migration instead"
                    )
                    raise RuntimeError(msg)
                continue

            conn.execute(sql)
            conn.execute(
                "INSERT INTO public.schema_migrations (migration_id, sha256) "
                "VALUES (%s, %s)",
                (migration_id, digest),
            )
            newly_applied.append(migration_id)
            logger.info("Applied migration %s", migration_id)

    return newly_applied


def migrate(
    database_url: str | None = None,
    *,
    migrations_dir: Path = MIGRATIONS_DIR,
) -> list[str]:
    """Connect with autocommit and apply all pending migrations.

    Args:
        database_url: Optional connection URL override.
        migrations_dir: Directory containing migration SQL files.

    Returns:
        List of migration filenames newly applied in this call.
    """
    with connect(database_url, autocommit=True) as conn:
        return apply_migrations(conn, migrations_dir=migrations_dir)


def check_connection(conn: psycopg.Connection[Any]) -> bool:
    """Return whether a trivial ``SELECT 1`` succeeds on the connection.

    Args:
        conn: Open PostgreSQL connection.

    Returns:
        ``True`` if the database answered, ``False`` on a psycopg error.
    """
    try:
        conn.execute("SELECT 1").fetchone()
    except psycopg.Error as exc:
        logger.warning("PostgreSQL health check failed: %s", exc)
        return False
    return True


def main() -> int:
    """CLI entry point for ``python -m control_tower.db.postgres``.

    Returns:
        Process exit code: 0 on success, 1 on connection or migration failure.
    """
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        applied = migrate()
    except (RuntimeError, psycopg.Error) as exc:
        logger.error("Migration failed: %s", exc)
        return 1
    logger.info(
        "Applied %d migration(s): %s",
        len(applied),
        ", ".join(applied) or "none",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
