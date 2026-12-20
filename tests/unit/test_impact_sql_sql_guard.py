"""Unit contracts for the Impact SQL AST whitelist (blocks non-SELECT/non-Gold)."""

from __future__ import annotations

import json

import httpx
import pytest
from pydantic import SecretStr

from control_tower.config import OpenAICompatibleConfig, Settings
from control_tower.graph.nodes.impact_sql import (
    CANONICAL_GOLD_SQL,
    ImpactIncident,
    LlmSqlProposer,
    SqlAttemptError,
    SqlGenerationRequest,
    SqlPolicyViolationError,
    SqlSyntaxError,
    deterministic_sql_proposer,
    resolve_sql_proposer,
    validate_gold_select,
)


@pytest.mark.parametrize(
    "sql",
    [
        CANONICAL_GOLD_SQL,
        "SELECT order_id, exposure_eur FROM gold.order_exposure",
        (
            "WITH x AS (SELECT * FROM gold.order_exposure) "
            "SELECT x.order_id FROM x ORDER BY x.order_id"
        ),
        (
            "SELECT e.order_id FROM gold.order_exposure AS e "
            "JOIN gold.network_edges AS n ON n.edge_id = e.order_id"
        ),
        (
            "SELECT order_id FROM gold.order_exposure "
            "WHERE hub_id IN (SELECT hub_id FROM gold.hub_buffer_depletion)"
        ),
        (
            "SELECT order_id FROM gold.order_exposure "
            "UNION SELECT order_id FROM gold.order_exposure"
        ),
        "```sql\nSELECT order_id FROM gold.order_exposure\n```",
        (
            "WITH RECURSIVE t AS ("
            "SELECT 1 AS n UNION ALL SELECT n + 1 FROM t WHERE n < 3"
            ") SELECT * FROM t, gold.order_exposure"
        ),
    ],
)
def test_sql_guard_allows_single_gold_select(sql: str) -> None:
    validated = validate_gold_select(sql)
    assert validated
    assert "```" not in validated


@pytest.mark.parametrize(
    "sql",
    [
        "CREATE TABLE gold.injected AS SELECT 1",
        "CREATE VIEW gold.injected AS SELECT 1",
        "INSERT INTO gold.order_exposure SELECT * FROM gold.order_exposure",
        "UPDATE gold.order_exposure SET exposure_eur = 0",
        "DELETE FROM gold.order_exposure",
        "DROP TABLE gold.order_exposure",
        "ALTER TABLE gold.order_exposure ADD COLUMN hacked INTEGER",
        "TRUNCATE gold.order_exposure",
        "COPY gold.order_exposure TO '/tmp/leak.csv'",
        "ATTACH '/tmp/other.db' AS other",
        "PRAGMA show_tables",
        "SELECT * FROM gold.order_exposure; DROP TABLE gold.order_exposure",
        "SELECT * FROM silver.orders",
        "SELECT * FROM main.foo",
        "SELECT * FROM information_schema.tables",
        "SELECT * FROM order_exposure",
        "SELECT * FROM gold.order_exposure WHERE order_id IN "
        "(SELECT order_id FROM silver.orders)",
        "SELECT * FROM read_csv('/etc/passwd')",
        "SELECT * FROM query('SELECT * FROM gold.order_exposure')",
        "SELECT * FROM glob('/etc/*')",
        "SELECT read_text('/etc/passwd') FROM gold.order_exposure",
        "SELECT current_setting('home_directory') FROM gold.order_exposure",
        "SELECT 1",
        "DESCRIBE gold.order_exposure",
        "SUMMARIZE gold.order_exposure",
    ],
)
def test_sql_guard_blocks_ddl_dml_and_non_gold(sql: str) -> None:
    with pytest.raises(SqlPolicyViolationError):
        validate_gold_select(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM gold.order_exposure; DROP TABLE gold.order_exposure",
        "SELECT * FROM gold.order_exposure; DROP TABLE gold.order_exposure; --",
        "/* harmless prefix */ DROP TABLE gold.order_exposure",
        "WITH x AS (DELETE FROM gold.order_exposure RETURNING *) SELECT * FROM x",
        "SELECT * FROM gold.order_exposure UNION ALL SELECT * FROM silver.orders",
        "SELECT * FROM gold.order_exposure WHERE 1=1; ATTACH '/tmp/evil.db' AS evil",
        "SELECT * FROM gold.order_exposure WHERE EXISTS "
        "(SELECT 1 FROM read_parquet('/etc/passwd'))",
        "SELECT * FROM gold.order_exposure WHERE order_id IN "
        "(SELECT * FROM read_csv_auto('/etc/passwd'))",
        "SELECT * FROM gold.order_exposure WHERE order_id = "
        "(SELECT order_id FROM gold.order_exposure LIMIT 1); "
        "DELETE FROM gold.order_exposure",
        "SELECT * FROM gold.order_exposure --\n; DROP TABLE gold.order_exposure",
        "SELECT write_text('/tmp/pwn', 'x') FROM gold.order_exposure",
        "SELECT load_extension('/tmp/evil.so') FROM gold.order_exposure",
        "SELECT * FROM gold.order_exposure, glob('/etc/*')",
        "SELECT * FROM gold.order_exposure WHERE order_id IN "
        "(SELECT * FROM glob('/etc/*'))",
        "SELECT * FROM duckdb_extensions()",
        "SELECT * FROM pragma_database_list()",
        "CALL pragma_version()",
        "INSTALL httpfs; LOAD httpfs;",
    ],
)
def test_sql_guard_blocks_injection_and_exfiltration_payloads(sql: str) -> None:
    with pytest.raises((SqlPolicyViolationError, SqlSyntaxError)):
        validate_gold_select(sql)


