"""Six-scenario Chaos Harness (``uv run chaos``, F3-03) with a JSON API report.

Each scenario injects a real failure mode and drives the production code path:

* ``CH-01`` — live HTTP 500/timeout across all 5 external Iberian feeds ->
  exponential backoff, SHA-256 snapshot fallback and degradation tags.
* ``CH-02`` — S1 Addendum Clause 7.2 (+183% SLA penalty, 85,000 EUR cliff) ->
  ``CRITICAL`` contradiction with valid PyMuPDF bbox, escalation, blocked
  auto-commit.
* ``CH-03`` — Bronze schema drift (``delay_mins -> eta_slip_minutes``),
  ``-450 t`` stock corruption and malformed DGT XML -> Silver promotion,
  quarantine coverage and counterfactual impact proof.
* ``CH-04`` — malformed SQL + nonexistent column -> bounded retry (<= 3)
  with DuckDB error feedback, ground-truth match and non-SELECT AST block.
* ``CH-05`` — duplicate ``erp_executor`` invocation -> exactly one DB mutation
  guarded by ``erp.execution_ledger`` with recorded diff/legal digests.
* ``CH-06`` — S4 Puertollano + Rail ban outage -> honest ``INFEASIBLE`` + IIS
  with shortfall, verifier blocks a hallucinated relaxed plan, and
  ``waiver_arbitrage`` surfaces the lawful Clause 9.2 spot-charter rescue.
"""

from __future__ import annotations

import argparse
import importlib
import json
import logging
import sys
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import duckdb
import httpx
from pydantic import BaseModel, ConfigDict, Field

from control_tower.config import Settings
from control_tower.db.postgres import apply_migrations, connect
from control_tower.domain.models import (
    DemandEntry,
    DisruptionWindow,
    DomainEdge,
    DomainNode,
    DomainSku,
    InventoryEntry,
    OperatorConstraint,
    SolverProblem,
)
from control_tower.domain.sensitivity import analyze_sensitivity
from control_tower.domain.solver import solve_pareto_frontier, solve_single
from control_tower.domain.verifier import verify_plan
from control_tower.external.dgt_datex2 import load_raw_snapshot
from control_tower.external.snapshots import load_manifest
from control_tower.graph.decision_engine import DeterministicDecisionEngine
from control_tower.graph.nodes.contracts_rag import (
    ContractContradiction,
    run_contracts_rag,
    verify_contract_citation,
)
from control_tower.graph.nodes.dry_run_diff import (
    DryRunRequest,
    ErpMutation,
    LegalCitation,
    LegalNoticeRequest,
    run_dry_run_diff,
)
from control_tower.graph.nodes.erp_executor import (
    ErpExecutionRequest,
    execute_erp_plan,
)
from control_tower.graph.nodes.impact_sql import (
    CANONICAL_GOLD_SQL,
    SqlGenerationRequest,
    SqlPolicyViolationError,
    deterministic_sql_proposer,
    run_impact_sql,
)
from control_tower.graph.nodes.waiver_arbitrage import run_waiver_arbitrage
from control_tower.graph.verifier_guardrail import run_verifier_guardrail
from control_tower.lakehouse.dirty_injector import canonical_schema_faults
from control_tower.lakehouse.health import QuarantineImpactReport
from control_tower.lakehouse.ingest import (
    PipelineReport,
    collect_external_feed_rows,
    run_pipeline,
)
from control_tower.rag.ingest_pdfs import (
    ChunkRecord,
    build_chunk_records,
    ingest_directory,
)
from control_tower.synthetic.generator import (
    DEFAULT_SEED,
    IncidentSpec,
    SyntheticDataset,
    generate_dataset,
)
from control_tower.synthetic.network import NETWORK
from control_tower.synthetic.pdf_factory import (
    ClauseSpec,
    ContractPage,
    ContractSpec,
    build_contract_corpus,
    default_contract_specs,
)

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_SNAPSHOT_PATH = PROJECT_ROOT / "data" / "external" / "snapshots"
DEFAULT_OUTPUT_PATH = Path("data/outputs/chaos_report.json")
SCHEMA_VERSION = "1.0"

CHAOS_CH05_INCIDENT_ID = "CHAOS-CH05-IDEMPOTENCY"
CHAOS_CH05_THREAD_ID = "chaos-ch05-thread"
CHAOS_CH05_CUSTOMER_ID = "CUST-CHAOS-CH05"
CHAOS_CH05_ORDER_ID = "ORD-CHAOS-CH05"
CHAOS_CH05_SHIPMENT_ID = "SHP-CHAOS-CH05"
CHAOS_CH05_ALLOCATION_ID = "ALLOC-CHAOS-CH05"
CHAOS_CH05_PLAN_ID = "PLAN-CHAOS-CH05"

_EFFECTIVE_AT = datetime(2027, 1, 1, 0, 0, tzinfo=UTC)

StoredStatus = Literal["PASS", "FAIL"]

_FROZEN = ConfigDict(frozen=True, extra="forbid")


class ChaosScenarioResult(BaseModel):
    """Result of one injected chaos scenario, ready for the Workbench UI."""

    model_config = _FROZEN

    scenario_id: str = Field(pattern=r"^CH-0[1-6]$")
    title: str
    fault_injected: str
    acceptance: str
    status: StoredStatus
    passed: bool
    duration_ms: float = Field(ge=0.0)
    summary: str
    evidence: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None


class ChaosReport(BaseModel):
    """Complete 6-scenario chaos report persisted for the FastAPI ``/chaos`` route."""

    model_config = _FROZEN

    schema_version: str = SCHEMA_VERSION
    generated_at: datetime
    seed: int
    requested_mode: str = "isolated_snapshot_and_deterministic"
    total: int = Field(ge=0)
    passed: int = Field(ge=0)
    failed: int = Field(ge=0)
    all_passed: bool
    duration_ms: float = Field(ge=0.0)
    scenarios: tuple[ChaosScenarioResult, ...]


@dataclass(frozen=True, slots=True)
class _ScenarioOutcome:
    summary: str
    evidence: dict[str, Any]


@dataclass(slots=True)
class _ChaosContext:
    snapshot_dir: Path
    dataset: SyntheticDataset
    workspace_dir: Path
    corpus_dir: Path | None
    corpus_chunks: tuple[ChunkRecord, ...]
    warehouse_path: Path | None
    pipeline_report: PipelineReport | None
    database_url: str
    setup_errors: dict[str, str]


@dataclass(frozen=True, slots=True)
class _ScenarioSpec:
    scenario_id: str
    title: str
    fault_injected: str
    acceptance: str
    runner: Callable[[_ChaosContext], _ScenarioOutcome]


def _require(condition: bool, message: str) -> None:
    """Raise a descriptive ``AssertionError`` when a chaos invariant fails."""
    if not condition:
        raise AssertionError(message)


def _number(value: object) -> float:
    """Coerce a JSON scalar fact to float, failing loudly on non-numbers."""
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        raise AssertionError(f"Expected numeric fact, got {value!r}")
    return float(value)


def _spot_charter_spec() -> ContractSpec:
    """Supplemental carrier tariff carrying the Clause 9.2 spot-charter rescue."""
    return ContractSpec(
        pdf_id="CTR-TRANSIBERIA-SPOT",
        filename="CTR-TRANSIBERIA-SPOT.pdf",
        doc_type="CARRIER_TARIFF",
        entity_id="CARRIER-TRANSIBERIA",
        entity_name="TransIberia Logistics S.L.",
        title="Emergency Spot Charter Addendum",
        effective_date="2026-01-01",
        pages=(
            ContractPage(
                heading="Clause 9 - Emergency Spot Charter",
                preamble=(
                    "Dedicated road rescue terms applicable when primary network "
                    "terminals or hubs are infeasible."
                ),
                clauses=(
                    ClauseSpec(
                        clause_id="9.2",
                        section_title="Emergency Spot Charter",
                        text=(
                            "EUR 6,800.00 fee for one dedicated road spot charter "
                            "delivering emergency replenishment to an open network "
                            "terminal during an infeasible disruption window."
                        ),
                    ),
                ),
            ),
        ),
    )


