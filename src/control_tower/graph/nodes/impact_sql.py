"""Impact SQL agent over the read-only DuckDB Gold Medallion warehouse (F2-03).

The node enforces three independent guarantees:

1. **Read-only DuckDB connection**: Gold is opened with ``read_only=True`` and
   external file/network access disabled, so the analytical warehouse cannot be
   mutated even if a statement slips past validation.
2. **SQL AST whitelist**: every candidate is parsed by DuckDB's own SQL parser
   (``json_serialize_sql``) and must be exactly one ``SELECT`` statement (CTEs,
   joins, set operations and subqueries allowed) whose base tables all live in
   schema ``gold``. DDL/DML, ``PRAGMA``/``ATTACH``/``COPY``, table functions
   (``read_csv``, ``query``, ``*_scan``) and unqualified/non-Gold tables are
   rejected before execution.
3. **Bounded retry loop (<= 3 attempts)**: DuckDB syntax, binder and execution
   errors are fed back into the SQL proposer (the LLM adapter in Live mode,
   deterministic fallback in CI/Replay) as ``previous_error`` so the next
   attempt can repair the query. Policy violations abort immediately.

After a valid query returns rows, a deterministic pure-Python cascade computes
the ``T+0..T+72 h`` temporal exposure in 6 h buckets from Gold columns.
"""

from __future__ import annotations

import json
import logging
import math
import re
import time as perf_time
from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, time
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal, Protocol

import duckdb
import httpx
from pydantic import BaseModel, ConfigDict, Field, field_validator

from control_tower.config import OpenAICompatibleConfig, Settings
from control_tower.graph.llm import (
    LLMBudgetPolicy,
    check_live_call_budget,
    estimate_cost_breakdown_eur,
    get_active_llm_budget,
)
from control_tower.graph.tracing import record_llm_usage, trace_llm_call
from control_tower.synthetic.generator import BASE_TIME

logger = logging.getLogger(__name__)

HORIZON_HOURS = 72
BUCKET_HOURS = 6
BUCKET_COUNT = HORIZON_HOURS // BUCKET_HOURS
MAX_SQL_ATTEMPTS = 3
GOLD_SCHEMA = "gold"

_SAFE_IDENTIFIER = re.compile(r"^[A-Za-z0-9_]+$")
_ALLOWED_STATEMENT_TYPES = frozenset(
    {"SELECT_NODE", "SET_OPERATION_NODE", "RECURSIVE_CTE_NODE"}
)
_FORBIDDEN_SOURCE_TYPES = frozenset({"TABLE_FUNCTION", "SHOW_REF"})
_DANGEROUS_FUNCTION_NAMES = frozenset(
    {
        "query",
        "query_table",
        "glob",
        "getenv",
        "current_setting",
        "checkpoint",
        "force_checkpoint",
        "export_database",
        "import_database",
        "sniff_csv",
        "read_csv_auto",
        "parquet_scan",
        "csv_scan",
        "json_scan",
        "sqlite_scan",
        "postgres_scan",
        "mysql_scan",
        "iceberg_scan",
        "delta_scan",
        "read_json",
        "read_json_auto",
        "read_ndjson",
        "read_parquet",
        "read_text",
        "read_blob",
        "read_csv",
        "http_get",
        "http_post",
        "load_extension",
        "system",
        "shell",
    }
)
_DANGEROUS_FUNCTION_PREFIXES = (
    "read_",
    "write_",
    "duckdb_",
    "pragma_",
    "sqlite_",
    "postgres_",
    "mysql_",
    "http_",
    "s3_",
    "gcs_",
    "azure_",
    "iceberg_",
    "delta_",
    "parquet_",
    "csv_",
    "json_",
)


class ImpactSqlError(RuntimeError):
    """Base error raised by the Impact SQL agent."""


class GoldWarehouseError(ImpactSqlError):
    """Raised when the Gold DuckDB warehouse is missing or unreadable."""


class SqlPolicyViolationError(ImpactSqlError):
    """Raised when a candidate SQL statement violates the AST whitelist."""


class SqlSyntaxError(ImpactSqlError):
    """Raised when the SQL parser rejects a candidate with a syntax error."""


class GoldExecutionError(ImpactSqlError):
    """Raised when DuckDB rejects a validated SELECT at bind/execution time."""


class ResultContractError(ImpactSqlError):
    """Raised when the query result lacks the columns needed for the cascade."""


class SqlProposerError(ImpactSqlError):
    """Raised when the LLM transport fails or returns an unusable response."""


class SqlRetryExhaustedError(ImpactSqlError):
    """Raised when all bounded SQL repair attempts fail."""

    def __init__(
        self,
        message: str,
        *,
        attempts: int,
        errors: Sequence[SqlAttemptError],
    ) -> None:
        """Store the failed attempts and their sanitized DuckDB errors."""
        super().__init__(message)
        self.attempts = attempts
        self.errors = tuple(errors)


class _FrozenModel(BaseModel):
    """Strict immutable contract shared by the node's serializable models."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class ImpactIncident(_FrozenModel):
    """Incident fields required by the Impact SQL agent."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    incident_id: str = Field(min_length=1)
    title: str = ""
    description: str = ""
    family: str = ""
    severity: str = ""
    start_bucket: int = Field(default=0, ge=0, lt=BUCKET_COUNT)
    duration_hours: int = Field(default=HORIZON_HOURS, ge=1, le=HORIZON_HOURS)
    capacity_loss_pct: float = Field(default=100.0, ge=0.0, le=100.0)
    disrupted_node_ids: tuple[str, ...] = ()
    disrupted_edge_ids: tuple[str, ...] = ()
    disrupted_modes: tuple[str, ...] = ()

    @field_validator(
        "disrupted_node_ids", "disrupted_edge_ids", "disrupted_modes", mode="before"
    )
    @classmethod
    def _coerce_sequence(cls, value: Any) -> Any:
        if value is None:
            return ()
        if isinstance(value, str):
            return (value,)
        if isinstance(value, (list, tuple, set, frozenset)):
            return tuple(str(item) for item in value)
        return value


