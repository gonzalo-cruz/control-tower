"""Idempotent PostgreSQL bootstrap for deployed FastAPI + Replay instances.

The public Replay deployment still needs a seeded ``erp.*`` schema because
Time-Travel and Unlock forks run ``dry_run_diff`` and HITL commits against
PostgreSQL. This module applies migrations once and seeds the deterministic
synthetic baseline only when ``erp.orders`` is empty, so container cold starts
are fast (no full re-seed) and deploys are safe to restart at any time.
"""

from __future__ import annotations

import argparse
import logging
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import psycopg

from control_tower.config import Settings
from control_tower.db.postgres import apply_migrations, connect

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class BootstrapReport:
    """Outcome of an idempotent bootstrap check."""

    applied_migrations: tuple[str, ...]
    seeded: bool
    orders: int


def _order_count(connection: psycopg.Connection[Any]) -> int:
    with connection.cursor() as cursor:
        cursor.execute("SELECT COUNT(*) FROM erp.orders")
        row: Any = cursor.fetchone()
    return int(row[0]) if row is not None else 0


def ensure_database_ready(
    settings: Settings | None = None,
    *,
    database_url: str | None = None,
    attempts: int = 1,
    retry_delay_seconds: float = 2.0,
) -> BootstrapReport:
    """Apply migrations and seed the ERP baseline only when needed.

    Args:
        settings: Optional validated settings (defaults to environment).
        database_url: Optional explicit DSN override.
        attempts: Number of connection attempts before failing.
        retry_delay_seconds: Delay between connection attempts.

    Returns:
        Bootstrap report with applied migrations, seed flag and order count.

    Raises:
        ValueError: If ``attempts`` is not positive.
        psycopg.Error: If PostgreSQL remains unavailable after all attempts.
    """
    if attempts < 1:
        raise ValueError("attempts must be >= 1")
    resolved_settings = settings if settings is not None else Settings()
    dsn = database_url if database_url is not None else resolved_settings.database_url
    last_error: psycopg.Error | None = None
    for attempt in range(1, attempts + 1):
        try:
            with connect(dsn, autocommit=True) as migration_conn:
                applied = tuple(apply_migrations(migration_conn))
            with connect(dsn) as check_conn:
                orders = _order_count(check_conn)
            if orders > 0:
                logger.info(
                    "PostgreSQL ready: %d migrations already applied, %d ERP orders",
                    len(applied),
                    orders,
                )
                return BootstrapReport(
                    applied_migrations=applied,
                    seeded=False,
                    orders=orders,
                )
            from control_tower.db.seed import seed_erp_postgres

            seed_report = seed_erp_postgres(
                resolved_settings,
                database_url=dsn,
            )
            logger.info(
                "Seeded empty PostgreSQL ERP baseline in bootstrap (%d orders)",
                seed_report.orders,
            )
            return BootstrapReport(
                applied_migrations=applied,
                seeded=True,
                orders=seed_report.orders,
            )
        except psycopg.OperationalError as exc:
            last_error = exc
            if attempt >= attempts:
                break
            logger.warning(
                "PostgreSQL unavailable (attempt %d/%d): %s; retrying in %.1fs",
                attempt,
                attempts,
                exc,
                retry_delay_seconds,
            )
            time.sleep(retry_delay_seconds)
    if last_error is not None:
        raise last_error
    raise RuntimeError("Database bootstrap failed without a PostgreSQL error")


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point for Render/Fly boot and release hooks."""
    parser = argparse.ArgumentParser(
        description="Apply migrations and seed ERP only when the database is empty."
    )
    parser.add_argument("--attempts", type=int, default=10)
    parser.add_argument("--retry-delay", type=float, default=2.0)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        report = ensure_database_ready(
            attempts=args.attempts,
            retry_delay_seconds=args.retry_delay,
        )
    except (psycopg.Error, RuntimeError, ValueError) as exc:
        logger.error("Database bootstrap failed: %s", exc)
        return 1
    logger.info(
        "Database bootstrap complete: seeded=%s orders=%d migrations=%d",
        report.seeded,
        report.orders,
        len(report.applied_migrations),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
