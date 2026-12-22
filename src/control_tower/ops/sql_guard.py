"""Strictly read-only SQL guard for the Ops Copilot database tool (D25).

The Copilot may inspect operational state, but it must never execute write SQL.
Defense in depth is enforced at three layers:

1. **Lexical/statement validation** before touching the database: exactly one
   ``SELECT``/``WITH`` query, no DML/DDL/transaction keywords, no dangerous
   system functions and only allowlisted ``schema.table`` references.
2. **PostgreSQL read-only transaction**: ``conn.read_only = True`` plus
   ``SET TRANSACTION READ ONLY`` lets the server reject any mutation that might
   slip past lexical validation.
3. **Row/time bounds**: statement timeout and result row cap keep the public
   tool responsive and prevent accidental full-table exfiltration.

Writes are never exposed as a fallback: validation failures raise
:class:`ReadOnlySqlViolationError` before any connection is opened.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from control_tower.db.postgres import connect

ALLOWED_TABLES: Final[frozenset[str]] = frozenset(
    {
        "erp.customers",
        "erp.orders",
        "erp.shipments",
        "erp.allocations",
        "erp.inventory",
        "erp.execution_ledger",
        "rag.contract_chunks",
        "audit.events",
        "audit.hitl_decisions",
        "audit.node_runs",
        "watchdog.ewma_state",
        "watchdog.queue_items",
        "watchdog.recommendations",
        "memory.incidents",
        "memory.decisions",
        "memory.carrier_reliability",
        "ops.addendum_proposals",
    }
)

_ALLOWED_SCHEMAS: Final[frozenset[str]] = frozenset(
    {table.split(".", 1)[0] for table in ALLOWED_TABLES}
)
_FORBIDDEN_KEYWORDS: Final[frozenset[str]] = frozenset(
    {
        "INSERT",
        "UPDATE",
        "DELETE",
        "MERGE",
        "UPSERT",
        "DROP",
        "ALTER",
        "CREATE",
        "TRUNCATE",
        "GRANT",
        "REVOKE",
        "COPY",
        "CALL",
        "DO",
        "SET",
        "RESET",
        "VACUUM",
        "ANALYZE",
        "CLUSTER",
        "REINDEX",
        "REFRESH",
        "LOCK",
        "LISTEN",
        "NOTIFY",
        "PREPARE",
        "EXECUTE",
        "DEALLOCATE",
        "BEGIN",
        "COMMIT",
        "ROLLBACK",
        "SAVEPOINT",
        "RELEASE",
        "DISCARD",
        "COMMENT",
        "SECURITY",
        "IMPORT",
        "EXPORT",
        "LOAD",
        "CHECKPOINT",
        "INTO",
        "EXPLAIN",
    }
)
_DANGEROUS_FUNCTIONS: Final[frozenset[str]] = frozenset(
    {
        "pg_sleep",
        "pg_read_file",
        "pg_read_binary_file",
        "pg_ls_dir",
        "pg_stat_file",
        "pg_terminate_backend",
        "pg_cancel_backend",
        "pg_reload_conf",
        "pg_rotate_logfile",
        "set_config",
        "current_setting",
        "dblink",
        "dblink_exec",
        "lo_import",
        "lo_export",
        "lo_create",
        "lo_unlink",
        "query_to_xml",
        "cursor_to_xml",
        "table_to_xml",
    }
)
_WORD_FULL_RE: Final[re.Pattern[str]] = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*")
_TOKEN_RE: Final[re.Pattern[str]] = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*|[().,;]")
_PUNCTUATION: Final[frozenset[str]] = frozenset({".", "(", ")", ",", ";"})
_SYSTEM_SCHEMAS: Final[frozenset[str]] = frozenset(
    {"pg_catalog", "information_schema", "pg_toast"}
)


class ReadOnlySqlViolationError(ValueError):
    """Raised when a Copilot SQL candidate is not a safe read-only query."""


class SqlQueryResult(BaseModel):
    """Bounded JSON-safe rows returned by the read-only SQL tool."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    sql: str
    columns: tuple[str, ...] = ()
    rows: tuple[dict[str, Any], ...] = ()
    row_count: int = Field(default=0, ge=0)
    truncated: bool = False
    read_only: bool = True