class SqlAttemptError(_FrozenModel):
    """One failed SQL attempt with the error fed back to the proposer."""

    attempt: int = Field(ge=1, le=MAX_SQL_ATTEMPTS)
    stage: Literal["syntax", "execution", "contract"]
    message: str


class SqlGenerationRequest(_FrozenModel):
    """Prompt payload passed to the SQL proposer / LLM adapter on each attempt."""

    incident: ImpactIncident
    attempt: int = Field(ge=1, le=MAX_SQL_ATTEMPTS)
    max_attempts: int = Field(ge=1, le=MAX_SQL_ATTEMPTS)
    previous_sql: str | None = None
    previous_error: str | None = None
    error_history: tuple[SqlAttemptError, ...] = ()
    gold_schema_hint: str = Field(
        default=(
            "gold.order_exposure, gold.dependency_graph, gold.hub_buffer_depletion, "
            "gold.network_edges, gold.lakehouse_health_metrics"
        )
    )


class SqlDraft(_FrozenModel):
    """Optional structured SQL proposal (plain strings are also accepted)."""

    sql: str = Field(min_length=1)
    rationale: str = ""


class SqlProposer(Protocol):
    """Callable SQL generator; sync OpenAI-compatible LLM or deterministic stub."""

    def __call__(self, request: SqlGenerationRequest) -> str | SqlDraft:
        """Return a candidate SQL query for the given attempt and error history."""
        ...


class TemporalExposureBucket(_FrozenModel):
    """Financial and physical exposure for one 6 h cascade bucket."""

    bucket_index: int = Field(ge=0, lt=BUCKET_COUNT)
    bucket_start_hour: int = Field(ge=0, lt=HORIZON_HOURS)
    bucket_end_hour: int = Field(gt=0, le=HORIZON_HOURS)
    active_disruption: bool
    exposed_order_ids: tuple[str, ...]
    exposed_tonnes: float = Field(ge=0.0)
    uncovered_demand_t: float = Field(ge=0.0)
    sla_exposure_eur: float = Field(ge=0.0)
    cliff_exposure_eur: float = Field(ge=0.0)
    route_exposure_eur: float = Field(ge=0.0)
    total_exposure_eur: float = Field(ge=0.0)
    cumulative_exposure_eur: float = Field(ge=0.0)
    cliff_triggered_vip_ids: tuple[str, ...]


class QueryResult(_FrozenModel):
    """Raw rows and column names returned by a validated Gold SELECT."""

    columns: tuple[str, ...]
    rows: tuple[dict[str, Any], ...]


class ImpactSqlResult(_FrozenModel):
    """Serializable node output consumed by ``evidence_join`` and the UI."""

    incident_id: str
    sql: str
    attempts: int = Field(ge=1, le=MAX_SQL_ATTEMPTS)
    retry_errors: tuple[str, ...] = ()
    error_history: tuple[SqlAttemptError, ...] = ()
    rows_returned: int = Field(ge=0)
    query_columns: tuple[str, ...] = ()
    query_rows: tuple[dict[str, Any], ...] = ()
    affected_order_ids: tuple[str, ...] = ()
    affected_customer_ids: tuple[str, ...] = ()
    affected_vip_ids: tuple[str, ...] = ()
    cascade_72h: tuple[TemporalExposureBucket, ...] = ()
    hub_depletion_hours: dict[str, float] = Field(default_factory=dict)
    first_cliff_bucket: int | None = Field(default=None, ge=0, le=BUCKET_COUNT)
    total_uncovered_demand_t: float = Field(default=0.0, ge=0.0)
    total_exposure_eur: float = Field(default=0.0, ge=0.0)
    peak_bucket_exposure_eur: float = Field(default=0.0, ge=0.0)


CANONICAL_GOLD_SQL = """\
WITH order_routes AS (
    SELECT
        order_id,
        string_agg(DISTINCT origin_node_id, ',' ORDER BY origin_node_id)
            AS route_origin_nodes,
        string_agg(DISTINCT destination_node_id, ',' ORDER BY destination_node_id)
            AS route_destination_nodes,
        string_agg(DISTINCT mode, ',' ORDER BY mode) AS route_modes,
        string_agg(DISTINCT edge_id, ',' ORDER BY edge_id) AS route_edge_ids
    FROM gold.dependency_graph
    GROUP BY order_id
)
SELECT
    e.order_id,
    e.customer_id,
    e.customer_name,
    e.customer_tier,
    e.sku_id,
    e.quantity_t,
    e.due_at,
    e.sla_penalty_eur_per_hour,
    e.stoppage_cliff_eur,
    e.stoppage_threshold_hours,
    e.hub_id,
    e.hub_stock_t,
    e.hub_daily_flow_t,
    e.hours_to_buffer_depletion,
    e.buffer_below_cliff_threshold,
    e.route_cost_eur,
    e.scope3_tco2e,
    e.exposure_eur,
    r.route_origin_nodes,
    r.route_destination_nodes,
    r.route_modes,
    r.route_edge_ids
FROM gold.order_exposure AS e
LEFT JOIN order_routes AS r
    ON e.order_id = r.order_id
ORDER BY e.due_at, e.order_id
"""

