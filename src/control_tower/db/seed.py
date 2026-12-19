"""Deterministic PostgreSQL ``erp.*`` seeder from the synthetic generator (F1-06).

Applies pending migrations, then atomically replaces the operational ERP
tables (``customers``, ``orders``, ``shipments``, ``allocations``,
``inventory``) with the seeded baseline (``seed=202701``). ``execution_ledger``
is append-only audit history and is never cleared by re-seeding.
"""

from __future__ import annotations

import argparse
import logging
from collections.abc import Sequence
from typing import Any

import psycopg
from pydantic import BaseModel, ConfigDict

from control_tower.config import Settings
from control_tower.db.postgres import apply_migrations, connect
from control_tower.synthetic.generator import SyntheticDataset, generate_dataset

logger = logging.getLogger(__name__)

_TRUNCATE_ERP_SQL = (
    "TRUNCATE TABLE erp.allocations, erp.shipments, erp.orders, "
    "erp.inventory, erp.customers"
)


class SeedReport(BaseModel):
    """Row counts written into the operational ERP tables."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    seed: int
    applied_migrations: tuple[str, ...]
    customers: int
    orders: int
    shipments: int
    allocations: int
    inventory: int


def _seed_rows(
    dataset: SyntheticDataset,
) -> dict[str, list[tuple[Any, ...]]]:
    """Build ordered parameter tuples matching the PostgreSQL ERP schema."""
    baseline = dataset.erp_baseline
    return {
        "erp.customers": [
            (
                row.customer_id,
                row.name,
                row.tier,
                row.city,
                row.latitude,
                row.longitude,
                row.sla_penalty_eur_per_hour,
                row.stoppage_cliff_eur,
                row.stoppage_threshold_hours,
            )
            for row in baseline.customers
        ],
        "erp.orders": [
            (
                row.order_id,
                row.customer_id,
                row.sku_id,
                row.quantity_t,
                row.due_at,
                row.status,
            )
            for row in baseline.orders
        ],
        "erp.shipments": [
            (
                row.shipment_id,
                row.order_id,
                row.origin_node_id,
                row.destination_node_id,
                row.mode,
                row.sku_id,
                row.quantity_t,
                row.depart_at,
                row.eta_at,
                row.status,
            )
            for row in baseline.shipments
        ],
        "erp.allocations": [
            (
                row.allocation_id,
                row.order_id,
                row.shipment_id,
                row.node_id,
                row.sku_id,
                row.quantity_t,
                row.status,
            )
            for row in baseline.allocations
        ],
        "erp.inventory": [
            (
                row.node_id,
                row.sku_id,
                row.quantity_t,
                row.reserved_t,
            )
            for row in baseline.inventory
        ],
    }


_INSERT_SQL: dict[str, str] = {
    "erp.customers": (
        "INSERT INTO erp.customers (customer_id, name, tier, city, latitude, "
        "longitude, sla_penalty_eur_per_hour, stoppage_cliff_eur, "
        "stoppage_threshold_hours) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)"
    ),
    "erp.orders": (
        "INSERT INTO erp.orders (order_id, customer_id, sku_id, quantity_t, "
        "due_at, status) VALUES (%s, %s, %s, %s, %s, %s)"
    ),
    "erp.shipments": (
        "INSERT INTO erp.shipments (shipment_id, order_id, origin_node_id, "
        "destination_node_id, mode, sku_id, quantity_t, depart_at, eta_at, "
        "status) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
    ),
    "erp.allocations": (
        "INSERT INTO erp.allocations (allocation_id, order_id, shipment_id, "
        "node_id, sku_id, quantity_t, status) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s)"
    ),
    "erp.inventory": (
        "INSERT INTO erp.inventory (node_id, sku_id, quantity_t, reserved_t) "
        "VALUES (%s, %s, %s, %s)"
    ),
}
_INSERT_ORDER: tuple[str, ...] = (
    "erp.customers",
    "erp.orders",
    "erp.shipments",
    "erp.allocations",
    "erp.inventory",
)


def _write_erp_rows(
    conn: psycopg.Connection[Any],
    rows: dict[str, list[tuple[Any, ...]]],
) -> None:
    """Replace the operational ERP tables with prepared parameter rows."""
    with conn.cursor() as cursor:
        cursor.execute(_TRUNCATE_ERP_SQL)
        for table in _INSERT_ORDER:
            cursor.executemany(_INSERT_SQL[table], rows[table])


def seed_erp_postgres(
    settings: Settings | None = None,
    *,
    dataset: SyntheticDataset | None = None,
    database_url: str | None = None,
    connection: psycopg.Connection[Any] | None = None,
) -> SeedReport:
    """Apply migrations and atomically replace the seeded ``erp.*`` tables.

    When ``connection`` is supplied the caller owns the transaction and the
    writes remain uncommitted until it commits or rolls back (used by tests to
    avoid polluting the shared PostgreSQL state).
    """
    resolved_settings = settings if settings is not None else Settings()
    resolved_dataset = dataset if dataset is not None else generate_dataset()
    dsn = database_url if database_url is not None else resolved_settings.database_url
    rows = _seed_rows(resolved_dataset)

    if connection is not None:
        applied: tuple[str, ...] = ()
        _write_erp_rows(connection, rows)
    else:
        with connect(dsn, autocommit=True) as migration_conn:
            applied = tuple(apply_migrations(migration_conn))
        with connect(dsn) as conn, conn.transaction():
            _write_erp_rows(conn, rows)

    report = SeedReport(
        seed=resolved_dataset.seed,
        applied_migrations=applied,
        customers=len(rows["erp.customers"]),
        orders=len(rows["erp.orders"]),
        shipments=len(rows["erp.shipments"]),
        allocations=len(rows["erp.allocations"]),
        inventory=len(rows["erp.inventory"]),
    )
    logger.info(
        "Seeded PostgreSQL erp.*: customers=%d orders=%d shipments=%d "
        "allocations=%d inventory=%d",
        report.customers,
        report.orders,
        report.shipments,
        report.allocations,
        report.inventory,
    )
    return report


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point for ``make seed``."""
    parser = argparse.ArgumentParser(
        description="Seed deterministic synthetic ERP baseline into PostgreSQL erp.*."
    )
    parser.add_argument("--seed", type=int, default=None, help="Generator seed.")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        dataset = (
            generate_dataset(seed=args.seed)
            if args.seed is not None
            else generate_dataset()
        )
        seed_erp_postgres(dataset=dataset)
    except (psycopg.Error, RuntimeError) as exc:
        logger.error("ERP seeding failed: %s", exc)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
