"""Idempotent ACID ERP executor guarded by ``erp.execution_ledger`` (F2-06).

Every approved plan is applied inside a single PostgreSQL transaction:

1. ``INSERT INTO erp.execution_ledger ... ON CONFLICT (idempotency_key) DO
   NOTHING RETURNING executed_at`` claims the idempotency key atomically.
2. If the key already exists, the stored ledger receipt is returned and **no**
   ERP mutation is executed (duplicate approvals are no-ops).
3. Otherwise the exact ``erp.shipments`` / ``erp.allocations`` /
   ``erp.inventory`` mutations run in deterministic dependency order, every
   statement must affect exactly one row, and any failure rolls the entire
   transaction (including the ledger insert) back.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any, Final

import psycopg
from psycopg import sql
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from control_tower.config import Settings
from control_tower.db.postgres import connect

from .dry_run_diff import (
    ERP_TABLE_COLUMNS,
    ERP_TABLE_KEY_COLUMNS,
    ErpMutation,
    build_insert_row,
    build_update_values,
    canonical_key,
    resolve_idempotency_key,
)

logger = logging.getLogger(__name__)

_FROZEN = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

_LEDGER_INSERT_SQL = """
INSERT INTO erp.execution_ledger (
    idempotency_key,
    incident_id,
    thread_id,
    branch_id,
    selected_plan,
    diff_sha256,
    legal_notice_sha256,
    rows_affected,
    executed_by
)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
ON CONFLICT (idempotency_key) DO NOTHING
RETURNING executed_at
"""

_LEDGER_SELECT_SQL = """
SELECT
    idempotency_key,
    incident_id,
    thread_id,
    branch_id,
    selected_plan,
    diff_sha256,
    legal_notice_sha256,
    rows_affected,
    executed_by,
    executed_at
FROM erp.execution_ledger
WHERE idempotency_key = %s
"""

_LEDGER_COLUMNS: Final[tuple[str, ...]] = (
    "idempotency_key",
    "incident_id",
    "thread_id",
    "branch_id",
    "selected_plan",
    "diff_sha256",
    "legal_notice_sha256",
    "rows_affected",
    "executed_by",
    "executed_at",
)

# FK-safe deterministic execution order: delete allocations before shipments,
# insert/update shipments before allocations, inventory is independent.
_EXECUTION_PHASES: Final[dict[tuple[str, str], int]] = {
    ("erp.allocations", "DELETE"): 0,
    ("erp.shipments", "DELETE"): 1,
    ("erp.inventory", "DELETE"): 2,
    ("erp.shipments", "INSERT"): 3,
    ("erp.shipments", "UPDATE"): 4,
    ("erp.allocations", "INSERT"): 5,
    ("erp.allocations", "UPDATE"): 6,
    ("erp.inventory", "INSERT"): 7,
    ("erp.inventory", "UPDATE"): 8,
}


class ErpExecutionError(RuntimeError):
    """Raised when an ERP mutation violates the expected row contract."""


def _ensure_utc(value: datetime) -> datetime:
    """Normalize a datetime to timezone-aware UTC (naive assumed UTC)."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