_REQUIRED_RESULT_COLUMNS = frozenset(
    {
        "order_id",
        "customer_id",
        "customer_tier",
        "sku_id",
        "quantity_t",
        "due_at",
        "sla_penalty_eur_per_hour",
        "stoppage_cliff_eur",
        "stoppage_threshold_hours",
        "hub_id",
        "hours_to_buffer_depletion",
        "route_cost_eur",
    }
)


def deterministic_sql_proposer(request: SqlGenerationRequest) -> str:
    """Return the canonical Gold SELECT used in Replay/CI without an LLM."""
    _ = request
    return CANONICAL_GOLD_SQL


_SYSTEM_PROMPT = (
    "You write a single DuckDB SELECT statement over the analytical Gold schema. "
    "Rules: exactly one SELECT statement; only gold.* tables; never use DDL/DML, "
    "PRAGMA, ATTACH, COPY, table functions or non-Gold schemas. Return only SQL. "
    "Schema: gold.order_exposure has columns (order_id, customer_id, customer_name, "
    "customer_tier, sku_id, quantity_t, due_at, sla_penalty_eur_per_hour, "
    "stoppage_cliff_eur, stoppage_threshold_hours, hub_id, hub_stock_t, "
    "hub_daily_flow_t, hours_to_buffer_depletion, buffer_below_cliff_threshold, "
    "route_cost_eur, scope3_tco2e, exposure_eur). "
    "gold.dependency_graph has columns (order_id, origin_node_id, "
    "destination_node_id, mode, edge_id) and joins gold.order_exposure ONLY on "
    "order_id (aggregate dependency_graph by order_id via string_agg before LEFT "
    "JOINing on e.order_id = r.order_id to produce route_origin_nodes, "
    "route_destination_nodes, route_modes, route_edge_ids). "
    "Always SELECT all required columns: order_id, customer_id, customer_tier, "
    "sku_id, quantity_t, due_at, sla_penalty_eur_per_hour, stoppage_cliff_eur, "
    "stoppage_threshold_hours, hub_id, hours_to_buffer_depletion, route_cost_eur, "
    "plus the aggregated route_* columns. If a previous DuckDB error is provided, "
    "fix that exact error in the next SELECT."
)


class LlmSqlProposer:
    """OpenAI-compatible chat-completions SQL proposer (DeepSeek by default)."""

    def __init__(
        self,
        config: OpenAICompatibleConfig,
        *,
        timeout_seconds: float = 30.0,
        transport: httpx.BaseTransport | None = None,
        budget_policy: LLMBudgetPolicy | None = None,
    ) -> None:
        """Configure the adapter, optional transport and budget policy."""
        self._config = config
        self._timeout_seconds = timeout_seconds
        self._transport = transport
        self._budget_policy = budget_policy

    def build_messages(self, request: SqlGenerationRequest) -> list[dict[str, str]]:
        """Build chat messages embedding the incident and prior DuckDB error."""
        prompt = {
            "incident": request.incident.model_dump(mode="json"),
            "attempt": request.attempt,
            "max_attempts": request.max_attempts,
            "gold_schema_hint": request.gold_schema_hint,
            "previous_sql": request.previous_sql,
            "previous_error": request.previous_error,
            "error_history": [
                item.model_dump(mode="json") for item in request.error_history
            ],
        }
        return [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {
                "role": "user",
                "content": json.dumps(prompt, sort_keys=True, separators=(",", ":")),
            },
        ]

    def __call__(self, request: SqlGenerationRequest) -> str:
        """Request one candidate SELECT from the configured LLM provider."""
        breach = check_live_call_budget(
            policy=self._budget_policy,
            model=self._config.model,
            provider=self._config.provider,
            role="sql_impact",
            subgraph="data_graph",
            prompt_version="sql_impact.v1",
            span_name="llm.sql_proposer",
        )
        if breach is not None:
            logger.warning("SQL LLM call blocked (%s); using deterministic SQL", breach)
            return deterministic_sql_proposer(request)
        api_key = self._config.api_key
        if api_key is None:
            raise SqlProposerError("LLM proposer requires an API key")
        payload = {
            "model": self._config.model,
            "temperature": 0,
            "messages": self.build_messages(request),
        }
        headers = {
            "Authorization": f"Bearer {api_key.get_secret_value()}",
            "Content-Type": "application/json",
        }
        url = f"{self._config.base_url.rstrip('/')}/chat/completions"
        started = perf_time.perf_counter()
        with trace_llm_call(
            "llm.sql_proposer",
            attributes={
                "model": self._config.model,
                "provider": self._config.provider,
            },
        ) as span:
            try:
                with httpx.Client(
                    timeout=self._timeout_seconds,
                    transport=self._transport,
                ) as client:
                    response = client.post(url, json=payload, headers=headers)
                    response.raise_for_status()
                    body = response.json()
            except (httpx.HTTPError, ValueError) as exc:
                raise SqlProposerError(f"LLM SQL proposal failed: {exc}") from exc
            latency_ms = round((perf_time.perf_counter() - started) * 1000.0, 2)
            try:
                content = body["choices"][0]["message"]["content"]
            except (KeyError, IndexError, TypeError) as exc:
                raise SqlProposerError(
                    "LLM response is missing choices[0].message.content"
                ) from exc
            if not isinstance(content, str) or not content.strip():
                raise SqlProposerError("LLM returned an empty SQL proposal")
            usage = body.get("usage") if isinstance(body, Mapping) else None
            prompt_tokens = (
                max(0, int(usage.get("prompt_tokens", 0)))
                if isinstance(usage, Mapping)
                else 0
            )
            completion_tokens = (
                max(0, int(usage.get("completion_tokens", 0)))
                if isinstance(usage, Mapping)
                else 0
            )
            input_cost, output_cost, total_cost = estimate_cost_breakdown_eur(
                prompt_tokens, completion_tokens
            )
            active_budget = get_active_llm_budget()
            if active_budget is not None:
                active_budget.record_live_call(total_cost)
            record_llm_usage(
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                cost_eur=total_cost,
                input_cost_eur=input_cost,
                output_cost_eur=output_cost,
                latency_ms=latency_ms,
                model=str(body.get("model") or self._config.model),
                provider=self._config.provider,
                role="sql_impact",
                subgraph="data_graph",
                prompt_version="sql_impact.v1",
                budget_guard_action="allow",
                span=span,
            )
            return content


