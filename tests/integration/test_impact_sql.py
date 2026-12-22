"""E2E contract tests for the Impact SQL agent against real DuckDB Gold (F2-03)."""

from __future__ import annotations

import json
from pathlib import Path

import duckdb
import pytest

from control_tower.config import Settings
from control_tower.graph.nodes.impact_sql import (
    CANONICAL_GOLD_SQL,
    ImpactIncident,
    SqlGenerationRequest,
    SqlPolicyViolationError,
    SqlRetryExhaustedError,
    SqlSyntaxError,
    deterministic_sql_proposer,
    impact_sql_node,
    open_gold_read_only,
    run_impact_sql,
    validate_gold_select,
)
from control_tower.lakehouse.ingest import run_pipeline
from control_tower.synthetic.generator import IncidentSpec, generate_dataset

REPO_ROOT = Path(__file__).resolve().parents[2]
SNAPSHOT_DIR = REPO_ROOT / "data" / "external" / "snapshots"


class ScriptedProposer:
    """Fake LLM emitting scripted SQL while recording retry feedback."""

    def __init__(self, sqls: list[str]) -> None:
        self.sqls = sqls
        self.requests: list[SqlGenerationRequest] = []

    def __call__(self, request: SqlGenerationRequest) -> str:
        self.requests.append(request)
        index = min(len(self.requests) - 1, len(self.sqls) - 1)
        return self.sqls[index]


@pytest.fixture(scope="module")
def gold_warehouse(
    tmp_path_factory: pytest.TempPathFactory,
) -> tuple[Path, tuple[IncidentSpec, ...]]:
    """Materialize the real dbt Gold warehouse once for the module."""
    tmp_path = tmp_path_factory.mktemp("impact_sql")
    dataset = generate_dataset()
    warehouse_path = tmp_path / "control_tower.duckdb"
    settings = Settings(
        delta_root=tmp_path / "delta",
        external_feeds_mode="snapshot",
    )
    report = run_pipeline(
        settings,
        dataset=dataset,
        snapshot_dir=SNAPSHOT_DIR,
        warehouse_path=warehouse_path,
        write_report=False,
    )
    assert report.healthy
    return warehouse_path, dataset.incidents


def _s1_incident(incidents: tuple[IncidentSpec, ...]) -> IncidentSpec:
    for incident in incidents:
        if incident.scenario_code == "S1":
            return incident
    pytest.fail("S1 incident missing from synthetic dataset")
    raise AssertionError("unreachable")


def test_impact_sql_retries_injected_error_and_recovers_within_3(
    gold_warehouse: tuple[Path, tuple[IncidentSpec, ...]],
) -> None:
    warehouse_path, incidents = gold_warehouse
    incident = _s1_incident(incidents)
    proposer = ScriptedProposer(
        [
            "SELECT e.order_id, e.column_that_does_not_exist FROM gold.order_exposure AS e",
            CANONICAL_GOLD_SQL,
        ]
    )

    result = run_impact_sql(
        incident,
        warehouse_path=warehouse_path,
        proposer=proposer,
    )

    assert result.attempts == 2 <= 3
    assert len(proposer.requests) == 2
    assert len(result.retry_errors) == 1
    assert "column_that_does_not_exist" in result.retry_errors[0]
    assert result.error_history[0].attempt == 1
    assert result.error_history[0].stage == "execution"
    second_request = proposer.requests[1]
    assert second_request.attempt == 2
    assert second_request.previous_error is not None
    assert "column_that_does_not_exist" in second_request.previous_error
    assert second_request.previous_sql is not None
    assert "column_that_does_not_exist" in second_request.previous_sql

    assert result.rows_returned == 888
    assert len(result.query_rows) == 888
    assert len(result.cascade_72h) == 12
    assert [bucket.bucket_start_hour for bucket in result.cascade_72h] == [
        0,
        6,
        12,
        18,
        24,
        30,
        36,
        42,
        48,
        54,
        60,
        66,
    ]
    assert result.cascade_72h[0].active_disruption is True
    assert result.cascade_72h[-1].active_disruption is True
    assert "CUST-IBERPLAST" in result.affected_vip_ids
    assert result.affected_order_ids
    assert result.total_uncovered_demand_t > 0.0
    assert result.total_exposure_eur > 0.0
    assert result.peak_bucket_exposure_eur > 0.0
    assert result.first_cliff_bucket is not None
    assert sum(bucket.total_exposure_eur for bucket in result.cascade_72h) == (
        pytest.approx(result.total_exposure_eur)
    )