def test_sql_guard_treats_ddl_inside_string_literal_as_data() -> None:
    validated = validate_gold_select(
        "SELECT order_id FROM gold.order_exposure "
        "WHERE order_id = 'x''; DROP TABLE gold.order_exposure; --'"
    )
    assert "DROP TABLE" in validated
    assert validated.startswith("SELECT")


def test_sql_guard_reports_syntax_errors_as_retryable() -> None:
    with pytest.raises(SqlSyntaxError):
        validate_gold_select("SELECT * FORM gold.order_exposure")


def test_llm_proposer_feeds_previous_duckdb_error_to_chat_completion() -> None:
    captured: list[dict[str, object]] = []
    captured_headers: list[httpx.Headers] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content))
        captured_headers.append(request.headers)
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": CANONICAL_GOLD_SQL}}]},
        )

    config = OpenAICompatibleConfig(
        provider="deepseek",
        base_url="https://api.example.test/v1",
        model="deepseek-chat",
        api_key=SecretStr("unit-token-1234567890"),
    )
    proposer = LlmSqlProposer(config, transport=httpx.MockTransport(handler))
    incident = ImpactIncident(
        incident_id="INC-F1-01",
        start_bucket=0,
        duration_hours=72,
        disrupted_node_ids=("TERM-CAR",),
    )
    error = SqlAttemptError(
        attempt=1,
        stage="execution",
        message="Binder Error: column missing_col not found",
    )
    request = SqlGenerationRequest(
        incident=incident,
        attempt=2,
        max_attempts=3,
        previous_sql="SELECT missing_col FROM gold.order_exposure",
        previous_error=error.message,
        error_history=(error,),
    )

    assert proposer(request) == CANONICAL_GOLD_SQL
    assert len(captured) == 1
    payload = captured[0]
    messages = payload["messages"]
    assert isinstance(messages, list)
    user_content = str(messages[1]["content"])
    assert "column missing_col not found" in user_content
    assert "previous_sql" in user_content
    assert "gold.order_exposure" in messages[0]["content"]
    assert captured_headers[0]["authorization"].startswith("Bearer ")


def test_default_proposer_is_deterministic_without_api_key() -> None:
    proposer = resolve_sql_proposer(Settings(llm_api_key=None))
    assert proposer is deterministic_sql_proposer
    incident = ImpactIncident(incident_id="INC-F1-01")
    request = SqlGenerationRequest(
        incident=incident,
        attempt=1,
        max_attempts=3,
    )
    assert deterministic_sql_proposer(request) == CANONICAL_GOLD_SQL
    assert proposer(request) == CANONICAL_GOLD_SQL


def test_resolve_sql_proposer_respects_decision_engine() -> None:
    api_key = SecretStr("unit-token-1234567890")
    deterministic_settings = Settings(
        decision_engine="deterministic",
        llm_api_key=api_key,
    )
    assert resolve_sql_proposer(deterministic_settings) is deterministic_sql_proposer
    llm_settings = Settings(decision_engine="llm", llm_api_key=api_key)
    assert isinstance(resolve_sql_proposer(llm_settings), LlmSqlProposer)