def resolve_sql_proposer(settings: Settings | None = None) -> SqlProposer:
    """Return the LLM proposer only when the decision engine enables it.

    ``DECISION_ENGINE=deterministic`` (the default offline/Replay mode) always
    keeps SQL generation deterministic even if an API key happens to be present
    in the environment, matching ``Settings.effective_decision_engine``.
    """
    resolved = settings if settings is not None else Settings()
    adapter = resolved.llm_adapter
    engine_enabled = resolved.effective_decision_engine != "deterministic"
    if engine_enabled and adapter.api_key is not None:
        return LlmSqlProposer(
            adapter,
            budget_policy=LLMBudgetPolicy.from_settings(resolved),
        )
    return deterministic_sql_proposer


def coerce_impact_incident(
    value: ImpactIncident | Mapping[str, Any] | BaseModel,
) -> ImpactIncident:
    """Normalize an incident model/mapping into :class:`ImpactIncident`."""
    if isinstance(value, ImpactIncident):
        return value
    if isinstance(value, BaseModel):
        return ImpactIncident.model_validate(value.model_dump(mode="python"))
    if isinstance(value, Mapping):
        return ImpactIncident.model_validate(dict(value))
    msg = f"Unsupported incident payload type: {type(value).__name__}"
    raise TypeError(msg)


def _iter_dicts(value: Any) -> list[dict[str, Any]]:
    """Return every dict node inside a JSON AST."""
    found: list[dict[str, Any]] = []
    stack: list[Any] = [value]
    while stack:
        current = stack.pop()
        if isinstance(current, dict):
            found.append(current)
            stack.extend(current.values())
        elif isinstance(current, (list, tuple)):
            stack.extend(current)
    return found


def _serialize_sql_ast(sql: str) -> dict[str, Any]:
    """Parse SQL with DuckDB's own parser and return its JSON AST."""
    con = duckdb.connect(":memory:")
    try:
        raw = con.execute("SELECT json_serialize_sql(?)", [sql]).fetchone()
    except duckdb.Error as exc:
        raise SqlSyntaxError(f"DuckDB could not parse SQL: {exc}") from exc
    finally:
        con.close()
    if raw is None or not isinstance(raw[0], str):
        raise SqlSyntaxError("DuckDB returned an empty SQL AST")
    parsed = json.loads(raw[0])
    if not isinstance(parsed, dict):
        raise SqlSyntaxError("DuckDB returned a non-object SQL AST")
    return parsed


def _is_dangerous_function(name: str) -> bool:
    lowered = name.lower()
    return lowered in _DANGEROUS_FUNCTION_NAMES or lowered.startswith(
        _DANGEROUS_FUNCTION_PREFIXES
    )


def _strip_code_fence(sql: str) -> str:
    """Remove an optional Markdown code fence emitted by an LLM."""
    stripped = sql.strip()
    if not stripped.startswith("```"):
        return stripped
    lines = stripped.splitlines()
    if len(lines) >= 2 and lines[-1].strip().startswith("```"):
        return "\n".join(lines[1:-1]).strip()
    return stripped