def test_impact_sql_recovers_from_contract_error_within_3(
    gold_warehouse: tuple[Path, tuple[IncidentSpec, ...]],
) -> None:
    warehouse_path, incidents = gold_warehouse
    proposer = ScriptedProposer(
        [
            "SELECT order_id FROM gold.order_exposure",
            CANONICAL_GOLD_SQL,
        ]
    )
    result = run_impact_sql(
        _s1_incident(incidents),
        warehouse_path=warehouse_path,
        proposer=proposer,
    )
    assert result.attempts == 2
    assert result.error_history[0].stage == "contract"
    assert "missing required columns" in result.retry_errors[0]


def test_impact_sql_syntax_error_is_fed_back_and_recovered(
    gold_warehouse: tuple[Path, tuple[IncidentSpec, ...]],
) -> None:
    warehouse_path, incidents = gold_warehouse
    proposer = ScriptedProposer(
        [
            "SELECT * FORM gold.order_exposure",
            CANONICAL_GOLD_SQL,
        ]
    )
    result = run_impact_sql(
        _s1_incident(incidents),
        warehouse_path=warehouse_path,
        proposer=proposer,
    )
    assert result.attempts == 2
    assert result.error_history[0].stage == "syntax"
    assert proposer.requests[1].previous_error is not None


def test_impact_sql_blocks_ddl_before_execution(
    gold_warehouse: tuple[Path, tuple[IncidentSpec, ...]],
) -> None:
    warehouse_path, incidents = gold_warehouse
    proposer = ScriptedProposer(["DROP TABLE gold.order_exposure"])

    with pytest.raises(SqlPolicyViolationError):
        run_impact_sql(
            _s1_incident(incidents),
            warehouse_path=warehouse_path,
            proposer=proposer,
        )

    assert len(proposer.requests) == 1
    con = duckdb.connect(str(warehouse_path), read_only=True)
    try:
        assert con.execute("SELECT count(*) FROM gold.order_exposure").fetchone() == (
            888,
        )
    finally:
        con.close()


def test_impact_sql_stops_after_3_failed_attempts(
    gold_warehouse: tuple[Path, tuple[IncidentSpec, ...]],
) -> None:
    warehouse_path, incidents = gold_warehouse
    bad_sql = "SELECT e.missing_column FROM gold.order_exposure AS e"
    proposer = ScriptedProposer([bad_sql])

    with pytest.raises(SqlRetryExhaustedError) as exc_info:
        run_impact_sql(
            _s1_incident(incidents),
            warehouse_path=warehouse_path,
            proposer=proposer,
        )

    assert exc_info.value.attempts == 3
    assert len(exc_info.value.errors) == 3
    assert len(proposer.requests) == 3
    assert [request.attempt for request in proposer.requests] == [1, 2, 3]
    assert proposer.requests[1].previous_error is not None
    assert proposer.requests[2].previous_error is not None
    assert len(proposer.requests[2].error_history) == 2


def test_impact_sql_read_only_connection_and_node_state(
    gold_warehouse: tuple[Path, tuple[IncidentSpec, ...]],
) -> None:
    warehouse_path, incidents = gold_warehouse
    con = open_gold_read_only(warehouse_path)
    try:
        assert con.execute("SELECT current_setting('access_mode')").fetchone() == (
            "read_only",
        )
        enabled = con.execute(
            "SELECT current_setting('enable_external_access')"
        ).fetchone()
        assert enabled == (False,)
    finally:
        con.close()

    state = impact_sql_node(
        {"incident": _s1_incident(incidents).model_dump(mode="json")},
        warehouse_path=warehouse_path,
        proposer=deterministic_sql_proposer,
    )
    payload = state["sql_impact"]
    assert payload["incident_id"] == "INC-F1-01"
    assert payload["attempts"] == 1
    assert len(payload["cascade_72h"]) == 12
    assert payload["cascade_72h"][0]["bucket_start_hour"] == 0
    assert payload["cascade_72h"][-1]["bucket_end_hour"] == 72
    assert json.dumps(state)


def test_impact_sql_rejects_invalid_attempt_budget(
    gold_warehouse: tuple[Path, tuple[IncidentSpec, ...]],
) -> None:
    warehouse_path, incidents = gold_warehouse
    with pytest.raises(ValueError):
        run_impact_sql(
            _s1_incident(incidents),
            warehouse_path=warehouse_path,
            max_attempts=4,
        )


def test_impact_sql_rejects_incident_with_invalid_bucket() -> None:
    with pytest.raises(ValueError):
        ImpactIncident(incident_id="INC-BAD", start_bucket=12)


def test_impact_sql_syntax_error_type_is_distinct() -> None:
    with pytest.raises(SqlSyntaxError):
        validate_gold_select("SELECT FROM")