def _strip_sql_literals_and_comments(sql: str) -> str:
    """Replace string literals and strip SQL comments for token inspection."""
    out: list[str] = []
    index = 0
    length = len(sql)
    while index < length:
        char = sql[index]
        nxt = sql[index + 1] if index + 1 < length else ""
        if char == "-" and nxt == "-":
            newline = sql.find("\n", index + 2)
            if newline < 0:
                break
            out.append(" ")
            index = newline + 1
            continue
        if char == "/" and nxt == "*":
            # PostgreSQL supports nested block comments.
            depth = 1
            index += 2
            while index < length and depth > 0:
                if sql[index] == "/" and index + 1 < length and sql[index + 1] == "*":
                    depth += 1
                    index += 2
                elif sql[index] == "*" and index + 1 < length and sql[index + 1] == "/":
                    depth -= 1
                    index += 2
                else:
                    index += 1
            if depth != 0:
                raise ReadOnlySqlViolationError("unterminated SQL block comment")
            out.append(" ")
            continue
        if char == "'":
            index += 1
            closed = False
            while index < length:
                if sql[index] == "'":
                    if index + 1 < length and sql[index + 1] == "'":
                        index += 2
                        continue
                    closed = True
                    index += 1
                    break
                index += 1
            if not closed:
                raise ReadOnlySqlViolationError("unterminated SQL string literal")
            out.append(" '' ")
            continue
        if char == '"':
            index += 1
            closed = False
            chars: list[str] = []
            while index < length:
                if sql[index] == '"':
                    if index + 1 < length and sql[index + 1] == '"':
                        chars.append('"')
                        index += 2
                        continue
                    closed = True
                    index += 1
                    break
                chars.append(sql[index])
                index += 1
            if not closed:
                raise ReadOnlySqlViolationError("unterminated quoted SQL identifier")
            identifier = "".join(chars)
            if not _WORD_FULL_RE.fullmatch(identifier):
                raise ReadOnlySqlViolationError(
                    f"unsupported quoted SQL identifier: {identifier!r}"
                )
            # Keep quoted identifier text visible to the token/table validator
            # instead of masking it with a placeholder that could hide
            # public.users or "pg_catalog"."pg_authid".
            out.append(f" {identifier} ")
            continue
        if char == "$":
            match = re.match(r"\$[A-Za-z0-9_]*\$", sql[index:])
            if match is not None:
                tag = match.group(0)
                end = sql.find(tag, index + len(tag))
                if end < 0:
                    raise ReadOnlySqlViolationError("unterminated dollar-quoted string")
                index = end + len(tag)
                out.append(" '' ")
                continue
        out.append(char)
        index += 1
    return "".join(out)


def _validate_table_reference(tokens: list[str], start: int) -> None:
    """Validate one table reference following FROM/JOIN/comma in a SELECT."""
    index = start
    while index < len(tokens) and tokens[index].upper() in {"LATERAL", "ONLY"}:
        index += 1
    if index >= len(tokens):
        return
    head = tokens[index]
    if head == "(":
        # Parenthesized table/subquery: a bare table reference inside parens
        # (for example ``FROM ONLY (public.users)``) is still validated.
        _validate_table_reference(tokens, index + 1)
        return
    if not _WORD_FULL_RE.fullmatch(head):
        return
    upper = head.upper()
    if upper in {
        "SELECT",
        "WHERE",
        "GROUP",
        "ORDER",
        "HAVING",
        "LIMIT",
        "OFFSET",
        "FETCH",
        "UNION",
        "INTERSECT",
        "EXCEPT",
        "ON",
        "USING",
        "JOIN",
        "INNER",
        "LEFT",
        "RIGHT",
        "FULL",
        "CROSS",
        "NATURAL",
        "WINDOW",
        "FOR",
    }:
        return
    parts = [head]
    index += 1
    while (
        index + 1 < len(tokens)
        and tokens[index] == "."
        and _WORD_FULL_RE.fullmatch(tokens[index + 1]) is not None
    ):
        parts.append(tokens[index + 1])
        index += 2
    if index < len(tokens) and tokens[index] == "(":
        raise ReadOnlySqlViolationError(
            "table-valued functions are not allowed: " + ".".join(parts)
        )
    if len(parts) > 2:
        raise ReadOnlySqlViolationError(
            "three-part table references are not allowed: " + ".".join(parts)
        )
    if len(parts) == 2:
        schema = parts[0].lower()
        table = parts[1].lower()
        if schema in _SYSTEM_SCHEMAS or schema.startswith("pg_"):
            raise ReadOnlySqlViolationError(
                f"system schema access is forbidden: {schema}"
            )
        qualified = f"{schema}.{table}"
        if qualified not in ALLOWED_TABLES:
            raise ReadOnlySqlViolationError(f"table is not allowlisted: {qualified}")