def validate_gold_select(sql: str) -> str:
    """Validate that ``sql`` is one SELECT reading only ``gold.*`` tables.

    Args:
        sql: Candidate SQL text, possibly fenced by a Markdown code block.

    Returns:
        The cleaned SQL text (code fence removed) safe to execute read-only.

    Raises:
        SqlPolicyViolationError: For DDL/DML, multi-statement input, table functions,
            dangerous function calls, or tables outside the ``gold`` schema.
        SqlSyntaxError: When DuckDB cannot parse the SELECT syntax.
    """
    if not isinstance(sql, str):
        raise SqlPolicyViolationError("SQL must be a string")
    cleaned = _strip_code_fence(sql)
    if not cleaned:
        raise SqlPolicyViolationError("SQL is empty")
    if "\x00" in cleaned:
        raise SqlPolicyViolationError("SQL contains a null byte")

    ast = _serialize_sql_ast(cleaned)
    if ast.get("error") is True:
        error_message = str(ast.get("error_message") or "unknown parse error")
        error_type = str(ast.get("error_type") or "")
        if error_type == "not implemented" or "Only SELECT" in error_message:
            raise SqlPolicyViolationError(
                f"Only a single SELECT statement is allowed: {error_message}"
            )
        raise SqlSyntaxError(f"SQL syntax error: {error_message}")

    statements = ast.get("statements")
    if not isinstance(statements, list) or len(statements) != 1:
        count = len(statements) if isinstance(statements, list) else 0
        raise SqlPolicyViolationError(
            f"Exactly one SELECT statement is allowed, received {count}"
        )
    statement = statements[0]
    if not isinstance(statement, dict):
        raise SqlPolicyViolationError("SQL statement AST is malformed")

    cte_names: set[str] = set()
    for node in _iter_dicts(statement):
        cte_map = node.get("cte_map")
        if not isinstance(cte_map, dict):
            continue
        entries = cte_map.get("map")
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if isinstance(entry, dict) and isinstance(entry.get("key"), str):
                cte_names.add(entry["key"].lower())

    gold_tables: list[str] = []
    for node in _iter_dicts(statement):
        node_type = node.get("type")
        if (
            isinstance(node_type, str)
            and node_type.endswith("_NODE")
            and node_type not in _ALLOWED_STATEMENT_TYPES
        ):
            raise SqlPolicyViolationError(
                f"Statement AST node {node_type!r} is not a SELECT"
            )
        if isinstance(node_type, str) and node_type in _FORBIDDEN_SOURCE_TYPES:
            raise SqlPolicyViolationError(
                "Only plain SELECT queries over gold.* tables are allowed"
            )
        if node.get("show_type"):
            raise SqlPolicyViolationError(
                "DESCRIBE/SUMMARIZE statements are not allowed; use SELECT"
            )
        if node.get("class") == "FUNCTION":
            function_name = node.get("function_name")
            if isinstance(function_name, str) and _is_dangerous_function(function_name):
                raise SqlPolicyViolationError(
                    f"Function {function_name!r} is not allowed in Gold SQL"
                )
        if node_type != "BASE_TABLE":
            continue
        catalog = str(node.get("catalog_name") or "").strip().lower()
        schema = str(node.get("schema_name") or "").strip().lower()
        table = str(node.get("table_name") or "").strip().lower()
        if not schema and not catalog and table in cte_names:
            continue
        if catalog:
            raise SqlPolicyViolationError(
                f"Cross-catalog table reference is not allowed: {catalog}.{schema}.{table}"
            )
        if schema != GOLD_SCHEMA:
            raise SqlPolicyViolationError(
                f"Only gold.* tables are allowed, got {schema or '<unqualified>'}.{table}"
            )
        if not _SAFE_IDENTIFIER.fullmatch(table):
            raise SqlPolicyViolationError(f"Invalid Gold table identifier: {table!r}")
        gold_tables.append(table)

    if not gold_tables:
        raise SqlPolicyViolationError(
            "Query must SELECT from at least one gold.* table"
        )
    return cleaned


def resolve_gold_warehouse_path(settings: Settings | None = None) -> Path:
    """Resolve the DuckDB warehouse path holding the Gold schema."""
    resolved = settings if settings is not None else Settings()
    return resolved.delta_root.parent / "control_tower.duckdb"


def open_gold_read_only(warehouse_path: Path) -> duckdb.DuckDBPyConnection:
    """Open the DuckDB Gold warehouse strictly read-only with I/O locked down."""
    resolved = Path(warehouse_path).expanduser()
    if not resolved.is_file():
        raise GoldWarehouseError(
            f"Gold DuckDB warehouse not found at {resolved}; run `make pipeline` first"
        )
    try:
        con = duckdb.connect(str(resolved), read_only=True)
    except duckdb.Error as exc:
        raise GoldWarehouseError(
            f"Could not open DuckDB warehouse read-only at {resolved}: {exc}"
        ) from exc
    try:
        row = con.execute(
            "SELECT count(*) FROM duckdb_tables() WHERE schema_name = ?",
            [GOLD_SCHEMA],
        ).fetchone()
        if row is None or int(row[0]) == 0:
            raise GoldWarehouseError(
                f"DuckDB warehouse at {resolved} has no gold.* tables; "
                "run `make pipeline` first"
            )
        con.execute("SET enable_external_access = false")
    except GoldWarehouseError:
        con.close()
        raise
    except duckdb.Error as exc:
        con.close()
        raise GoldWarehouseError(
            f"Could not secure DuckDB Gold connection at {resolved}: {exc}"
        ) from exc
    return con


def _run_gold_query(
    con: duckdb.DuckDBPyConnection,
    sql: str,
    *,
    warehouse_path: Path,
) -> QueryResult:
    """Execute one validated SELECT on an already open read-only connection."""
    try:
        cursor = con.execute(sql)
        description = cursor.description or ()
        columns = tuple(str(item[0]) for item in description)
        fetched = cursor.fetchall()
    except duckdb.Error as exc:
        raise GoldExecutionError(f"{type(exc).__name__}: {exc}") from exc
    _validate_result_columns(columns, warehouse_path=warehouse_path)
    rows = tuple(dict(zip(columns, row, strict=True)) for row in fetched)
    return QueryResult(columns=columns, rows=rows)


def _validate_result_columns(columns: Sequence[str], *, warehouse_path: Path) -> None:
    """Ensure the result carries the canonical exposure columns."""
    missing = sorted(_REQUIRED_RESULT_COLUMNS - set(columns))
    if missing:
        raise ResultContractError(
            f"Gold query result missing required columns {missing}; "
            f"query the canonical columns from {warehouse_path.name}"
        )