class ErpExecutionRequest(BaseModel):
    """Approved execution request carrying the dry-run digests and ledger key."""

    model_config = _FROZEN

    incident_id: str = Field(min_length=1)
    thread_id: str = Field(min_length=1)
    branch_id: str = Field(min_length=1)
    plan_id: str = Field(min_length=1)
    selected_plan: str | None = None
    idempotency_key: str | None = None
    diff_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    legal_notice_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    executed_by: str = Field(min_length=1)
    effective_at: datetime
    mutations: tuple[ErpMutation, ...] = ()

    @field_validator("effective_at")
    @classmethod
    def _normalize_effective_at(cls, value: datetime) -> datetime:
        return _ensure_utc(value)

    @field_validator("executed_by")
    @classmethod
    def _validate_executed_by(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("executed_by must be non-empty")
        return text

    @model_validator(mode="after")
    def _unique_mutations(self) -> ErpExecutionRequest:
        seen: set[tuple[str, tuple[str, ...]]] = set()
        for mutation in self.mutations:
            identity = (mutation.table, canonical_key(mutation.table, mutation.key))
            if identity in seen:
                raise ValueError(
                    f"Duplicate mutation for {mutation.table} {identity[1]}"
                )
            seen.add(identity)
        return self


class ErpExecutionResult(BaseModel):
    """Receipt returned by :func:`execute_erp_plan` (fresh or duplicate)."""

    model_config = _FROZEN

    idempotency_key: str
    applied: bool
    already_executed: bool
    rows_affected: int = Field(ge=0)
    diff_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    legal_notice_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    selected_plan: str
    executed_by: str
    executed_at: datetime


def _qualified_table(table: str) -> sql.Identifier:
    """Return a safely quoted SQL identifier for an ``erp.<table>`` name."""
    schema, name = table.split(".", 1)
    return sql.Identifier(schema, name)


def _where_key(
    table: str,
    key: dict[str, str],
) -> tuple[sql.Composed, list[str]]:
    """Build a parameterized WHERE clause for a table primary key."""
    key_columns = ERP_TABLE_KEY_COLUMNS[table]
    clauses = [
        sql.SQL("{} = {}").format(sql.Identifier(column), sql.Placeholder())
        for column in key_columns
    ]
    where = sql.SQL(" AND ").join(clauses)
    return where, [key[column] for column in key_columns]


def _apply_mutation(
    cursor: psycopg.Cursor[Any],
    mutation: ErpMutation,
    effective_at: datetime,
) -> int:
    """Execute one mutation statement and assert it affected exactly one row."""
    table = mutation.table
    table_sql = _qualified_table(table)
    columns = ERP_TABLE_COLUMNS[table]

    if mutation.operation == "INSERT":
        row = build_insert_row(mutation, effective_at)
        query = sql.SQL("INSERT INTO {} ({}) VALUES ({})").format(
            table_sql,
            sql.SQL(", ").join(sql.Identifier(column) for column in columns),
            sql.SQL(", ").join(sql.Placeholder() for _ in columns),
        )
        params: list[Any] = [row[column] for column in columns]
    elif mutation.operation == "UPDATE":
        changes = build_update_values(mutation, effective_at)
        changed_columns = [column for column in columns if column in changes]
        set_clause = sql.SQL(", ").join(
            sql.SQL("{} = {}").format(sql.Identifier(column), sql.Placeholder())
            for column in changed_columns
        )
        where_clause, where_params = _where_key(table, mutation.key)
        query = sql.SQL("UPDATE {} SET {} WHERE {}").format(
            table_sql, set_clause, where_clause
        )
        params = [changes[column] for column in changed_columns]
        params.extend(where_params)
    else:
        where_clause, where_params = _where_key(table, mutation.key)
        query = sql.SQL("DELETE FROM {} WHERE {}").format(table_sql, where_clause)
        params = list(where_params)

    try:
        cursor.execute(query, params)
    except psycopg.IntegrityError as exc:
        detail = exc.diag.message_primary or str(exc)
        raise ErpExecutionError(
            f"{mutation.operation} on {table} {mutation.key} "
            f"violated a database integrity constraint: {detail}"
        ) from exc

    affected = int(cursor.rowcount)
    if affected != 1:
        raise ErpExecutionError(
            f"{mutation.operation} on {table} {mutation.key} "
            f"affected {affected} rows, expected 1"
        )
    return affected


def _ordered_mutations(
    mutations: tuple[ErpMutation, ...],
) -> list[ErpMutation]:
    """Return mutations in deterministic FK-safe execution order."""
    return sorted(
        mutations,
        key=lambda mutation: (
            _EXECUTION_PHASES[(mutation.table, mutation.operation)],
            canonical_key(mutation.table, mutation.key),
        ),
    )


def _verify_duplicate_payload(
    existing: dict[str, Any],
    *,
    request: ErpExecutionRequest,
    idempotency_key: str,
    selected_plan: str,
) -> None:
    """Reject replay of a key with different digests or branch identity."""
    expected = {
        "incident_id": request.incident_id,
        "thread_id": request.thread_id,
        "branch_id": request.branch_id,
        "selected_plan": selected_plan,
        "diff_sha256": request.diff_sha256,
        "legal_notice_sha256": request.legal_notice_sha256,
    }
    mismatches = [
        column for column, value in expected.items() if str(existing[column]) != value
    ]
    if mismatches:
        raise ErpExecutionError(
            f"Idempotency key {idempotency_key!r} already executed with "
            f"different {', '.join(mismatches)}; refusing to replay stale "
            "ledger entry"
        )


def _duplicate_result(
    row: dict[str, Any],
) -> ErpExecutionResult:
    """Build the idempotent no-op receipt from an existing ledger row."""
    return ErpExecutionResult(
        idempotency_key=str(row["idempotency_key"]),
        applied=False,
        already_executed=True,
        rows_affected=int(row["rows_affected"]),
        diff_sha256=str(row["diff_sha256"]),
        legal_notice_sha256=str(row["legal_notice_sha256"]),
        selected_plan=str(row["selected_plan"]),
        executed_by=str(row["executed_by"]),
        executed_at=row["executed_at"],
    )


def _execute_in_transaction(
    connection: psycopg.Connection[Any],
    request: ErpExecutionRequest,
    idempotency_key: str,
    selected_plan: str,
) -> ErpExecutionResult:
    """Claim the ledger key and apply mutations in one ACID transaction."""
    with connection.transaction(), connection.cursor() as cursor:
        cursor.execute(
            _LEDGER_INSERT_SQL,
            (
                idempotency_key,
                request.incident_id,
                request.thread_id,
                request.branch_id,
                selected_plan,
                request.diff_sha256,
                request.legal_notice_sha256,
                len(request.mutations),
                request.executed_by,
            ),
        )
        inserted = cursor.fetchone()
        if inserted is None:
            cursor.execute(_LEDGER_SELECT_SQL, (idempotency_key,))
            existing_record = cursor.fetchone()
            if existing_record is None:
                raise ErpExecutionError(
                    "Ledger conflict reported but no row was found for "
                    f"idempotency_key {idempotency_key!r}"
                )
            existing = dict(zip(_LEDGER_COLUMNS, existing_record, strict=True))
            _verify_duplicate_payload(
                existing,
                request=request,
                idempotency_key=idempotency_key,
                selected_plan=selected_plan,
            )
            logger.info("Idempotent execution skipped for key %s", idempotency_key)
            return _duplicate_result(existing)

        executed_at = inserted[0]
        total_rows = 0
        for mutation in _ordered_mutations(request.mutations):
            total_rows += _apply_mutation(cursor, mutation, request.effective_at)
        if total_rows != len(request.mutations):
            raise ErpExecutionError("Executed row count does not match mutation count")
        logger.info(
            "Applied %d ERP mutation(s) under key %s",
            total_rows,
            idempotency_key,
        )
        return ErpExecutionResult(
            idempotency_key=idempotency_key,
            applied=True,
            already_executed=False,
            rows_affected=total_rows,
            diff_sha256=request.diff_sha256,
            legal_notice_sha256=request.legal_notice_sha256,
            selected_plan=selected_plan,
            executed_by=request.executed_by,
            executed_at=executed_at,
        )


def execute_erp_plan(
    request: ErpExecutionRequest,
    *,
    connection: psycopg.Connection[Any] | None = None,
    database_url: str | None = None,
) -> ErpExecutionResult:
    """Execute an approved ERP plan atomically and idempotently.

    Args:
        request: Approved execution request with hashes and mutation plan.
        connection: Optional caller-owned connection. When supplied, the
            transaction is a savepoint/transaction owned by the caller.
        database_url: Optional PostgreSQL URL override for owned connections.

    Returns:
        Receipt indicating whether this invocation applied the mutations
        (``applied=True``) or replayed an existing ledger entry
        (``already_executed=True``, zero mutations).
    """
    idempotency_key = resolve_idempotency_key(
        incident_id=request.incident_id,
        branch_id=request.branch_id,
        plan_id=request.plan_id,
        override=request.idempotency_key,
    )
    selected_plan = request.selected_plan or request.plan_id
    if connection is not None:
        return _execute_in_transaction(
            connection, request, idempotency_key, selected_plan
        )

    resolved_url = database_url if database_url is not None else Settings().database_url
    with connect(resolved_url) as owned_conn:
        return _execute_in_transaction(
            owned_conn, request, idempotency_key, selected_plan
        )


def erp_executor_node(
    request: ErpExecutionRequest,
    *,
    connection: psycopg.Connection[Any] | None = None,
    database_url: str | None = None,
) -> ErpExecutionResult:
    """LangGraph-facing alias for :func:`execute_erp_plan`."""
    return execute_erp_plan(request, connection=connection, database_url=database_url)