def validate_read_only_sql(sql: str) -> str:
    """Validate and return a single safe PostgreSQL SELECT statement.

    Args:
        sql: Candidate SQL supplied by a Copilot tool call or user question.

    Returns:
        The stripped single statement (without trailing semicolon).

    Raises:
        ReadOnlySqlViolationError: On any write/DDL keyword, multi-statement input,
            dangerous function, system schema access or non-allowlisted table.
    """
    if not isinstance(sql, str) or not sql.strip():
        raise ReadOnlySqlViolationError("SQL query must be a non-empty string")
    if "\x00" in sql:
        raise ReadOnlySqlViolationError("SQL query must not contain NUL bytes")
    cleaned = _strip_sql_literals_and_comments(sql).strip()
    if not cleaned:
        raise ReadOnlySqlViolationError("SQL query is empty after stripping comments")
    # Reject multiple statements: allow only one optional trailing semicolon.
    semicolon_parts = [part.strip() for part in cleaned.split(";")]
    non_empty = [part for part in semicolon_parts if part]
    if len(non_empty) != 1:
        raise ReadOnlySqlViolationError("exactly one SQL statement is allowed")
    statement = non_empty[0]
    if ";" in statement:
        raise ReadOnlySqlViolationError("semicolons are not allowed inside a statement")
    raw_tokens = _TOKEN_RE.findall(statement)
    tokens = [token for token in raw_tokens if token not in _PUNCTUATION]
    if not tokens:
        raise ReadOnlySqlViolationError("SQL query has no tokens")
    first = tokens[0].upper()
    if first not in {"SELECT", "WITH"}:
        raise ReadOnlySqlViolationError(
            f"only SELECT/WITH queries are allowed, got {tokens[0]!r}"
        )
    upper_tokens = {token.upper() for token in tokens}
    forbidden = sorted(upper_tokens & _FORBIDDEN_KEYWORDS)
    if forbidden:
        raise ReadOnlySqlViolationError(
            "write/DDL keyword(s) are forbidden: " + ", ".join(forbidden)
        )
    lowered = {token.lower() for token in tokens}
    dangerous = sorted(lowered & _DANGEROUS_FUNCTIONS)
    if dangerous:
        raise ReadOnlySqlViolationError(
            "dangerous function(s) are forbidden: " + ", ".join(dangerous)
        )
    if any(token.startswith("pg_") for token in lowered):
        raise ReadOnlySqlViolationError("pg_* system identifiers are forbidden")
    for index, token in enumerate(raw_tokens):
        if token.upper() in {"FROM", "JOIN", ","}:
            _validate_table_reference(raw_tokens, index + 1)
    original = sql.strip()
    if original.endswith(";"):
        original = original[:-1].rstrip()
    return original


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, str | int | float | bool):
        return value
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, datetime | date | time):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, bytes | bytearray | memoryview):
        return bytes(value).hex()
    if isinstance(value, Mapping):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_json_safe(item) for item in value]
    return str(value)


def execute_read_only_sql(
    sql: str,
    *,
    database_url: str | None = None,
    max_rows: int = 50,
    statement_timeout_ms: int = 2000,
) -> SqlQueryResult:
    """Validate and execute one bounded read-only PostgreSQL query.

    The transaction is explicitly read-only at the server level; if validation
    were ever bypassed, PostgreSQL still refuses any write.
    """
    if max_rows < 1:
        raise ValueError("max_rows must be >= 1")
    if statement_timeout_ms < 1:
        raise ValueError("statement_timeout_ms must be >= 1")
    statement = validate_read_only_sql(sql)
    with connect(database_url) as conn:
        conn.read_only = True
        with conn.transaction():
            conn.execute(f"SET LOCAL statement_timeout = {int(statement_timeout_ms)}")
            conn.execute("SET LOCAL search_path TO pg_catalog")
            with conn.cursor() as cursor:
                cursor.execute(statement)
                columns = tuple(str(item.name) for item in (cursor.description or ()))
                if cursor.description is None:
                    raise ReadOnlySqlViolationError("query did not return a result set")
                fetched = cursor.fetchmany(max_rows + 1)
    truncated = len(fetched) > max_rows
    rows = tuple(
        {columns[index]: _json_safe(item) for index, item in enumerate(row)}
        for row in fetched[:max_rows]
    )
    return SqlQueryResult(
        sql=statement,
        columns=columns,
        rows=rows,
        row_count=len(rows),
        truncated=truncated,
        read_only=True,
    )


__all__ = [
    "ALLOWED_TABLES",
    "ReadOnlySqlViolationError",
    "SqlQueryResult",
    "execute_read_only_sql",
    "validate_read_only_sql",
]