def execute_gold_select(
    warehouse_path: Path,
    sql: str,
    *,
    connection: duckdb.DuckDBPyConnection | None = None,
) -> QueryResult:
    """Validate and execute a Gold SELECT on a read-only DuckDB connection."""
    validated = validate_gold_select(sql)
    if connection is not None:
        return _run_gold_query(
            connection, validated, warehouse_path=Path(warehouse_path)
        )
    con = open_gold_read_only(warehouse_path)
    try:
        return _run_gold_query(con, validated, warehouse_path=Path(warehouse_path))
    finally:
        con.close()


def _json_safe(value: Any) -> Any:
    """Convert DuckDB/Arrow scalar values to deterministic JSON-compatible data."""
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        return None
    if isinstance(value, Mapping):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return value


def _as_float(value: Any, default: float = 0.0) -> float:
    """Coerce a numeric DuckDB value to a finite float."""
    if value is None or isinstance(value, bool):
        return default
    try:
        result = float(value)
    except (TypeError, ValueError):
        return default
    if math.isnan(result) or math.isinf(result):
        return default
    return result


def _as_int(value: Any, default: int = 0) -> int:
    """Coerce a numeric DuckDB value to an integer."""
    if value is None or isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _parse_datetime(value: Any) -> datetime | None:
    """Parse an ISO string/DuckDB datetime into an aware UTC datetime."""
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, date):
        parsed = datetime(value.year, value.month, value.day, tzinfo=UTC)
    elif isinstance(value, str):
        candidate = value.strip().replace("Z", "+00:00")
        if not candidate:
            return None
        try:
            parsed = datetime.fromisoformat(candidate)
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _split_ids(value: Any) -> set[str]:
    """Split a comma-aggregated node/mode/edge id column into identifiers."""
    if value is None:
        return set()
    if isinstance(value, (list, tuple, set, frozenset)):
        return {str(item).strip() for item in value if str(item).strip()}
    return {part.strip() for part in str(value).split(",") if part.strip()}


def _order_bucket(row: Mapping[str, Any], reference_time: datetime) -> int:
    """Map an order's ``due_at`` to its 0..11 six-hour demand bucket."""
    due_at = _parse_datetime(row.get("due_at"))
    if due_at is None:
        return 0
    offset_hours = (due_at - reference_time).total_seconds() / 3600.0
    bucket = math.floor((offset_hours - 1e-9) / BUCKET_HOURS)
    return max(0, min(BUCKET_COUNT - 1, bucket))


def _row_touches_disruption(
    row: Mapping[str, Any],
    *,
    disrupted_nodes: set[str],
    disrupted_edges: set[str],
    disrupted_modes: set[str],
) -> bool:
    """Return whether a Gold order route intersects the incident disruption."""
    if not (disrupted_nodes or disrupted_edges or disrupted_modes):
        return True
    origin_nodes = _split_ids(row.get("route_origin_nodes"))
    destination_nodes = _split_ids(row.get("route_destination_nodes"))
    hub_id = row.get("hub_id")
    nodes = origin_nodes | destination_nodes
    if isinstance(hub_id, str) and hub_id:
        nodes.add(hub_id)
    if nodes & disrupted_nodes:
        return True
    if _split_ids(row.get("route_edge_ids")) & disrupted_edges:
        return True
    return bool(
        {mode.upper() for mode in _split_ids(row.get("route_modes"))} & disrupted_modes
    )