def _prepare_context(
    *,
    snapshot_dir: Path,
    workspace_dir: Path,
    database_url: str | None,
    seed: int,
) -> _ChaosContext:
    """Build the shared isolated corpus, Delta/DuckDB warehouse and DB schema."""
    dataset = generate_dataset(seed=seed)
    resolved_db = database_url if database_url is not None else Settings().database_url
    setup_errors: dict[str, str] = {}

    corpus_dir = workspace_dir / "contracts"
    corpus_chunks: tuple[ChunkRecord, ...] = ()
    try:
        build_contract_corpus(
            corpus_dir,
            (*default_contract_specs(), _spot_charter_spec()),
        )
        corpus_chunks = build_chunk_records(corpus_dir)
    except Exception as exc:  # pragma: no cover - setup guard reports in JSON
        setup_errors["corpus"] = f"{type(exc).__name__}: {exc}"
        logger.exception("Chaos corpus setup failed")

    warehouse_path = workspace_dir / "control_tower.duckdb"
    pipeline_report: PipelineReport | None = None
    try:
        settings = Settings(
            delta_root=workspace_dir / "delta",
            external_feeds_mode="snapshot",
        )
        pipeline_report = run_pipeline(
            settings,
            dataset=dataset,
            snapshot_dir=snapshot_dir,
            warehouse_path=warehouse_path,
            run_dbt=True,
            write_report=False,
        )
    except Exception as exc:  # pragma: no cover - setup guard reports in JSON
        setup_errors["pipeline"] = f"{type(exc).__name__}: {exc}"
        logger.exception("Chaos isolated lakehouse pipeline failed")

    try:
        with connect(resolved_db) as conn:
            apply_migrations(conn)
            conn.commit()
    except Exception as exc:  # pragma: no cover - setup guard reports in JSON
        setup_errors["database"] = f"{type(exc).__name__}: {exc}"
        logger.exception("Chaos PostgreSQL setup failed")

    return _ChaosContext(
        snapshot_dir=snapshot_dir,
        dataset=dataset,
        workspace_dir=workspace_dir,
        corpus_dir=corpus_dir if "corpus" not in setup_errors else None,
        corpus_chunks=corpus_chunks,
        warehouse_path=warehouse_path if "pipeline" not in setup_errors else None,
        pipeline_report=pipeline_report,
        database_url=resolved_db,
        setup_errors=setup_errors,
    )


def _publish_mlflow_tags(tags: Mapping[str, str]) -> dict[str, Any]:
    """Best-effort degradation tags on the active MLflow run when available."""
    tag_payload = dict(tags)
    try:
        mlflow = importlib.import_module("mlflow")
    except ImportError:
        return {
            "published": False,
            "reason": "mlflow_not_installed",
            "tags": tag_payload,
        }
    except Exception as exc:  # pragma: no cover - optional observability backend
        return {
            "published": False,
            "reason": f"mlflow_import_error: {type(exc).__name__}: {exc}",
            "tags": tag_payload,
        }
    try:
        active_run = mlflow.active_run()
    except Exception as exc:  # pragma: no cover - optional observability backend
        return {
            "published": False,
            "reason": f"mlflow_error: {type(exc).__name__}: {exc}",
            "tags": tag_payload,
        }
    if active_run is None:
        return {
            "published": False,
            "reason": "no_active_mlflow_run",
            "tags": tag_payload,
        }
    try:
        for key, value in tag_payload.items():
            mlflow.set_tag(key, value)
    except Exception as exc:  # pragma: no cover - optional observability backend
        return {
            "published": False,
            "reason": f"mlflow_error: {type(exc).__name__}: {exc}",
            "tags": tag_payload,
        }
    return {"published": True, "reason": None, "tags": tag_payload}


class _FaultTransport(httpx.BaseTransport):
    """HTTP transport injecting 500s and read timeouts on every Iberian feed."""

    def __init__(self) -> None:
        """Initialize the transport request log."""
        self.requests: list[str] = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        """Return HTTP 500 or raise a client timeout per upstream host."""
        self.requests.append(str(request.url))
        host = request.url.host or ""
        if "open-meteo" in host or "ree.es" in host:
            raise httpx.ReadTimeout("simulated chaos timeout", request=request)
        return httpx.Response(500, json={"chaos": "injected_http_500"})


class _ScriptedProposer:
    """Deterministic SQL proposer emitting scripted malformed/valid attempts."""

    def __init__(self, sqls: tuple[str, ...]) -> None:
        """Store the scripted SQL sequence and initialize request tracing."""
        self.sqls = sqls
        self.requests: list[SqlGenerationRequest] = []

    def __call__(self, request: SqlGenerationRequest) -> str:
        """Return the SQL scripted for the current attempt index."""
        self.requests.append(request)
        index = min(len(self.requests) - 1, len(self.sqls) - 1)
        return self.sqls[index]


def _incident_by_scenario(
    dataset: SyntheticDataset,
    scenario_code: str,
) -> IncidentSpec:
    """Return the canonical generated incident for a scenario code."""
    for incident in dataset.incidents:
        if incident.scenario_code == scenario_code:
            return incident
    raise ValueError(f"Scenario {scenario_code} missing from synthetic dataset")