def compute_temporal_exposure(
    rows: Sequence[Mapping[str, Any]],
    incident: ImpactIncident,
    *,
    reference_time: datetime | None = None,
) -> tuple[
    tuple[TemporalExposureBucket, ...],
    tuple[str, ...],
    tuple[str, ...],
    tuple[str, ...],
    dict[str, float],
    int | None,
]:
    """Compute deterministic T+0..T+72h exposure from Gold order rows.

    Returns:
        ``(cascade_72h, affected_order_ids, affected_customer_ids,
        affected_vip_ids, hub_depletion_hours, first_cliff_bucket)``.
    """
    ref = (reference_time or BASE_TIME).astimezone(UTC)
    disrupted_nodes = {str(item) for item in incident.disrupted_node_ids}
    disrupted_edges = {str(item) for item in incident.disrupted_edge_ids}
    disrupted_modes = {str(item).upper() for item in incident.disrupted_modes}
    start_bucket = incident.start_bucket
    end_bucket = min(
        BUCKET_COUNT,
        start_bucket + math.ceil(incident.duration_hours / BUCKET_HOURS),
    )
    loss_fraction = incident.capacity_loss_pct / 100.0

    normalized_rows: list[tuple[dict[str, Any], int]] = []
    for raw_row in rows:
        row = dict(raw_row)
        bucket = _order_bucket(row, ref)
        normalized_rows.append((row, bucket))

    def in_window(bucket: int) -> bool:
        return start_bucket <= bucket < end_bucket

    affected_pairs: list[tuple[dict[str, Any], int]] = []
    for row, bucket in normalized_rows:
        if not in_window(bucket):
            continue
        if _row_touches_disruption(
            row,
            disrupted_nodes=disrupted_nodes,
            disrupted_edges=disrupted_edges,
            disrupted_modes=disrupted_modes,
        ):
            affected_pairs.append((row, bucket))

    affected_order_ids = tuple(
        sorted({str(row["order_id"]) for row, _ in affected_pairs})
    )
    affected_customer_ids = tuple(
        sorted({str(row["customer_id"]) for row, _ in affected_pairs})
    )
    affected_vip_ids = tuple(
        sorted(
            {
                str(row["customer_id"])
                for row, _ in affected_pairs
                if str(row.get("customer_tier") or "").upper() == "VIP"
            }
        )
    )

    hub_depletion: dict[str, list[float]] = defaultdict(list)
    hub_cliffs: dict[str, float] = {}
    for row, _ in affected_pairs:
        hub_id = row.get("hub_id")
        depletion = row.get("hours_to_buffer_depletion")
        if isinstance(hub_id, str) and hub_id and depletion is not None:
            hub_depletion[hub_id].append(_as_float(depletion))
        customer_id = str(row["customer_id"])
        if str(row.get("customer_tier") or "").upper() == "VIP":
            cliff_eur = _as_float(row.get("stoppage_cliff_eur"))
            hub_cliffs[customer_id] = max(hub_cliffs.get(customer_id, 0.0), cliff_eur)
    hub_depletion_hours = {
        hub_id: round(min(values), 1)
        for hub_id, values in sorted(hub_depletion.items())
        if values
    }
    stockout_onset = min(hub_depletion_hours.values()) if hub_depletion_hours else 0.0
    vip_cliff_buckets: dict[str, int] = {}
    for row, _ in affected_pairs:
        customer_id = str(row["customer_id"])
        if str(row.get("customer_tier") or "").upper() != "VIP":
            continue
        threshold_hours = _as_float(row.get("stoppage_threshold_hours"))
        raw_hour = max(
            start_bucket * BUCKET_HOURS + threshold_hours,
            stockout_onset,
        )
        cliff_bucket = min(BUCKET_COUNT, math.ceil(raw_hour / BUCKET_HOURS))
        previous = vip_cliff_buckets.get(customer_id)
        if previous is None or cliff_bucket < previous:
            vip_cliff_buckets[customer_id] = cliff_bucket

    buckets_by_index: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for row, bucket in affected_pairs:
        buckets_by_index[bucket].append(row)

    cascade: list[TemporalExposureBucket] = []
    cumulative = 0.0
    for bucket_index in range(BUCKET_COUNT):
        active = in_window(bucket_index)
        exposed_rows = buckets_by_index.get(bucket_index, []) if active else []
        exposed_orders = tuple(sorted({str(row["order_id"]) for row in exposed_rows}))
        exposed_tonnes = round(
            sum(_as_float(row.get("quantity_t")) for row in exposed_rows), 3
        )
        uncovered = round(exposed_tonnes * loss_fraction, 3)
        customers = {str(row["customer_id"]) for row in exposed_rows}
        sla_exposure = round(
            sum(
                max(
                    (
                        _as_float(row.get("sla_penalty_eur_per_hour"))
                        for row in exposed_rows
                        if str(row["customer_id"]) == customer_id
                    ),
                    default=0.0,
                )
                for customer_id in customers
            )
            * BUCKET_HOURS,
            2,
        )
        route_exposure = round(
            sum(_as_float(row.get("route_cost_eur")) for row in exposed_rows), 2
        )
        triggered_this_bucket = sorted(
            vip
            for vip, cliff_bucket in vip_cliff_buckets.items()
            if cliff_bucket == bucket_index
        )
        cliff_exposure = round(
            sum(hub_cliffs.get(vip, 0.0) for vip in triggered_this_bucket), 2
        )
        cliff_triggered = tuple(
            sorted(
                vip
                for vip, cliff_bucket in vip_cliff_buckets.items()
                if cliff_bucket <= bucket_index
            )
        )
        total_bucket = round(sla_exposure + cliff_exposure + route_exposure, 2)
        cumulative = round(cumulative + total_bucket, 2)
        cascade.append(
            TemporalExposureBucket(
                bucket_index=bucket_index,
                bucket_start_hour=bucket_index * BUCKET_HOURS,
                bucket_end_hour=(bucket_index + 1) * BUCKET_HOURS,
                active_disruption=active,
                exposed_order_ids=exposed_orders,
                exposed_tonnes=exposed_tonnes,
                uncovered_demand_t=uncovered,
                sla_exposure_eur=sla_exposure,
                cliff_exposure_eur=cliff_exposure,
                route_exposure_eur=route_exposure,
                total_exposure_eur=total_bucket,
                cumulative_exposure_eur=cumulative,
                cliff_triggered_vip_ids=cliff_triggered,
            )
        )

    first_cliff = min(vip_cliff_buckets.values()) if vip_cliff_buckets else None
    return (
        tuple(cascade),
        affected_order_ids,
        affected_customer_ids,
        affected_vip_ids,
        hub_depletion_hours,
        first_cliff,
    )


def _proposal_text(proposal: str | SqlDraft) -> str:
    """Extract SQL text from a string or structured draft."""
    if isinstance(proposal, SqlDraft):
        return proposal.sql
    if isinstance(proposal, str):
        return proposal
    msg = f"SQL proposer returned unsupported type: {type(proposal).__name__}"
    raise TypeError(msg)


def run_impact_sql(
    incident: ImpactIncident | Mapping[str, Any] | BaseModel,
    *,
    warehouse_path: Path,
    proposer: SqlProposer | None = None,
    max_attempts: int = MAX_SQL_ATTEMPTS,
    reference_time: datetime | None = None,
) -> ImpactSqlResult:
    """Run the Impact SQL agent with AST guard and bounded error-feedback retry.

    Args:
        incident: Incident payload (``IncidentSpec``, mapping or model).
        warehouse_path: Path to the DuckDB warehouse containing ``gold.*``.
        proposer: LLM/SQL proposer callable; defaults to the deterministic
            canonical Gold query.
        max_attempts: Total attempts, capped at 3.
        reference_time: Reference timestamp for ``due_at`` bucket mapping.

    Returns:
        Validated SQL, attempt history and deterministic 72 h cascade exposure.

    Raises:
        ValueError: If ``max_attempts`` is outside ``1..3``.
        SqlPolicyViolationError: Immediately when AST validation rejects SQL.
        GoldWarehouseError: When the Gold warehouse is missing/unusable.
        SqlRetryExhaustedError: When all attempts fail execution/contracts.
    """
    if not 1 <= max_attempts <= MAX_SQL_ATTEMPTS:
        raise ValueError(
            f"max_attempts must be between 1 and {MAX_SQL_ATTEMPTS}, got {max_attempts}"
        )
    normalized_incident = coerce_impact_incident(incident)
    active_proposer: SqlProposer = (
        proposer if proposer is not None else deterministic_sql_proposer
    )
    con = open_gold_read_only(warehouse_path)
    errors: list[SqlAttemptError] = []
    previous_sql: str | None = None
    previous_error: str | None = None
    try:
        for attempt in range(1, max_attempts + 1):
            request = SqlGenerationRequest(
                incident=normalized_incident,
                attempt=attempt,
                max_attempts=max_attempts,
                previous_sql=previous_sql,
                previous_error=previous_error,
                error_history=tuple(errors),
            )
            candidate = _proposal_text(active_proposer(request))
            try:
                validated = validate_gold_select(candidate)
            except SqlSyntaxError as exc:
                message = str(exc)
                errors.append(
                    SqlAttemptError(attempt=attempt, stage="syntax", message=message)
                )
                logger.warning(
                    "impact_sql syntax error on attempt %d: %s", attempt, message
                )
                previous_sql = candidate
                previous_error = message
                continue
            try:
                query_result = _run_gold_query(
                    con, validated, warehouse_path=Path(warehouse_path)
                )
            except (GoldExecutionError, ResultContractError) as exc:
                stage: Literal["execution", "contract"] = (
                    "contract" if isinstance(exc, ResultContractError) else "execution"
                )
                message = str(exc)
                errors.append(
                    SqlAttemptError(attempt=attempt, stage=stage, message=message)
                )
                logger.warning(
                    "impact_sql %s error on attempt %d: %s", stage, attempt, message
                )
                previous_sql = validated
                previous_error = message
                continue

            (
                cascade,
                affected_orders,
                affected_customers,
                affected_vips,
                hub_depletion,
                first_cliff,
            ) = compute_temporal_exposure(
                query_result.rows,
                normalized_incident,
                reference_time=reference_time,
            )
            json_rows = tuple(
                {str(key): _json_safe(value) for key, value in row.items()}
                for row in query_result.rows
            )
            total_exposure = round(
                sum(bucket.total_exposure_eur for bucket in cascade), 2
            )
            peak_exposure = max(
                (bucket.total_exposure_eur for bucket in cascade), default=0.0
            )
            total_uncovered = round(
                sum(bucket.uncovered_demand_t for bucket in cascade), 3
            )
            return ImpactSqlResult(
                incident_id=normalized_incident.incident_id,
                sql=validated,
                attempts=attempt,
                retry_errors=tuple(item.message for item in errors),
                error_history=tuple(errors),
                rows_returned=len(query_result.rows),
                query_columns=query_result.columns,
                query_rows=json_rows,
                affected_order_ids=affected_orders,
                affected_customer_ids=affected_customers,
                affected_vip_ids=affected_vips,
                cascade_72h=cascade,
                hub_depletion_hours=hub_depletion,
                first_cliff_bucket=first_cliff,
                total_uncovered_demand_t=total_uncovered,
                total_exposure_eur=total_exposure,
                peak_bucket_exposure_eur=round(peak_exposure, 2),
            )
    finally:
        con.close()

    error_summary = "; ".join(
        f"attempt {item.attempt} [{item.stage}]: {item.message}" for item in errors
    )
    raise SqlRetryExhaustedError(
        f"Impact SQL failed after {max_attempts} attempts: {error_summary}",
        attempts=max_attempts,
        errors=errors,
    )


def impact_sql_node(
    state: Mapping[str, Any],
    *,
    warehouse_path: Path | None = None,
    proposer: SqlProposer | None = None,
    settings: Settings | None = None,
    max_attempts: int = MAX_SQL_ATTEMPTS,
) -> dict[str, Any]:
    """LangGraph node wrapper returning a JSON-serializable ``sql_impact`` state.

    The node accepts the incident under ``state["incident"]`` (or directly on
    the state mapping when it contains ``incident_id``) and optional
    ``state["reference_time"]``.
    """
    incident_payload: Any = state.get("incident")
    if incident_payload is None:
        if "incident_id" in state:
            incident_payload = state
        else:
            raise ValueError("impact_sql_node state must include an 'incident'")
    resolved_warehouse = (
        Path(warehouse_path)
        if warehouse_path is not None
        else resolve_gold_warehouse_path(settings)
    )
    resolved_proposer = (
        proposer if proposer is not None else resolve_sql_proposer(settings)
    )
    reference_time = state.get("reference_time")
    parsed_reference: datetime | None = None
    if isinstance(reference_time, datetime):
        parsed_reference = reference_time
    elif isinstance(reference_time, str):
        parsed_reference = _parse_datetime(reference_time)
    result = run_impact_sql(
        incident_payload,
        warehouse_path=resolved_warehouse,
        proposer=resolved_proposer,
        max_attempts=max_attempts,
        reference_time=parsed_reference,
    )
    return {"sql_impact": result.model_dump(mode="json")}