def _problem_from_scenario(
    dataset: SyntheticDataset,
    scenario_code: str,
) -> SolverProblem:
    """Materialize the full 72 h SolverProblem for S1 or S4 from the dataset."""
    baseline = dataset.erp_baseline
    incident = _incident_by_scenario(dataset, scenario_code)
    nodes = tuple(
        DomainNode(
            node_id=node.node_id,
            node_type=node.node_type,
            city=node.city,
            province=node.province,
            latitude=node.latitude,
            longitude=node.longitude,
            tier=getattr(node, "tier", None),
            sla_penalty_eur_per_hour=getattr(node, "sla_penalty_eur_per_hour", 0.0),
            stoppage_cliff_eur=getattr(node, "stoppage_cliff_eur", 0.0),
            stoppage_threshold_hours=getattr(node, "stoppage_threshold_hours", 72),
            served_sku_ids=getattr(node, "served_sku_ids", ()),
        )
        for node in NETWORK.nodes
    )
    skus = tuple(
        DomainSku(
            sku_id=sku.sku_id,
            food_grade=sku.food_grade,
            hazardous=sku.hazardous,
            adr_class=sku.adr_class,
            incompatible_sku_ids=sku.incompatible_sku_ids,
        )
        for sku in NETWORK.skus
    )
    edges = tuple(
        DomainEdge(
            edge_id=edge.edge_id,
            source_node_id=edge.source_node_id,
            target_node_id=edge.target_node_id,
            mode=edge.mode,
            distance_km=edge.distance_km,
            transit_hours=edge.transit_hours,
            capacity_t_per_day=edge.capacity_t_per_day,
            cost_eur_per_tonne=edge.cost_eur_per_tonne,
            co2_kg_per_tonne=edge.co2_kg_per_tonne,
            min_lot_tonnes=edge.min_lot_tonnes,
        )
        for edge in NETWORK.edges
    )
    inventory = tuple(
        InventoryEntry(
            node_id=row.node_id, sku_id=row.sku_id, quantity_t=row.quantity_t
        )
        for row in baseline.inventory
    )
    demands = tuple(
        DemandEntry(
            customer_id=order.customer_id,
            sku_id=order.sku_id,
            bucket_index=min(
                11,
                max(
                    0,
                    int((order.due_at - baseline.base_time).total_seconds() // 21_600)
                    - 1,
                ),
            ),
            quantity_t=order.quantity_t,
        )
        for order in baseline.orders
    )
    end_bucket = min(12, incident.start_bucket + max(1, incident.duration_hours // 6))
    return SolverProblem(
        incident_id=incident.incident_id,
        nodes=nodes,
        skus=skus,
        edges=edges,
        initial_inventory=inventory,
        demands=demands,
        disruptions=(
            DisruptionWindow(
                disruption_id=f"DISR-{incident.incident_id}",
                start_bucket=incident.start_bucket,
                end_bucket=end_bucket,
                capacity_loss_pct=incident.capacity_loss_pct,
                disrupted_node_ids=incident.disrupted_node_ids,
                disrupted_edge_ids=incident.disrupted_edge_ids,
                disrupted_modes=incident.disrupted_modes,
            ),
        ),
        operator_constraints=tuple(
            OperatorConstraint(
                constraint_id=constraint.constraint_id,
                kind=constraint.kind,
                target_id=constraint.target_id,
                nl_text=constraint.nl_text,
            )
            for constraint in incident.operator_constraints
        ),
        max_solve_time_ms=1500,
    )


def _erp_context_from_dataset(dataset: SyntheticDataset) -> dict[str, Any]:
    """Build the explicit ERP snapshot consumed by Contracts RAG heading."""
    baseline = dataset.erp_baseline
    return {
        "customers": [row.model_dump(mode="json") for row in baseline.customers],
        "orders": [row.model_dump(mode="json") for row in baseline.orders],
        "shipments": [row.model_dump(mode="json") for row in baseline.shipments],
        "force_majeure_acknowledged": False,
    }


def _scenario_ch01(ctx: _ChaosContext) -> _ScenarioOutcome:
    """Inject HTTP 500/timeout on all 5 feeds and verify snapshot fallback."""
    transport = _FaultTransport()
    sleep_delays: list[float] = []
    collection = collect_external_feed_rows(
        mode="live",
        snapshot_dir=ctx.snapshot_dir,
        transport=transport,
        max_attempts=3,
        backoff_base_seconds=0.25,
        sleep=sleep_delays.append,
    )

    manifest = load_manifest(ctx.snapshot_dir)
    expected_hashes = {
        entry.feed: entry.sha256 for entry in manifest.snapshots.values()
    }
    _raw_xml, dgt_manifest = load_raw_snapshot(ctx.snapshot_dir)
    expected_hashes[dgt_manifest.feed] = dgt_manifest.sha256
    _require(len(expected_hashes) == 5, "Expected 5 committed feed snapshots")

    statuses = {status.feed: status for status in collection.statuses}
    _require(
        set(statuses) == set(expected_hashes),
        f"Expected all 5 feeds, got {sorted(statuses)}",
    )
    feed_hosts: dict[str, tuple[str, ...]] = {
        "miteco_fuel_prices": (
            "sedeaplicaciones.minetur.gob.es",
            "energia.serviciosmin.gob.es",
        ),
        "open_meteo_weather": ("api.open-meteo.com", "marine-api.open-meteo.com"),
        "osrm_routes": ("router.project-osrm.org",),
        "ree_redata_grid": ("apidatos.ree.es",),
        "dgt_datex2": ("nap.dgt.es",),
    }
    feed_evidence: dict[str, Any] = {}
    degraded_feeds: list[str] = []
    for feed, status in sorted(statuses.items()):
        hosts = feed_hosts[feed]
        feed_attempts = sum(
            1
            for request_url in transport.requests
            if any(host in request_url for host in hosts)
        )
        _require(status.requested_mode == "live", f"{feed}: live mode not requested")
        _require(status.mode == "snapshot", f"{feed}: did not fall back to snapshot")
        _require(status.degraded is True, f"{feed}: degraded flag missing")
        _require(status.error is not None, f"{feed}: fallback error not recorded")
        _require(feed_attempts >= 3, f"{feed}: only {feed_attempts} HTTP attempts")
        _require(status.row_count > 0, f"{feed}: fallback produced zero rows")
        _require(
            status.snapshot_sha256 == expected_hashes[feed],
            f"{feed}: snapshot SHA-256 mismatch",
        )
        degraded_feeds.append(feed)
        feed_evidence[feed] = {
            "attempts": feed_attempts,
            "mode": status.mode,
            "degraded": status.degraded,
            "row_count": status.row_count,
            "snapshot_sha256": status.snapshot_sha256,
            "error": status.error,
        }

    _require(
        collection.dgt_snapshot_sha256 == expected_hashes["dgt_datex2"],
        "DGT collection SHA-256 does not match snapshot manifest",
    )
    _require(len(sleep_delays) >= 10, "Expected exponential backoff sleeps")
    _require(
        {round(delay, 6) for delay in sleep_delays} == {0.25, 0.5},
        f"Unexpected backoff schedule: {sorted(set(sleep_delays))}",
    )
    _require(
        len(transport.requests) >= 15,
        f"Expected >= 15 injected HTTP requests, got {len(transport.requests)}",
    )

    mlflow_tags = {
        f"chaos.CH-01.{feed}.degradation": "snapshot_fallback_sha256_verified"
        for feed in sorted(degraded_feeds)
    }
    mlflow_result = _publish_mlflow_tags(mlflow_tags)
    return _ScenarioOutcome(
        summary=(
            "5/5 external feeds retried with exponential backoff and fell back "
            "to SHA-256 verified snapshots"
        ),
        evidence={
            "feeds": feed_evidence,
            "requests_injected": len(transport.requests),
            "backoff_delays_seconds": sorted(
                {round(delay, 6) for delay in sleep_delays}
            ),
            "backoff_sleep_count": len(sleep_delays),
            "degradation_tags": mlflow_tags,
            "mlflow_tags": mlflow_result,
            "collection_rows": {
                table: len(rows) for table, rows in sorted(collection.rows.items())
            },
        },
    )


def _scenario_ch02(ctx: _ChaosContext) -> _ScenarioOutcome:
    """Detect the S1 Addendum CRITICAL contradiction and block auto-commit."""
    corpus_dir = ctx.corpus_dir
    if corpus_dir is None or "corpus" in ctx.setup_errors:
        raise AssertionError(f"Corpus setup failed: {ctx.setup_errors.get('corpus')}")
    incident = _incident_by_scenario(ctx.dataset, "S1")
    result = run_contracts_rag(
        incident,
        chunks=ctx.corpus_chunks,
        pdf_dir=ctx.corpus_dir,
        erp_context=_erp_context_from_dataset(ctx.dataset),
    )
    matches = [
        item
        for item in result.contradictions
        if item.contradiction_class == "stale_erp_vs_addendum_cliff"
        and item.entity_id == "CUST-IBERPLAST"
        and item.clause_id == "7.2"
    ]
    _require(
        len(matches) == 1,
        f"Expected exactly one Addendum 7.2 contradiction, got {len(matches)}",
    )
    contradiction: ContractContradiction = matches[0]
    verify_contract_citation(contradiction.citation, corpus_dir)
    _require(
        "85,000 EUR" in contradiction.verbatim_quote
        and "3,400 EUR/h" in contradiction.verbatim_quote,
        "Addendum verbatim quote does not contain the cliff/penalty values",
    )
    _require(
        contradiction.severity == "CRITICAL"
        and contradiction.requires_escalation is True,
        "Addendum contradiction was not flagged CRITICAL with escalation",
    )
    _require(
        contradiction.pdf_id == "CTR-IBERPLAST-2026-ADD"
        and contradiction.page_number == 4,
        "Unexpected Addendum PDF/page citation",
    )
    bbox = tuple(float(value) for value in contradiction.bbox_json)
    _require(
        len(bbox) == 4
        and all(0.0 <= value <= 1.0 for value in bbox)
        and bbox[0] < bbox[2]
        and bbox[1] < bbox[3],
        f"Invalid normalized bbox: {bbox}",
    )
    contract_rate = _number(contradiction.contract_facts["sla_penalty_eur_per_hour"])
    erp_rate = _number(contradiction.erp_facts["sla_penalty_eur_per_hour"])
    sla_increase_pct = round((contract_rate - erp_rate) / erp_rate * 100.0, 1)
    _require(
        abs(sla_increase_pct - 183.3) < 0.1,
        f"Expected +183.3% SLA increase, got {sla_increase_pct}",
    )
    _require(
        _number(contradiction.contract_facts["stoppage_cliff_eur"]) == 85_000.0
        and int(_number(contradiction.contract_facts["stoppage_threshold_hours"]))
        == 36,
        "Unexpected Addendum cliff/threshold facts",
    )

    problem = _problem_from_scenario(ctx.dataset, "S1")
    frontier = solve_pareto_frontier(problem)
    _require(bool(frontier.plans), "S1 solver produced no feasible plans")
    guardrail = run_verifier_guardrail(
        problem=problem,
        frontier=frontier,
        contradictions=result.contradictions,
        incident_id=incident.incident_id,
        branch_id="v1",
        engine=DeterministicDecisionEngine(),
    )
    _require(
        guardrail.escalation_tier == "CRITICAL_BLOCK",
        f"Expected CRITICAL_BLOCK, got {guardrail.escalation_tier}",
    )
    _require(
        guardrail.auto_commit_allowed is False,
        "Auto-commit must be blocked on a CRITICAL contradiction",
    )
    return _ScenarioOutcome(
        summary=(
            "Addendum Clause 7.2 flagged CRITICAL with verified PyMuPDF bbox and "
            "guardrail blocked auto-commit"
        ),
        evidence={
            "contradiction_id": contradiction.contradiction_id,
            "pdf_id": contradiction.pdf_id,
            "page_number": contradiction.page_number,
            "clause_id": contradiction.clause_id,
            "bbox_json": list(bbox),
            "verbatim_quote": contradiction.verbatim_quote,
            "erp_facts": dict(contradiction.erp_facts),
            "contract_facts": dict(contradiction.contract_facts),
            "sla_increase_pct": sla_increase_pct,
            "severity": contradiction.severity,
            "requires_escalation": contradiction.requires_escalation,
            "bbox_verified": True,
            "all_contradiction_classes": list(result.contradiction_classes),
            "total_contradictions": len(result.contradictions),
            "guardrail": {
                "escalation_tier": guardrail.escalation_tier,
                "auto_commit_allowed": guardrail.auto_commit_allowed,
                "requires_escalation": guardrail.requires_escalation,
                "deterministic_valid": guardrail.deterministic_valid,
                "override_reasons": list(guardrail.override_reasons),
            },
        },
    )


def _quarantine_queries(warehouse_path: Path) -> dict[str, Any]:
    """Read Silver counts and quarantine rows from the isolated DuckDB warehouse."""
    with duckdb.connect(str(warehouse_path), read_only=True) as con:
        counts: dict[str, int] = {}
        count_queries = {
            "orders": "SELECT count(*) FROM silver.orders",
            "inventory": "SELECT count(*) FROM silver.inventory",
            "shipments": "SELECT count(*) FROM silver.shipments",
            "telemetry_events": "SELECT count(*) FROM silver.telemetry_events",
            "quarantine_records": "SELECT count(*) FROM silver.quarantine_records",
        }
        for table, query in count_queries.items():
            row = con.execute(query).fetchone()
            counts[table] = int(row[0]) if row is not None else 0
        promoted_row = con.execute(
            "SELECT count(*) FROM silver.telemetry_events "
            "WHERE eta_slip_minutes IS NOT NULL"
        ).fetchone()
        promoted_telemetry = int(promoted_row[0]) if promoted_row is not None else 0
        quarantine_rows = con.execute(
            "SELECT source_table, record_pk, rejection_rule, raw_payload_json "
            "FROM silver.quarantine_records"
        ).fetchall()
    negative_stock_values: list[float] = []
    for _source_table, _record_pk, rule, raw_payload in quarantine_rows:
        if str(rule) != "negative_stock":
            continue
        try:
            payload = json.loads(str(raw_payload))
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict) and isinstance(
            payload.get("quantity_t"), int | float
        ):
            negative_stock_values.append(float(payload["quantity_t"]))
    return {
        "counts": counts,
        "promoted_telemetry": promoted_telemetry,
        "quarantine_triples": sorted(
            (str(row[0]), str(row[1]), str(row[2])) for row in quarantine_rows
        ),
        "negative_stock_values": negative_stock_values,
    }


def _scenario_ch03(ctx: _ChaosContext) -> _ScenarioOutcome:
    """Verify schema drift promotion, -450 t quarantine and counterfactual impact."""
    report = ctx.pipeline_report
    warehouse_path = ctx.warehouse_path
    if report is None or warehouse_path is None or "pipeline" in ctx.setup_errors:
        raise AssertionError(
            f"Pipeline setup failed: {ctx.setup_errors.get('pipeline')}"
        )
    health = report.health
    quarantine: QuarantineImpactReport = health.quarantine
    faults = canonical_schema_faults(ctx.dataset)
    impact = faults.counterfactual_impact

    _require(report.healthy is True, "Chaos pipeline report is not healthy")
    _require(report.dbt_status == "passed", "dbt build/tests did not pass")
    _require(health.delta.healthy is True, "Delta v0..v2 health check failed")
    _require(health.delta.latest_version == 2, "Expected Delta latest version v2")
    transition = next(
        (
            item
            for item in health.delta.transitions
            if item.from_version == 1 and item.to_version == 2
        ),
        None,
    )
    if transition is None:
        raise AssertionError("Missing Delta v1 -> v2 transition")
    diffs_by_table = {item.table_name: item for item in transition.tables}
    telemetry_diff = diffs_by_table.get("telemetry_events_raw")
    if telemetry_diff is None:
        raise AssertionError("Missing telemetry_events_raw v1->v2 diff")
    _require(
        len(telemetry_diff.changed_keys) == faults.schema_drift_valid_promoted_count,
        "Schema-drift promoted telemetry count mismatch",
    )
    _require(
        faults.schema_drift_from == "delay_mins"
        and faults.schema_drift_to == "eta_slip_minutes"
        and faults.schema_drift_valid_promoted_count == 12,
        "Unexpected schema-drift ground truth",
    )

    _require(
        quarantine.available and quarantine.healthy,
        "Quarantine counterfactual report is not healthy",
    )
    _require(
        quarantine.injected_expected_records == 8
        and quarantine.injected_quarantined_records == 8,
        "Not all 8 injected corrupt/malformed records were quarantined",
    )
    _require(
        quarantine.injected_missing_records == (),
        f"Missing quarantine records: {quarantine.injected_missing_records}",
    )
    _require(quarantine.coverage_pct == 100.0, "Quarantine coverage is not 100%")
    _require(
        quarantine.phantom_shortfall_tonnes == impact.phantom_shortfall_tonnes == 450.0,
        "Phantom shortfall is not exactly 450 t",
    )
    _require(
        quarantine.corrupt_negative_stock_value_t == -450.0,
        "Corrupt negative stock is not -450 t",
    )
    _require(
        quarantine.would_trigger_phantom_infeasible is True,
        "Counterfactual phantom INFEASIBLE flag is false",
    )
    _require(
        quarantine.prevented_misallocation_eur
        == impact.prevented_misallocation_eur
        == 184_200.0,
        "Counterfactual prevented misallocation mismatch",
    )

    silver = _quarantine_queries(warehouse_path)
    expected_triples: set[tuple[str, str, str]] = set()
    for corrupt_spec in faults.corrupt_records:
        expected_triples.add(
            (
                corrupt_spec.source_table,
                corrupt_spec.record_pk,
                corrupt_spec.rejection_rule,
            )
        )
    for xml_spec in faults.malformed_dgt_xml_records:
        expected_triples.add(
            (xml_spec.source_table, xml_spec.record_pk, xml_spec.rejection_rule)
        )
    found_triples = set(silver["quarantine_triples"])
    missing_triples = sorted(expected_triples - found_triples)
    _require(
        not missing_triples,
        f"Silver quarantine missing expected records: {missing_triples}",
    )
    _require(
        -450.0 in silver["negative_stock_values"],
        "Silver quarantine lacks the -450 t negative_stock payload",
    )
    counts = silver["counts"]
    _require(
        counts["orders"] == 432,
        f"Expected 432 promoted Silver orders, got {counts['orders']}",
    )
    _require(
        counts["inventory"] == 29,
        f"Expected 29 promoted Silver inventory rows, got {counts['inventory']}",
    )
    _require(
        counts["shipments"] == 864,
        f"Expected 864 promoted Silver shipments, got {counts['shipments']}",
    )
    _require(
        silver["promoted_telemetry"] == counts["telemetry_events"]
        and silver["promoted_telemetry"] >= faults.schema_drift_valid_promoted_count,
        "Silver telemetry events were not fully promoted with eta_slip_minutes",
    )
    return _ScenarioOutcome(
        summary=(
            "Schema drift promoted, 8/8 corrupt XML/ERP rows quarantined with "
            "-450 t counterfactual proof and green dbt pipeline"
        ),
        evidence={
            "pipeline_healthy": report.healthy,
            "dbt_status": report.dbt_status,
            "delta_latest_version": health.delta.latest_version,
            "schema_drift_from": faults.schema_drift_from,
            "schema_drift_to": faults.schema_drift_to,
            "schema_drift_promoted": len(telemetry_diff.changed_keys),
            "silver_counts": counts,
            "promoted_telemetry_events": silver["promoted_telemetry"],
            "quarantine_coverage_pct": quarantine.coverage_pct,
            "quarantined_records": quarantine.injected_quarantined_records,
            "expected_quarantined_records": quarantine.injected_expected_records,
            "negative_stock_t": quarantine.corrupt_negative_stock_value_t,
            "phantom_shortfall_tonnes": quarantine.phantom_shortfall_tonnes,
            "would_trigger_phantom_infeasible": (
                quarantine.would_trigger_phantom_infeasible
            ),
            "prevented_misallocation_eur": quarantine.prevented_misallocation_eur,
            "quarantine_rules_found": sorted({triple[2] for triple in found_triples}),
        },
    )


def _scenario_ch04(ctx: _ChaosContext) -> _ScenarioOutcome:
    """Inject bad column + malformed SQL and verify bounded repair and AST block."""
    warehouse_path = ctx.warehouse_path
    if warehouse_path is None or "pipeline" in ctx.setup_errors:
        raise AssertionError(
            f"Pipeline setup failed: {ctx.setup_errors.get('pipeline')}"
        )
    incident = _incident_by_scenario(ctx.dataset, "S1")
    baseline = run_impact_sql(
        incident,
        warehouse_path=warehouse_path,
        proposer=deterministic_sql_proposer,
    )
    bad_column_sql = (
        "SELECT e.order_id, e.column_that_does_not_exist FROM gold.order_exposure AS e"
    )
    malformed_sql = "SELECT * FORM gold.order_exposure"
    proposer = _ScriptedProposer((bad_column_sql, malformed_sql, CANONICAL_GOLD_SQL))
    recovered = run_impact_sql(
        incident,
        warehouse_path=warehouse_path,
        proposer=proposer,
    )
    _require(recovered.attempts == 3, f"Expected 3 attempts, got {recovered.attempts}")
    _require(len(proposer.requests) == 3, "Proposer did not receive 3 attempts")
    _require(
        [item.stage for item in recovered.error_history] == ["execution", "syntax"],
        "Unexpected retry error stages",
    )
    _require(
        len(recovered.retry_errors) == 2
        and "column_that_does_not_exist" in recovered.retry_errors[0],
        "DuckDB nonexistent-column error was not fed back to the proposer",
    )
    _require(
        proposer.requests[1].previous_error is not None
        and "column_that_does_not_exist" in proposer.requests[1].previous_error,
        "Second SQL attempt lacks previous_error feedback",
    )
    _require(
        proposer.requests[2].previous_error is not None
        and proposer.requests[2].attempt == 3,
        "Third SQL attempt lacks error history feedback",
    )
    _require(
        recovered.affected_order_ids == baseline.affected_order_ids
        and recovered.affected_vip_ids == baseline.affected_vip_ids
        and recovered.first_cliff_bucket == baseline.first_cliff_bucket
        and recovered.rows_returned == baseline.rows_returned,
        "Recovered SQL output diverged from deterministic ground truth",
    )
    _require(
        abs(recovered.total_exposure_eur - baseline.total_exposure_eur) < 0.01
        and abs(recovered.total_uncovered_demand_t - baseline.total_uncovered_demand_t)
        < 1e-6,
        "Recovered exposure metrics diverged from ground truth",
    )

    guard_proposer = _ScriptedProposer(("DROP TABLE gold.order_exposure",))
    policy_error: str | None = None
    try:
        run_impact_sql(
            incident,
            warehouse_path=warehouse_path,
            proposer=guard_proposer,
        )
    except SqlPolicyViolationError as exc:
        policy_error = str(exc)
    _require(policy_error is not None, "Non-SELECT SQL was not blocked")
    _require(
        len(guard_proposer.requests) == 1,
        "Non-SELECT SQL should abort before any retry",
    )
    return _ScenarioOutcome(
        summary=(
            "SQL retry recovered from nonexistent column + syntax error in 3 "
            "attempts, matched ground truth and blocked DDL"
        ),
        evidence={
            "attempts": recovered.attempts,
            "max_attempts": 3,
            "error_stages": [item.stage for item in recovered.error_history],
            "retry_errors": list(recovered.retry_errors),
            "affected_order_count": len(recovered.affected_order_ids),
            "affected_vip_ids": list(recovered.affected_vip_ids),
            "first_cliff_bucket": recovered.first_cliff_bucket,
            "total_exposure_eur": recovered.total_exposure_eur,
            "matched_ground_truth": True,
            "non_select_blocked": True,
            "policy_error": policy_error,
        },
    )


def _cleanup_ch05_rows(database_url: str) -> None:
    """Remove the dedicated CH-05 ERP rows and ledger receipt."""
    with connect(database_url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "DELETE FROM erp.execution_ledger WHERE incident_id = %s",
                (CHAOS_CH05_INCIDENT_ID,),
            )
            cur.execute(
                "DELETE FROM erp.allocations WHERE allocation_id = %s",
                (CHAOS_CH05_ALLOCATION_ID,),
            )
            cur.execute(
                "DELETE FROM erp.shipments WHERE shipment_id = %s",
                (CHAOS_CH05_SHIPMENT_ID,),
            )
            cur.execute(
                "DELETE FROM erp.orders WHERE order_id = %s",
                (CHAOS_CH05_ORDER_ID,),
            )
            cur.execute(
                "DELETE FROM erp.customers WHERE customer_id = %s",
                (CHAOS_CH05_CUSTOMER_ID,),
            )
        conn.commit()


def _seed_ch05_rows(database_url: str) -> None:
    """Insert isolated CH-05 customer/order/shipment rows for the duplicate write."""
    with connect(database_url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO erp.customers (
                    customer_id, name, tier, city, latitude, longitude,
                    sla_penalty_eur_per_hour, stoppage_cliff_eur,
                    stoppage_threshold_hours
                ) VALUES (%s, %s, 'VIP', 'Madrid', 40.423, -3.561, 3400, 85000, 24)
                """,
                (CHAOS_CH05_CUSTOMER_ID, "Chaos Idempotency Customer"),
            )
            cur.execute(
                """
                INSERT INTO erp.orders (
                    order_id, customer_id, sku_id, quantity_t, due_at, status
                ) VALUES (%s, %s, 'PP-HOMO-25', 25.0, %s, 'OPEN')
                """,
                (
                    CHAOS_CH05_ORDER_ID,
                    CHAOS_CH05_CUSTOMER_ID,
                    _EFFECTIVE_AT + timedelta(hours=36),
                ),
            )
            cur.execute(
                """
                INSERT INTO erp.shipments (
                    shipment_id, order_id, origin_node_id, destination_node_id,
                    mode, sku_id, quantity_t, depart_at, eta_at, status
                ) VALUES (%s, %s, 'TERM-CAR', 'HUB-VAL', 'TRUCK', 'PP-HOMO-25',
                          25.0, %s, %s, 'PLANNED')
                """,
                (
                    CHAOS_CH05_SHIPMENT_ID,
                    CHAOS_CH05_ORDER_ID,
                    _EFFECTIVE_AT,
                    _EFFECTIVE_AT + timedelta(hours=12),
                ),
            )
        conn.commit()


def _scenario_ch05(ctx: _ChaosContext) -> _ScenarioOutcome:
    """Execute the same approved ERP plan twice and prove one mutation only."""
    _require(
        "database" not in ctx.setup_errors,
        f"Database setup failed: {ctx.setup_errors.get('database')}",
    )
    corpus_dir = ctx.corpus_dir
    if corpus_dir is None or "corpus" in ctx.setup_errors:
        raise AssertionError(f"Corpus setup failed: {ctx.setup_errors.get('corpus')}")
    waiver_chunks = [
        chunk
        for chunk in ctx.corpus_chunks
        if chunk.pdf_id == "CTR-TRANSIBERIA" and chunk.clause_id == "4.1"
    ]
    _require(len(waiver_chunks) == 1, "Missing Clause 4.1 waiver chunk for notice")
    waiver_chunk = waiver_chunks[0]
    url = ctx.database_url
    _cleanup_ch05_rows(url)
    try:
        _seed_ch05_rows(url)
        citation = LegalCitation(
            pdf_id=waiver_chunk.pdf_id,
            doc_type=waiver_chunk.doc_type,
            entity_id=waiver_chunk.entity_id,
            clause_id=waiver_chunk.clause_id,
            page_number=waiver_chunk.page_number,
            bbox_json=waiver_chunk.bbox_json,
            verbatim_quote=waiver_chunk.content,
        )
        dry_run_request = DryRunRequest(
            incident_id=CHAOS_CH05_INCIDENT_ID,
            thread_id=CHAOS_CH05_THREAD_ID,
            branch_id="fork-1",
            plan_id=CHAOS_CH05_PLAN_ID,
            selected_plan=CHAOS_CH05_PLAN_ID,
            effective_at=_EFFECTIVE_AT,
            mutations=(
                ErpMutation(
                    table="erp.shipments",
                    operation="UPDATE",
                    key={"shipment_id": CHAOS_CH05_SHIPMENT_ID},
                    values={"status": "REROUTED"},
                ),
                ErpMutation(
                    table="erp.allocations",
                    operation="INSERT",
                    key={"allocation_id": CHAOS_CH05_ALLOCATION_ID},
                    values={
                        "order_id": CHAOS_CH05_ORDER_ID,
                        "shipment_id": CHAOS_CH05_SHIPMENT_ID,
                        "node_id": "HUB-VAL",
                        "sku_id": "PP-HOMO-25",
                        "quantity_t": 25.0,
                        "status": "RESERVED",
                    },
                ),
            ),
            legal_notice=LegalNoticeRequest(
                notice_type="APPLY_WAIVER",
                entity_id="CARRIER-TRANSIBERIA",
                counterparty="TransIberia Logistics S.L.",
                subject="CH-05 duplicate commit idempotency proof",
                citations=(citation,),
                unlock_id="UNLOCK-CHAOS-CH05-RAIL-WAIVER",
                fee_eur=4200.0,
                gross_savings_eur=118_400.0,
                net_roi_eur=114_200.0,
            ),
        )
        dry_run = run_dry_run_diff(
            dry_run_request,
            database_url=url,
            snapshot_dir=ctx.snapshot_dir,
        )
        execution_request = ErpExecutionRequest(
            incident_id=CHAOS_CH05_INCIDENT_ID,
            thread_id=CHAOS_CH05_THREAD_ID,
            branch_id="fork-1",
            plan_id=CHAOS_CH05_PLAN_ID,
            selected_plan=CHAOS_CH05_PLAN_ID,
            idempotency_key=dry_run.idempotency_key,
            diff_sha256=dry_run.diff_sha256,
            legal_notice_sha256=dry_run.legal_notice_sha256,
            executed_by="chaos-harness",
            effective_at=_EFFECTIVE_AT,
            mutations=dry_run_request.mutations,
        )
        first = execute_erp_plan(execution_request, database_url=url)
        second = execute_erp_plan(execution_request, database_url=url)

        _require(
            first.applied is True and first.already_executed is False,
            "First ERP execution was not applied",
        )
        _require(
            second.applied is False and second.already_executed is True,
            "Duplicate ERP execution was not an idempotent no-op",
        )
        _require(first.rows_affected == second.rows_affected == 2, "Row count mismatch")
        _require(
            first.idempotency_key == second.idempotency_key == dry_run.idempotency_key,
            "Idempotency key mismatch",
        )
        _require(
            second.diff_sha256 == first.diff_sha256 == dry_run.diff_sha256
            and second.legal_notice_sha256
            == first.legal_notice_sha256
            == dry_run.legal_notice_sha256,
            "Digest mismatch between executions",
        )
        with connect(url) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT status FROM erp.shipments WHERE shipment_id = %s",
                (CHAOS_CH05_SHIPMENT_ID,),
            )
            shipment_row = cur.fetchone()
            cur.execute(
                "SELECT count(*) FROM erp.allocations WHERE allocation_id = %s",
                (CHAOS_CH05_ALLOCATION_ID,),
            )
            allocation_row = cur.fetchone()
            cur.execute(
                "SELECT idempotency_key, diff_sha256, legal_notice_sha256, "
                "rows_affected FROM erp.execution_ledger "
                "WHERE idempotency_key = %s",
                (dry_run.idempotency_key,),
            )
            ledger_rows = cur.fetchall()
        _require(
            shipment_row is not None and shipment_row[0] == "REROUTED",
            "Shipment status was not updated",
        )
        _require(
            allocation_row is not None and int(allocation_row[0]) == 1,
            "Allocation row was not created exactly once",
        )
        _require(
            len(ledger_rows) == 1, f"Expected 1 ledger row, got {len(ledger_rows)}"
        )
        ledger = ledger_rows[0]
        _require(
            str(ledger[0]) == dry_run.idempotency_key
            and str(ledger[1]) == dry_run.diff_sha256
            and str(ledger[2]) == dry_run.legal_notice_sha256
            and int(ledger[3]) == 2,
            "Ledger receipt digests/row count do not match dry-run",
        )
        return _ScenarioOutcome(
            summary=(
                "Duplicate ERP execution applied exactly once and replayed the "
                "ledger receipt with identical SHA-256 digests"
            ),
            evidence={
                "idempotency_key": dry_run.idempotency_key,
                "first_applied": first.applied,
                "second_already_executed": second.already_executed,
                "rows_affected": first.rows_affected,
                "diff_sha256": dry_run.diff_sha256,
                "legal_notice_sha256": dry_run.legal_notice_sha256,
                "ledger_rows": len(ledger_rows),
                "allocation_rows": int(allocation_row[0]) if allocation_row else 0,
                "shipment_status": str(shipment_row[0]) if shipment_row else None,
                "mutation_count": len(dry_run_request.mutations),
            },
        )
    finally:
        _cleanup_ch05_rows(url)


def _scenario_ch06(ctx: _ChaosContext) -> _ScenarioOutcome:
    """Verify INFEASIBLE IIS, blocked hallucinated plan and spot-charter rescue."""
    if "database" in ctx.setup_errors:
        raise AssertionError(
            f"Database setup failed: {ctx.setup_errors.get('database')}"
        )
    corpus_dir = ctx.corpus_dir
    if corpus_dir is None or "corpus" in ctx.setup_errors or not ctx.corpus_chunks:
        raise AssertionError(f"Corpus setup failed: {ctx.setup_errors.get('corpus')}")
    incident = _incident_by_scenario(ctx.dataset, "S4")
    problem = _problem_from_scenario(ctx.dataset, "S4")
    _require(
        solve_single(problem, anchor="MIN_COST") is None,
        "S4 constrained problem must be INFEASIBLE",
    )
    frontier = solve_pareto_frontier(problem)
    _require(frontier.status == "INFEASIBLE", "Pareto frontier is not INFEASIBLE")
    sensitivity = analyze_sensitivity(problem, None)
    _require(
        sensitivity.status == "INFEASIBLE", "Sensitivity did not report INFEASIBLE"
    )
    iis = sensitivity.iis
    if iis is None:
        raise AssertionError("INFEASIBLE sensitivity lacks an IIS conflict")
    expected_iis = {f"DISR-{incident.incident_id}", "OP-BAN-NODE-TERM-PUE"}
    _require(
        set(iis.constraint_ids) == expected_iis,
        f"Unexpected IIS constraints: {iis.constraint_ids}",
    )
    _require(
        iis.constraint_kinds.get("OP-BAN-NODE-TERM-PUE") == "ban_node"
        and iis.constraint_kinds.get(f"DISR-{incident.incident_id}") == "disruption",
        "IIS constraint kinds do not match the expected conflict",
    )
    shortfall_from_entries = round(
        sum(entry.deficit_tonnes for entry in iis.shortfall_entries), 3
    )
    _require(
        abs(shortfall_from_entries - iis.total_shortfall_tonnes) < 0.01
        and iis.total_shortfall_tonnes > 0.0
        and bool(iis.shortfall_by_sku_t),
        "IIS shortfall totals are inconsistent or empty",
    )
    removal_ban = problem.model_copy(
        update={
            "operator_constraints": tuple(
                constraint
                for constraint in problem.operator_constraints
                if constraint.constraint_id != "OP-BAN-NODE-TERM-PUE"
            )
        }
    )
    _require(
        solve_single(removal_ban, anchor="MIN_COST") is not None,
        "Removing the Puertollano ban did not restore feasibility",
    )

    relaxed_problem = problem.model_copy(update={"operator_constraints": ()})
    hallucinated_plan = solve_single(relaxed_problem, anchor="MIN_COST")
    if hallucinated_plan is None:
        raise AssertionError("Relaxed S4 problem should be feasible")
    plan_check = verify_plan(problem, hallucinated_plan)
    _require(not plan_check.valid, "Verifier accepted a hallucinated relaxed plan")
    hallucination_codes = sorted({issue.code for issue in plan_check.issues})
    _require(
        "banned_mode_used" in hallucination_codes
        and "banned_node_used" in hallucination_codes,
        f"Expected banned-mode/node violations, got {hallucination_codes}",
    )
    guardrail = run_verifier_guardrail(
        problem=problem,
        plan=hallucinated_plan,
        contradictions=(),
        incident_id=incident.incident_id,
        branch_id="fork-1",
        engine=DeterministicDecisionEngine(),
    )
    _require(
        guardrail.deterministic_valid is False
        and guardrail.auto_commit_allowed is False
        and guardrail.escalation_tier == "CRITICAL_BLOCK",
        "Guardrail did not fail closed on the hallucinated plan",
    )

    with connect(ctx.database_url) as conn:
        apply_migrations(conn)
        try:
            ingest_directory(corpus_dir, conn=conn)
            arbitrage = run_waiver_arbitrage(
                problem=problem,
                baseline_plan=None,
                sensitivity=sensitivity,
                conn=conn,
                pdf_dir=corpus_dir,
            )
        finally:
            # CH-06 only needs the temporary corpus rows inside this transaction.
            conn.rollback()
    _require(
        arbitrage.baseline_status == "INFEASIBLE",
        "Waiver arbitrage baseline status is not INFEASIBLE",
    )
    rescue_moves = [
        move for move in arbitrage.unlock_moves if move.move_type == "SPOT_CHARTER"
    ]
    _require(
        len(rescue_moves) >= 1,
        "waiver_arbitrage did not surface a spot-charter rescue move",
    )
    rescue = rescue_moves[0]
    _require(
        rescue.pdf_id == "CTR-TRANSIBERIA-SPOT"
        and rescue.clause_id == "9.2"
        and rescue.fee_eur == 6800.0,
        "Spot charter rescue citation/fee mismatch",
    )
    _require(
        rescue.rescues_infeasible is True
        and rescue.verified is True
        and rescue.citation_verified_independently is True
        and rescue.counterfactual_status == "OPTIMAL",
        "Spot charter rescue failed solver/citation verification",
    )
    return _ScenarioOutcome(
        summary=(
            "S4 reported INFEASIBLE with minimal IIS + shortfall, verifier "
            "blocked relaxed hallucination and Clause 9.2 spot charter rescued"
        ),
        evidence={
            "incident_id": incident.incident_id,
            "frontier_status": frontier.status,
            "operator_constraints": [
                constraint.constraint_id for constraint in problem.operator_constraints
            ],
            "iis_constraint_ids": list(iis.constraint_ids),
            "iis_constraint_kinds": dict(iis.constraint_kinds),
            "shortfall_total_tonnes": iis.total_shortfall_tonnes,
            "shortfall_by_sku_t": dict(iis.shortfall_by_sku_t),
            "iis_explanation": iis.explanation,
            "hallucination_blocked": True,
            "hallucination_issue_codes": hallucination_codes,
            "guardrail_escalation_tier": guardrail.escalation_tier,
            "guardrail_auto_commit_allowed": guardrail.auto_commit_allowed,
            "rescue": {
                "unlock_id": rescue.unlock_id,
                "move_type": rescue.move_type,
                "pdf_id": rescue.pdf_id,
                "clause_id": rescue.clause_id,
                "page_number": rescue.page_number,
                "fee_eur": rescue.fee_eur,
                "net_roi_eur": rescue.net_roi_eur,
                "exposure_basis": rescue.exposure_basis,
                "rescues_infeasible": rescue.rescues_infeasible,
                "counterfactual_status": rescue.counterfactual_status,
                "citation_verified_independently": (
                    rescue.citation_verified_independently
                ),
            },
        },
    )


_SCENARIOS: tuple[_ScenarioSpec, ...] = (
    _ScenarioSpec(
        scenario_id="CH-01",
        title="External feed HTTP 500 / timeout fallback",
        fault_injected=(
            "All 5 real Iberian feed clients return HTTP 500 or timeout failures"
        ),
        acceptance=(
            "Exponential backoff (3 attempts) + SHA-256 snapshot fallback + "
            "degradation tag"
        ),
        runner=_scenario_ch01,
    ),
    _ScenarioSpec(
        scenario_id="CH-02",
        title="Critical Addendum stoppage-cliff contradiction",
        fault_injected=(
            "Signed Addendum Clause 7.2 (+183% SLA, 85,000 EUR cliff) contradicts "
            "stale ERP"
        ),
        acceptance=(
            "CRITICAL with valid PyMuPDF bbox, requires_escalation=true and "
            "auto-commit blocked"
        ),
        runner=_scenario_ch02,
    ),
    _ScenarioSpec(
        scenario_id="CH-03",
        title="Schema drift + -450 t stock + malformed DGT XML quarantine",
        fault_injected=(
            "delay_mins->eta_slip_minutes drift, negative stock and malformed "
            "DATEX II XML in Bronze v2"
        ),
        acceptance=(
            "Valid rows promoted to Silver, corrupt rows quarantined with "
            "counterfactual impact and green pipeline"
        ),
        runner=_scenario_ch03,
    ),
    _ScenarioSpec(
        scenario_id="CH-04",
        title="SQL retry loop and non-SELECT AST guard",
        fault_injected="Nonexistent column + malformed SQL on attempt 1/2",
        acceptance=(
            "DuckDB error feedback repairs SQL within <=3 tries, matches GT and "
            "blocks DDL"
        ),
        runner=_scenario_ch04,
    ),
    _ScenarioSpec(
        scenario_id="CH-05",
        title="Duplicate ERP commit idempotency",
        fault_injected="Duplicate invocation of erp_executor for same incident/branch",
        acceptance=(
            "execution_ledger idempotency_key guarantees exactly 1 mutation and "
            "records diff/legal SHA-256"
        ),
        runner=_scenario_ch05,
    ),
    _ScenarioSpec(
        scenario_id="CH-06",
        title="INFEASIBLE IIS escalation + spot-charter waiver rescue",
        fault_injected=(
            "Huelva outage with Puertollano node + Rail mode bans (Time-Travel)"
        ),
        acceptance=(
            "Honest INFEASIBLE + IIS shortfall, hallucinated plan blocked and "
            "lawful spot-charter rescue surfaced"
        ),
        runner=_scenario_ch06,
    ),
)


def _execute_scenario(
    spec: _ScenarioSpec,
    ctx: _ChaosContext,
) -> ChaosScenarioResult:
    """Run one scenario, converting any failure into a structured FAIL row."""
    started = time.perf_counter()
    try:
        outcome = spec.runner(ctx)
    except Exception as exc:
        duration_ms = round((time.perf_counter() - started) * 1000.0, 2)
        error = f"{type(exc).__name__}: {exc}"
        logger.exception("Chaos scenario %s failed: %s", spec.scenario_id, error)
        return ChaosScenarioResult(
            scenario_id=spec.scenario_id,
            title=spec.title,
            fault_injected=spec.fault_injected,
            acceptance=spec.acceptance,
            status="FAIL",
            passed=False,
            duration_ms=duration_ms,
            summary=f"FAILED: {error}",
            evidence={},
            error=error,
        )
    duration_ms = round((time.perf_counter() - started) * 1000.0, 2)
    return ChaosScenarioResult(
        scenario_id=spec.scenario_id,
        title=spec.title,
        fault_injected=spec.fault_injected,
        acceptance=spec.acceptance,
        status="PASS",
        passed=True,
        duration_ms=duration_ms,
        summary=outcome.summary,
        evidence=outcome.evidence,
        error=None,
    )


def _write_report(report: ChaosReport, output_path: Path) -> None:
    """Persist the report atomically as stable, sorted UTF-8 JSON."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    rendered = json.dumps(
        report.model_dump(mode="json"),
        ensure_ascii=False,
        indent=2,
        sort_keys=True,
    )
    temp_path = output_path.with_suffix(output_path.suffix + ".tmp")
    temp_path.write_text(rendered + "\n", encoding="utf-8")
    temp_path.replace(output_path)


def run_chaos_harness(
    *,
    snapshot_dir: Path = DEFAULT_SNAPSHOT_PATH,
    output_path: Path | None = DEFAULT_OUTPUT_PATH,
    database_url: str | None = None,
    seed: int = DEFAULT_SEED,
    workspace_dir: Path | None = None,
) -> ChaosReport:
    """Execute CH-01..CH-06 in an isolated workspace and return the report.

    Args:
        snapshot_dir: Directory containing the committed SHA-256 feed snapshots.
        output_path: Optional path where the JSON report is written atomically.
        database_url: Optional PostgreSQL URL override for ERP/ledger proofs.
        seed: Deterministic synthetic dataset seed (defaults to 202701).
        workspace_dir: Optional persistent workspace directory; a temporary
            directory is created and removed when omitted.

    Returns:
        Strict :class:`ChaosReport` consumable by the FastAPI ``/chaos`` route.
    """
    started = time.perf_counter()
    resolved_snapshot_dir = (
        snapshot_dir if snapshot_dir.is_absolute() else PROJECT_ROOT / snapshot_dir
    )
    temporary_dir: tempfile.TemporaryDirectory[str] | None = None
    if workspace_dir is None:
        temporary_dir = tempfile.TemporaryDirectory(prefix="control-tower-chaos-")
        resolved_workspace = Path(temporary_dir.name)
    else:
        resolved_workspace = Path(workspace_dir).expanduser().resolve()
        resolved_workspace.mkdir(parents=True, exist_ok=True)
    try:
        ctx = _prepare_context(
            snapshot_dir=resolved_snapshot_dir,
            workspace_dir=resolved_workspace,
            database_url=database_url,
            seed=seed,
        )
        results = tuple(_execute_scenario(spec, ctx) for spec in _SCENARIOS)
        passed = sum(1 for result in results if result.passed)
        failed = len(results) - passed
        report = ChaosReport(
            generated_at=datetime.now(tz=UTC),
            seed=seed,
            total=len(results),
            passed=passed,
            failed=failed,
            all_passed=failed == 0,
            duration_ms=round((time.perf_counter() - started) * 1000.0, 2),
            scenarios=results,
        )
        if output_path is not None:
            resolved_output = (
                output_path if output_path.is_absolute() else Path.cwd() / output_path
            )
            _write_report(report, resolved_output)
        return report
    finally:
        if temporary_dir is not None:
            temporary_dir.cleanup()


def _build_parser() -> argparse.ArgumentParser:
    """Create the CLI argument parser for ``uv run chaos``."""
    parser = argparse.ArgumentParser(
        description="Run the 6-scenario Control Tower Chaos Harness (F3-03)."
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT_PATH,
        help="Path for the JSON report consumed by the API/Workbench UI.",
    )
    parser.add_argument(
        "--snapshot-dir",
        type=Path,
        default=DEFAULT_SNAPSHOT_PATH,
        help="Committed external feed snapshot directory.",
    )
    parser.add_argument(
        "--database-url",
        default=None,
        help="Optional PostgreSQL URL override for CH-05/CH-06.",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=DEFAULT_SEED,
        help="Deterministic synthetic dataset seed.",
    )
    parser.add_argument(
        "--workspace-dir",
        type=Path,
        default=None,
        help="Optional persistent workspace directory for debugging artifacts.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point returning 0 only when all 6 chaos scenarios pass."""
    parser = _build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.INFO,
        format="%(levelname)s %(message)s",
        stream=sys.stderr,
    )
    report = run_chaos_harness(
        snapshot_dir=args.snapshot_dir,
        output_path=args.output,
        database_url=args.database_url,
        seed=args.seed,
        workspace_dir=args.workspace_dir,
    )
    rendered = json.dumps(
        report.model_dump(mode="json"),
        ensure_ascii=False,
        indent=2,
        sort_keys=True,
    )
    sys.stdout.write(rendered + "\n")
    logger.info(
        "Chaos harness finished: %d/%d passed in %.2fs (report: %s)",
        report.passed,
        report.total,
        report.duration_ms / 1000.0,
        args.output,
    )
    return 0 if report.all_passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
