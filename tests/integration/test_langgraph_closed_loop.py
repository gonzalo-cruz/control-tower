"""E2E integration tests for the closed-loop parallel LangGraph (F2-07, D6, D17).

Drives the real ``StateGraph`` with ``PostgresSaver`` / ``AsyncPostgresSaver``,
DuckDB Gold warehouse, PyMuPDF PDFs + pgvector RAG, OR-Tools multi-period MILP,
sensitivity/IIS, ``waiver_arbitrage``, ``verifier_guardrail``, ``dry_run_diff``,
LangGraph ``interrupt()`` HITL, idempotent ACID ``erp_executor``, and ``FakeLLM``.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import httpx
import mlflow
import pytest
from langchain_core.runnables import RunnableConfig
from langgraph.types import Command
from pydantic import BaseModel, ConfigDict, SecretStr

from control_tower.config import OpenAICompatibleConfig, Settings
from control_tower.db.postgres import apply_migrations, connect
from control_tower.domain.force_majeure import (
    ForceMajeureEvaluation,
    ForceMajeureNotice,
    ForceMajeureTerms,
    OpenMeteoTelemetrySample,
    evaluate_force_majeure,
)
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
from control_tower.graph import (
    ControlTowerState,
    FakeLLM,
    GraphDependencies,
    LLMBudgetPolicy,
    LLMError,
    OpenAICompatibleLLM,
    TimeTravelError,
    afork_from_evidence_join,
    alist_branches,
    build_control_tower_graph,
    find_evidence_join_checkpoint,
    fork_from_evidence_join,
    generate_structured,
    list_branches,
    make_thread_config,
    open_async_postgres_checkpointer,
    open_postgres_checkpointer,
    resolve_llm_client,
)
from control_tower.graph.nodes.dry_run_diff import (
    DryRunRequest,
    ErpMutation,
    LegalCitation,
    LegalNoticeRequest,
)
from control_tower.graph.nodes.erp_executor import (
    ErpExecutionRequest,
    erp_executor_node,
)
from control_tower.graph.nodes.impact_sql import (
    CANONICAL_GOLD_SQL,
    SqlGenerationRequest,
)
from control_tower.graph.nodes.waiver_arbitrage import WaiverArbitrageConfig
from control_tower.graph.tracing import is_mlflow_tracing_active
from control_tower.lakehouse.ingest import run_pipeline
from control_tower.rag.ingest_pdfs import ingest_directory
from control_tower.synthetic.generator import generate_dataset
from control_tower.synthetic.network import NETWORK
from control_tower.synthetic.pdf_factory import (
    ClauseSpec,
    ContractPage,
    ContractSpec,
    build_contract_corpus,
    default_contract_specs,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SNAPSHOT_DIR = PROJECT_ROOT / "data" / "external" / "snapshots"
EFFECTIVE_AT = datetime(2026, 3, 15, 8, 0, tzinfo=UTC)


def _db_url() -> str:
    return Settings().database_url


def _cleanup_test_records(url: str, incident_ids: tuple[str, ...]) -> None:
    """Remove test rows written to ERP/ledger/checkpoints so reruns stay clean."""
    with connect(url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "DELETE FROM erp.execution_ledger WHERE incident_id = ANY(%s)",
                (list(incident_ids),),
            )
            cur.execute(
                "DELETE FROM erp.allocations WHERE allocation_id LIKE 'ALLOC-F207-%'"
            )
            cur.execute("DELETE FROM erp.shipments WHERE shipment_id LIKE 'SHP-F207-%'")
            cur.execute("DELETE FROM erp.orders WHERE order_id LIKE 'ORD-F207-%'")
            cur.execute(
                "DELETE FROM erp.customers WHERE customer_id LIKE 'CUST-F207-%'"
            )
        conn.commit()


def _seed_test_erp_order(url: str, tag: str) -> tuple[str, str, str, str]:
    """Insert a minimal synthetic customer/order/shipment for ACID ERP tests."""
    customer_id = f"CUST-F207-{tag}"
    order_id = f"ORD-F207-{tag}"
    shipment_id = f"SHP-F207-{tag}"
    allocation_id = f"ALLOC-F207-{tag}"
    with connect(url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO erp.customers (
                    customer_id, name, tier, sla_penalty_eur_per_hour,
                    stoppage_cliff_eur, stoppage_threshold_hours
                ) VALUES (%s, %s, 'VIP', 3400.0, 85000.0, 24)
                ON CONFLICT (customer_id) DO NOTHING
                """,
                (customer_id, f"F207 Synthetic {tag}"),
            )
            cur.execute(
                """
                INSERT INTO erp.orders (
                    order_id, customer_id, sku_id, quantity_t, due_at, status
                ) VALUES (%s, %s, 'PP-HOMO-25', 25.0, %s, 'OPEN')
                ON CONFLICT (order_id) DO NOTHING
                """,
                (order_id, customer_id, EFFECTIVE_AT + timedelta(hours=36)),
            )
            cur.execute(
                """
                INSERT INTO erp.shipments (
                    shipment_id, order_id, origin_node_id, destination_node_id,
                    mode, sku_id, quantity_t, depart_at, eta_at, status
                ) VALUES (%s, %s, 'TERM-CAR', 'HUB-VAL', 'TRUCK', 'PP-HOMO-25',
                          25.0, %s, %s, 'PLANNED')
                ON CONFLICT (shipment_id) DO NOTHING
                """,
                (
                    shipment_id,
                    order_id,
                    EFFECTIVE_AT,
                    EFFECTIVE_AT + timedelta(hours=12),
                ),
            )
        conn.commit()
    return customer_id, order_id, shipment_id, allocation_id


def _spot_charter_spec() -> ContractSpec:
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


def _problem_from_scenario(
    scenario_code: str,
    *,
    extra_constraints: tuple[OperatorConstraint, ...] = (),
) -> SolverProblem:
    dataset = generate_dataset(seed=202701)
    baseline = dataset.erp_baseline
    incident = next(
        inc for inc in dataset.incidents if inc.scenario_code == scenario_code
    )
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
        InventoryEntry(node_id=r.node_id, sku_id=r.sku_id, quantity_t=r.quantity_t)
        for r in baseline.inventory
    )
    demands = tuple(
        DemandEntry(
            customer_id=o.customer_id,
            sku_id=o.sku_id,
            bucket_index=min(
                11,
                max(
                    0,
                    int((o.due_at - baseline.base_time).total_seconds() // 21_600) - 1,
                ),
            ),
            quantity_t=o.quantity_t,
        )
        for o in baseline.orders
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
        operator_constraints=(
            *(
                OperatorConstraint(
                    constraint_id=c.constraint_id,
                    kind=c.kind,
                    target_id=c.target_id,
                    nl_text=c.nl_text,
                )
                for c in incident.operator_constraints
            ),
            *extra_constraints,
        ),
        max_solve_time_ms=1500,
    )


def _fm_wave_eval(
    *,
    incident_id: str,
    node_id: str,
    wave_height_m: float,
    entity_id: str = "CUST-IBERPLAST",
) -> ForceMajeureEvaluation:
    start = datetime(2027, 1, 1, 0, 0, tzinfo=UTC)
    samples = tuple(
        OpenMeteoTelemetrySample(
            feed="open_meteo_marine",
            node_id=node_id,
            metric="wave_height_m",
            value=wave_height_m,
            observed_at=start + timedelta(hours=offset),
        )
        for offset in range(6)
    )
    notice = ForceMajeureNotice(
        affected_node_id=node_id,
        clause_id="11.3",
        notice_submitted_at=start + timedelta(hours=4),
    )
    return evaluate_force_majeure(
        ForceMajeureTerms(clause_id="11.3"),
        open_meteo_samples=samples,
        notice=notice,
        affected_node_id=node_id,
    ).model_copy(update={"incident_id": incident_id, "entity_id": entity_id})


def _s1_cliff_problem(incident_id: str) -> SolverProblem:
    """S1 problem with IberPlast 64k EUR cliff so Force Majeure 11.3 unlocks ROI."""
    return SolverProblem(
        incident_id=incident_id,
        horizon_hours=12,
        bucket_hours=6,
        allow_final_backlog=True,
        nodes=(
            DomainNode(node_id="TERM-CAR", node_type="terminal"),
            DomainNode(node_id="HUB-VAL", node_type="hub"),
            DomainNode(node_id="HUB-MAD", node_type="hub"),
            DomainNode(
                node_id="CUST-IBERPLAST",
                node_type="customer",
                tier="VIP",
                sla_penalty_eur_per_hour=0.0,
                stoppage_cliff_eur=64_000.0,
                stoppage_threshold_hours=6,
                served_sku_ids=("PP-HOMO-25",),
            ),
            DomainNode(
                node_id="CUST-OTHER",
                node_type="customer",
                tier="STANDARD",
                sla_penalty_eur_per_hour=1000.0,
                served_sku_ids=("PP-HOMO-25",),
            ),
        ),
        skus=(DomainSku(sku_id="PP-HOMO-25", food_grade=True),),
        edges=(
            DomainEdge(
                edge_id="EDGE-TERM-CAR-HUB-VAL-TRUCK",
                source_node_id="TERM-CAR",
                target_node_id="HUB-VAL",
                mode="TRUCK",
                distance_km=200.0,
                transit_hours=3.0,
                capacity_t_per_day=400.0,
                cost_eur_per_tonne=15.0,
                co2_kg_per_tonne=10.0,
            ),
            DomainEdge(
                edge_id="EDGE-TERM-CAR-HUB-MAD-TRUCK",
                source_node_id="TERM-CAR",
                target_node_id="HUB-MAD",
                mode="TRUCK",
                distance_km=420.0,
                transit_hours=5.0,
                capacity_t_per_day=400.0,
                cost_eur_per_tonne=28.0,
                co2_kg_per_tonne=18.0,
            ),
            DomainEdge(
                edge_id="EDGE-HUB-VAL-IBERPLAST-TRUCK",
                source_node_id="HUB-VAL",
                target_node_id="CUST-IBERPLAST",
                mode="TRUCK",
                distance_km=40.0,
                transit_hours=1.0,
                capacity_t_per_day=400.0,
                cost_eur_per_tonne=5.0,
                co2_kg_per_tonne=2.0,
            ),
            DomainEdge(
                edge_id="EDGE-HUB-MAD-IBERPLAST-TRUCK",
                source_node_id="HUB-MAD",
                target_node_id="CUST-IBERPLAST",
                mode="TRUCK",
                distance_km=360.0,
                transit_hours=4.0,
                capacity_t_per_day=400.0,
                cost_eur_per_tonne=24.0,
                co2_kg_per_tonne=14.0,
            ),
            DomainEdge(
                edge_id="EDGE-HUB-VAL-OTHER-TRUCK",
                source_node_id="HUB-VAL",
                target_node_id="CUST-OTHER",
                mode="TRUCK",
                distance_km=50.0,
                transit_hours=1.0,
                capacity_t_per_day=400.0,
                cost_eur_per_tonne=5.0,
                co2_kg_per_tonne=2.0,
            ),
            DomainEdge(
                edge_id="EDGE-HUB-MAD-OTHER-TRUCK",
                source_node_id="HUB-MAD",
                target_node_id="CUST-OTHER",
                mode="TRUCK",
                distance_km=300.0,
                transit_hours=4.0,
                capacity_t_per_day=400.0,
                cost_eur_per_tonne=22.0,
                co2_kg_per_tonne=12.0,
            ),
        ),
        initial_inventory=(
            InventoryEntry(node_id="TERM-CAR", sku_id="PP-HOMO-25", quantity_t=60.0),
            InventoryEntry(node_id="HUB-VAL", sku_id="PP-HOMO-25", quantity_t=0.0),
            InventoryEntry(node_id="HUB-MAD", sku_id="PP-HOMO-25", quantity_t=0.0),
        ),
        demands=(
            DemandEntry(
                customer_id="CUST-IBERPLAST",
                sku_id="PP-HOMO-25",
                bucket_index=0,
                quantity_t=30.0,
            ),
            DemandEntry(
                customer_id="CUST-OTHER",
                sku_id="PP-HOMO-25",
                bucket_index=0,
                quantity_t=30.0,
            ),
        ),
        disruptions=(
            DisruptionWindow(
                disruption_id="DISR-S1-STORM",
                start_bucket=0,
                end_bucket=2,
                capacity_loss_pct=100.0,
                disrupted_node_ids=("TERM-CAR",),
            ),
        ),
        max_solve_time_ms=1500,
    )


def _make_dry_run_builder(
    *,
    order_id: str,
    shipment_id: str,
    allocation_id: str,
    notice_type_override: str | None = None,
) -> Any:
    def _builder(state: ControlTowerState) -> DryRunRequest | None:
        frontier = state.get("pareto_frontier") or {}
        selected_plan = state.get("selected_plan") or {}
        contracts = state.get("contracts_rag") or {}
        unlock_moves = state.get("unlock_moves") or []
        available_unlocks = state.get("available_unlocks") or []
        unlock_actions = state.get("unlock_actions") or []

        primary_move: dict[str, Any] | None = None
        if unlock_actions:
            target_uid = unlock_actions[0].get("unlock_id")
            target_cid = unlock_actions[0].get("clause_id")
            for candidate in (*available_unlocks, *unlock_moves):
                if (target_uid and candidate.get("unlock_id") == target_uid) or (
                    target_cid and candidate.get("clause_id") == target_cid
                ):
                    primary_move = dict(candidate)
                    break
        if primary_move is None and unlock_moves:
            primary_move = dict(unlock_moves[0])

        citation: LegalCitation | None = None
        if primary_move is not None:
            citation = LegalCitation(
                pdf_id=str(primary_move["pdf_id"]),
                doc_type=primary_move["doc_type"],
                entity_id=str(primary_move["entity_id"]),
                clause_id=str(primary_move["clause_id"]),
                page_number=int(primary_move["page_number"]),
                bbox_json=tuple(float(v) for v in primary_move["bbox_json"]),  # type: ignore[arg-type]
                verbatim_quote=str(primary_move["verbatim_quote"]),
            )
        else:
            for clause in contracts.get("clauses") or ():
                bbox = clause.get("bbox_json") or clause.get("bbox")
                quote = clause.get("verbatim_quote")
                if bbox and quote:
                    citation = LegalCitation(
                        pdf_id=str(clause["pdf_id"]),
                        doc_type=clause["doc_type"],
                        entity_id=str(clause["entity_id"]),
                        clause_id=str(clause["clause_id"]),
                        page_number=int(clause["page_number"]),
                        bbox_json=tuple(float(v) for v in bbox),  # type: ignore[arg-type]
                        verbatim_quote=str(quote),
                    )
                    break
        if citation is None:
            return None

        notice_type = notice_type_override or (
            "INVOKE_FORCE_MAJEURE"
            if primary_move and primary_move.get("move_type") == "INVOKE_FORCE_MAJEURE"
            else "APPLY_WAIVER"
        )
        mutations: tuple[ErpMutation, ...] = ()
        if frontier.get("status") in {"OPTIMAL", "FEASIBLE"}:
            mutations = (
                ErpMutation(
                    table="erp.shipments",
                    operation="UPDATE",
                    key={"shipment_id": shipment_id},
                    values={"status": "REROUTED"},
                ),
                ErpMutation(
                    table="erp.allocations",
                    operation="INSERT",
                    key={"allocation_id": allocation_id},
                    values={
                        "order_id": order_id,
                        "shipment_id": shipment_id,
                        "node_id": "TERM-PUE",
                        "sku_id": "PP-HOMO-25",
                        "quantity_t": 25.0,
                        "status": "RESERVED",
                    },
                ),
            )
        plan_id = str(selected_plan.get("plan_id") or "INFEASIBLE")
        return DryRunRequest(
            incident_id=str(state["incident_id"]),
            thread_id=str(state["thread_id"]),
            branch_id=str(state["branch_id"]),
            plan_id=plan_id,
            selected_plan=plan_id,
            effective_at=EFFECTIVE_AT,
            mutations=mutations,
            legal_notice=LegalNoticeRequest(
                notice_type=notice_type,  # type: ignore[arg-type]
                entity_id=citation.entity_id,
                counterparty=citation.entity_id,
                subject=f"{state['incident_id']} {state['branch_id']} {notice_type}",
                citations=(citation,),
                unlock_id=str(primary_move["unlock_id"]) if primary_move else None,
                fee_eur=float(primary_move.get("fee_eur", 0.0))
                if primary_move
                else 0.0,
                gross_savings_eur=(
                    float(primary_move["gross_savings_eur"])
                    if primary_move
                    and primary_move.get("gross_savings_eur") is not None
                    else None
                ),
                net_roi_eur=(
                    float(primary_move["net_roi_eur"])
                    if primary_move and primary_move.get("net_roi_eur") is not None
                    else None
                ),
            ),
        )

    return _builder


def _make_fake_sql_proposer(llm: FakeLLM) -> Any:
    def _proposer(request: SqlGenerationRequest) -> str:
        response = llm.complete(
            [
                {"role": "system", "content": "Return canonical Gold SELECT SQL."},
                {"role": "user", "content": request.incident.incident_id},
            ]
        )
        return response.content

    return _proposer


@pytest.fixture(scope="module")
def e2e_env(tmp_path_factory: pytest.TempPathFactory) -> Iterator[dict[str, Any]]:
    url = _db_url()
    with connect(url) as migration_conn:
        apply_migrations(migration_conn)
        migration_conn.commit()
    tmp_path = tmp_path_factory.mktemp("f207_e2e")
    dataset = generate_dataset(seed=202701)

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

    corpus_dir = tmp_path / "contracts"
    build_contract_corpus(corpus_dir, (*default_contract_specs(), _spot_charter_spec()))
    rag_conn = connect(url)
    ingest_directory(corpus_dir, conn=rag_conn)

    incidents_by_code = {
        inc.scenario_code: inc
        for inc in dataset.incidents
        if inc.scenario_code in {"S1", "S2", "S3", "S4", "S5"}
    }
    assert set(incidents_by_code) == {"S1", "S2", "S3", "S4", "S5"}
    incident_ids = tuple(inc.incident_id for inc in incidents_by_code.values())

    yield {
        "url": url,
        "warehouse_path": warehouse_path,
        "corpus_dir": corpus_dir,
        "rag_conn": rag_conn,
        "incidents": incidents_by_code,
        "incident_ids": incident_ids,
    }

    rag_conn.close()
    _cleanup_test_records(url, incident_ids)


def test_fake_llm_structured_validation_and_call_tracking() -> None:
    class _PlanSummary(BaseModel):
        model_config = ConfigDict(frozen=True, extra="forbid")
        branch: str
        ok: bool

    llm = FakeLLM(
        responses=[
            json.dumps({"branch": "v1", "ok": True}),
            "not valid json",
            {"branch": "v1"},  # missing required 'ok'
        ]
    )
    parsed, meta = generate_structured(
        llm,
        [{"role": "user", "content": "summarize"}],
        _PlanSummary,
    )
    assert parsed == _PlanSummary(branch="v1", ok=True)
    assert meta.provider == "fake"
    assert llm.call_count == 1

    with pytest.raises(LLMError, match="invalid JSON"):
        generate_structured(llm, [{"role": "user", "content": "bad"}], _PlanSummary)
    with pytest.raises(LLMError, match="validation"):
        generate_structured(llm, [{"role": "user", "content": "missing"}], _PlanSummary)
    assert llm.call_count == 3

    # resolve_llm_client must fail closed by default when LLM_API_KEY is unset
    offline_settings = Settings(llm_api_key=None)
    with pytest.raises(LLMError, match="LLM_API_KEY is required"):
        resolve_llm_client(offline_settings)
    assert isinstance(
        resolve_llm_client(offline_settings, fallback_to_fake=True),
        FakeLLM,
    )


def test_s1_parallel_fanout_multi_branch_forks_and_hitl_commit(
    e2e_env: dict[str, Any],
) -> None:
    async def _run() -> None:
        url: str = e2e_env["url"]
        s1 = e2e_env["incidents"]["S1"]
        _, order_id, shipment_id, allocation_id = _seed_test_erp_order(url, "S1")
        tag = uuid.uuid4().hex[:8]
        thread_id = f"thread-f207-s1-{tag}"

        fake_llm = FakeLLM(default_response=CANONICAL_GOLD_SQL)
        node_calls: list[str] = []

        def _spy(node_name: str, _state: ControlTowerState) -> None:
            node_calls.append(node_name)

        deps = GraphDependencies(
            warehouse_path=e2e_env["warehouse_path"],
            llm=fake_llm,
            rag_conn=e2e_env["rag_conn"],
            pdf_dir=e2e_env["corpus_dir"],
            arbitrage_config=WaiverArbitrageConfig(max_re_solves=3),
            dry_run_request_builder=_make_dry_run_builder(
                order_id=order_id,
                shipment_id=shipment_id,
                allocation_id=allocation_id,
            ),
            database_url=url,
            snapshot_dir=SNAPSHOT_DIR,
            on_node_enter=_spy,
        )

        async with open_async_postgres_checkpointer(url) as saver:
            graph = build_control_tower_graph(deps, checkpointer=saver)
            config = make_thread_config(thread_id)
            initial_state: ControlTowerState = {
                "incident": s1.model_dump(mode="json"),
                "incident_id": s1.incident_id,
                "thread_id": thread_id,
                "branch_id": "v1",
                "pdf_dir": str(e2e_env["corpus_dir"]),
                "base_solver_problem": _s1_cliff_problem(s1.incident_id).model_dump(
                    mode="json"
                ),
                "force_majeure_evaluations": [
                    _fm_wave_eval(
                        incident_id=s1.incident_id,
                        node_id="TERM-CAR",
                        wave_height_m=3.8,
                        entity_id="CUST-IBERPLAST",
                    ).model_dump(mode="json")
                ],
            }

            v1_out = await graph.ainvoke(initial_state, config)
            assert "__interrupt__" in v1_out
            assert v1_out["branch_id"] == "v1"
            assert v1_out["sql_impact"]["rows_returned"] > 0
            assert v1_out["contracts_rag"]["citations_verified"] > 0
            assert v1_out["contracts_rag"]["contradictions"]
            assert v1_out["pareto_frontier"]["status"] in {"OPTIMAL", "FEASIBLE"}
            assert v1_out["unlock_moves"]
            assert v1_out["verifier_guardrail"] is not None
            assert v1_out["citation_checks"]
            assert v1_out["verifier_guardrail"]["deterministic"][
                "citations_checked"
            ] == len(v1_out["citation_checks"])
            assert (
                v1_out["verifier_guardrail"]["deterministic"]["citations_valid"] is True
            )
            assert v1_out["verifier_guardrail"]["deterministic"]["bbox_valid"] is True
            assert v1_out["dry_run_diff"]["diff_sha256"]
            assert v1_out["legal_notice_packet"] is not None
            assert node_calls.count("impact_sql_agent") == 1
            assert node_calls.count("contracts_rag_agent") == 1
            assert fake_llm.call_count == 1

            # --- Fork 1: NL constraint banning Valencia hub (D6, 0 SQL/RAG) ---
            fork1 = await afork_from_evidence_join(
                graph,
                thread_id,
                branch_id="fork-1",
                parent_branch_id="v1",
                pending_nl_constraints=["No uses el almacen de Valencia"],
            )
            assert fork1.branch_id == "fork-1"
            assert fork1.branch_kind == "nl_constraint"
            assert fork1.interrupts
            assert node_calls.count("impact_sql_agent") == 1
            assert node_calls.count("contracts_rag_agent") == 1
            assert fake_llm.call_count == 1
            assert any(
                c["target_id"] == "HUB-VAL" for c in fork1.state["operator_constraints"]
            )
            assert fork1.state["node_execution_counts"]["impact_sql_agent"] == 1
            assert fork1.state["node_execution_counts"]["contracts_rag_agent"] == 1
            assert fork1.state["citation_checks"]
            assert fork1.state["verifier_guardrail"]["deterministic"][
                "citations_checked"
            ] == len(fork1.state["citation_checks"])

            # Inject a sibling-only unlock marker onto fork-1's latest snapshot
            # and verify fork-2 (parent_branch_id='v1') never borrows it.
            sentinel_unlock = {"unlock_id": "UNL-FORK1-ONLY-SENTINEL"}
            await graph.aupdate_state(
                cast(RunnableConfig, fork1.resume_config),
                {
                    "available_unlocks": [
                        *fork1.state["available_unlocks"],
                        sentinel_unlock,
                    ]
                },
            )

            # --- Fork 2: Unlock Move fork invoking Force Majeure Clause 11.3 ---
            fm_move = next(
                move
                for move in v1_out["unlock_moves"]
                if move["move_type"] == "INVOKE_FORCE_MAJEURE"
            )
            fork2 = await afork_from_evidence_join(
                graph,
                thread_id,
                branch_id="fork-2",
                parent_branch_id="v1",
                structured_unlock_action={
                    "move_type": "INVOKE_FORCE_MAJEURE",
                    "unlock_id": fm_move["unlock_id"],
                    "clause_id": fm_move["clause_id"],
                },
            )
            assert fork2.branch_id == "fork-2"
            assert fork2.branch_kind == "unlock_move"
            assert fork2.interrupts
            # Still exactly 1 SQL + 1 RAG across all 3 branches!
            assert node_calls.count("impact_sql_agent") == 1
            assert node_calls.count("contracts_rag_agent") == 1
            assert fake_llm.call_count == 1
            assert fork2.state["applied_waivers"]
            assert fork2.state["legal_notice_packet"]["notice_type"] == (
                "INVOKE_FORCE_MAJEURE"
            )
            assert fork2.state["legal_notice_packet"]["telemetry_proofs"]
            assert fork2.source_checkpoint_id == fork1.source_checkpoint_id
            assert all(
                item.get("unlock_id") != "UNL-FORK1-ONLY-SENTINEL"
                for item in fork2.state["available_unlocks"]
            )

            # Immutable branch lineage preserves v1, fork-1, fork-2
            branches = await alist_branches(graph, thread_id)
            branch_ids = {b.branch_id for b in branches}
            assert {"v1", "fork-1", "fork-2"}.issubset(branch_ids)

            # Mismatched operator selected_plan_id must fail closed before ERP writes
            with pytest.raises(ValueError, match="does not match dry-run plan_id"):
                await graph.ainvoke(
                    Command(
                        resume={
                            "decision": "APPROVED",
                            "actor": "ops-lead",
                            "selected_plan_id": "WRONG-PLAN-ID",
                        }
                    ),
                    cast(RunnableConfig, fork2.resume_config),
                )
            with connect(url) as conn, conn.cursor() as cur:
                cur.execute(
                    "SELECT status FROM erp.shipments WHERE shipment_id = %s",
                    (shipment_id,),
                )
                assert cur.fetchone() == ("PLANNED",)

            # Fresh fork-3 resumes cleanly with matching APPROVED -> atomic ERP commit
            fork3 = await afork_from_evidence_join(
                graph,
                thread_id,
                branch_id="fork-3",
                parent_branch_id="v1",
                structured_unlock_action={
                    "move_type": "INVOKE_FORCE_MAJEURE",
                    "unlock_id": fm_move["unlock_id"],
                    "clause_id": fm_move["clause_id"],
                },
            )
            assert node_calls.count("impact_sql_agent") == 1
            assert node_calls.count("contracts_rag_agent") == 1
            committed = await graph.ainvoke(
                Command(
                    resume={
                        "decision": "APPROVED",
                        "actor": "ops-lead",
                        "notes": "Force Majeure Clause 11.3 verified",
                    }
                ),
                cast(RunnableConfig, fork3.resume_config),
            )
            assert committed["hitl_decision"]["decision"] == "APPROVED"
            assert committed["erp_execution"]["applied"] is True
            assert committed["erp_execution"]["already_executed"] is False
            assert committed["erp_execution"]["rows_affected"] == 2

            with connect(url) as conn, conn.cursor() as cur:
                cur.execute(
                    "SELECT status FROM erp.shipments WHERE shipment_id = %s",
                    (shipment_id,),
                )
                assert cur.fetchone() == ("REROUTED",)
                cur.execute(
                    "SELECT COUNT(*) FROM erp.execution_ledger "
                    "WHERE idempotency_key = %s",
                    (committed["erp_execution"]["idempotency_key"],),
                )
                assert cur.fetchone() == (1,)

    asyncio.run(_run())


def test_s2_s3_s4_s5_closed_loop_and_idempotency(e2e_env: dict[str, Any]) -> None:
    url: str = e2e_env["url"]
    with open_postgres_checkpointer(url) as saver:
        # --- S2: Tarragona strike + ADR segregation + Unlock Move fork ---
        s2 = e2e_env["incidents"]["S2"]
        s2_thread = f"thread-f207-s2-{uuid.uuid4().hex[:8]}"
        s2_calls: list[str] = []
        s2_llm = FakeLLM(default_response=CANONICAL_GOLD_SQL)
        s2_graph = build_control_tower_graph(
            GraphDependencies(
                warehouse_path=e2e_env["warehouse_path"],
                sql_proposer=_make_fake_sql_proposer(s2_llm),
                llm=s2_llm,
                rag_conn=e2e_env["rag_conn"],
                pdf_dir=e2e_env["corpus_dir"],
                arbitrage_config=WaiverArbitrageConfig(max_re_solves=3),
                database_url=url,
                snapshot_dir=SNAPSHOT_DIR,
                on_node_enter=lambda name, _s: s2_calls.append(name),
            ),
            checkpointer=saver,
        )
        s2_out = s2_graph.invoke(
            {
                "incident": s2.model_dump(mode="json"),
                "incident_id": s2.incident_id,
                "thread_id": s2_thread,
                "branch_id": "v1",
                "pdf_dir": str(e2e_env["corpus_dir"]),
                "base_solver_problem": _problem_from_scenario("S2").model_dump(
                    mode="json"
                ),
            },
            make_thread_config(s2_thread),
        )
        assert "__interrupt__" in s2_out
        assert s2_out["pareto_frontier"]["status"] in {"OPTIMAL", "FEASIBLE"}
        assert s2_calls.count("impact_sql_agent") == 1
        assert s2_calls.count("contracts_rag_agent") == 1

        # Fork S2 with a rail ban constraint -> 0 extra SQL/RAG executions
        s2_fork = fork_from_evidence_join(
            s2_graph,
            s2_thread,
            branch_id="fork-1",
            parent_branch_id="v1",
            pending_nl_constraints=["No uses el modo rail"],
        )
        assert s2_fork.interrupts
        assert s2_calls.count("impact_sql_agent") == 1
        assert s2_calls.count("contracts_rag_agent") == 1

        # --- S3: Madrid hub bottleneck + REJECTED HITL leaves ERP untouched ---
        s3 = e2e_env["incidents"]["S3"]
        s3_thread = f"thread-f207-s3-{uuid.uuid4().hex[:8]}"
        s3_llm = FakeLLM(default_response=CANONICAL_GOLD_SQL)
        s3_graph = build_control_tower_graph(
            GraphDependencies(
                warehouse_path=e2e_env["warehouse_path"],
                sql_proposer=_make_fake_sql_proposer(s3_llm),
                llm=s3_llm,
                rag_conn=e2e_env["rag_conn"],
                pdf_dir=e2e_env["corpus_dir"],
                arbitrage_config=WaiverArbitrageConfig(max_re_solves=2),
                database_url=url,
                snapshot_dir=SNAPSHOT_DIR,
            ),
            checkpointer=saver,
        )
        s3_cfg = make_thread_config(s3_thread)
        s3_out = s3_graph.invoke(
            {
                "incident": s3.model_dump(mode="json"),
                "incident_id": s3.incident_id,
                "thread_id": s3_thread,
                "branch_id": "v1",
                "pdf_dir": str(e2e_env["corpus_dir"]),
                "base_solver_problem": _problem_from_scenario("S3").model_dump(
                    mode="json"
                ),
            },
            s3_cfg,
        )
        assert "__interrupt__" in s3_out
        s3_rejected = s3_graph.invoke(
            Command(resume={"decision": "REJECTED", "actor": "ops-reviewer"}),
            s3_cfg,
        )
        assert s3_rejected["hitl_decision"]["decision"] == "REJECTED"
        assert s3_rejected.get("erp_execution") is None

        # --- S4: Huelva outage -> honest INFEASIBLE + IIS + 0-recompute fork ---
        s4 = e2e_env["incidents"]["S4"]
        s4_thread = f"thread-f207-s4-{uuid.uuid4().hex[:8]}"
        s4_calls: list[str] = []
        s4_llm = FakeLLM(default_response=CANONICAL_GOLD_SQL)
        s4_graph = build_control_tower_graph(
            GraphDependencies(
                warehouse_path=e2e_env["warehouse_path"],
                sql_proposer=_make_fake_sql_proposer(s4_llm),
                llm=s4_llm,
                rag_conn=e2e_env["rag_conn"],
                pdf_dir=e2e_env["corpus_dir"],
                arbitrage_config=WaiverArbitrageConfig(max_re_solves=3),
                database_url=url,
                snapshot_dir=SNAPSHOT_DIR,
                on_node_enter=lambda name, _s: s4_calls.append(name),
            ),
            checkpointer=saver,
        )
        s4_out = s4_graph.invoke(
            {
                "incident": s4.model_dump(mode="json"),
                "incident_id": s4.incident_id,
                "thread_id": s4_thread,
                "branch_id": "v1",
                "pdf_dir": str(e2e_env["corpus_dir"]),
                "base_solver_problem": _problem_from_scenario("S4").model_dump(
                    mode="json"
                ),
            },
            make_thread_config(s4_thread),
        )
        assert "__interrupt__" in s4_out
        assert s4_out["pareto_frontier"]["status"] == "INFEASIBLE"
        assert s4_out["sensitivity_report"]["iis"] is not None
        assert s4_out["verifier_guardrail"]["requires_escalation"] is True
        assert s4_calls.count("impact_sql_agent") == 1
        assert s4_calls.count("contracts_rag_agent") == 1

        # Trying to approve an INFEASIBLE plan must never invoke erp_executor
        s4_done = s4_graph.invoke(
            Command(resume={"decision": "APPROVED", "actor": "ops-lead"}),
            make_thread_config(s4_thread),
        )
        assert s4_done.get("erp_execution") is None

        # Fork S4 with NL constraint: still 0 SQL/RAG re-executions
        s4_fork = fork_from_evidence_join(
            s4_graph,
            s4_thread,
            branch_id="fork-1",
            parent_branch_id="v1",
            pending_nl_constraints=[
                "No uses Puertollano ni transporte por ferrocarril"
            ],
        )
        assert s4_fork.state["pareto_frontier"]["status"] == "INFEASIBLE"
        assert s4_calls.count("impact_sql_agent") == 1
        assert s4_calls.count("contracts_rag_agent") == 1
        assert {b.branch_id for b in list_branches(s4_graph, s4_thread)} >= {
            "v1",
            "fork-1",
        }
        assert find_evidence_join_checkpoint(s4_graph, s4_thread, branch_id="v1")
        with pytest.raises(TimeTravelError, match="No 'evidence_join' checkpoint"):
            find_evidence_join_checkpoint(s4_graph, "thread-does-not-exist")
        s4_fork_rejected = s4_graph.invoke(
            Command(resume={"decision": "REJECTED", "actor": "ops-reviewer"}),
            cast(RunnableConfig, s4_fork.resume_config),
        )
        assert s4_fork_rejected["hitl_decision"]["decision"] == "REJECTED"
        assert s4_fork_rejected.get("erp_execution") is None

        # --- S5: Bilbao delay + commit + duplicate idempotency replay ---
        s5 = e2e_env["incidents"]["S5"]
        _, order_id, shipment_id, allocation_id = _seed_test_erp_order(url, "S5")
        s5_thread = f"thread-f207-s5-{uuid.uuid4().hex[:8]}"
        s5_llm = FakeLLM(default_response=CANONICAL_GOLD_SQL)
        s5_graph = build_control_tower_graph(
            GraphDependencies(
                warehouse_path=e2e_env["warehouse_path"],
                sql_proposer=_make_fake_sql_proposer(s5_llm),
                llm=s5_llm,
                rag_conn=e2e_env["rag_conn"],
                pdf_dir=e2e_env["corpus_dir"],
                arbitrage_config=WaiverArbitrageConfig(max_re_solves=2),
                dry_run_request_builder=_make_dry_run_builder(
                    order_id=order_id,
                    shipment_id=shipment_id,
                    allocation_id=allocation_id,
                    notice_type_override="APPLY_WAIVER",
                ),
                database_url=url,
                snapshot_dir=SNAPSHOT_DIR,
            ),
            checkpointer=saver,
        )
        s5_cfg = make_thread_config(s5_thread)
        s5_out = s5_graph.invoke(
            {
                "incident": s5.model_dump(mode="json"),
                "incident_id": s5.incident_id,
                "thread_id": s5_thread,
                "branch_id": "v1",
                "pdf_dir": str(e2e_env["corpus_dir"]),
                "base_solver_problem": _problem_from_scenario("S5").model_dump(
                    mode="json"
                ),
            },
            s5_cfg,
        )
        assert "__interrupt__" in s5_out
        assert s5_out["pareto_frontier"]["status"] in {"OPTIMAL", "FEASIBLE"}
        s5_committed = s5_graph.invoke(
            Command(resume={"decision": "APPROVED", "actor": "ops-lead"}),
            s5_cfg,
        )
        receipt = s5_committed["erp_execution"]
        assert receipt["applied"] is True
        assert receipt["already_executed"] is False

        # Replaying the exact same approved execution is strictly idempotent
        replay_req = ErpExecutionRequest(
            incident_id=s5.incident_id,
            thread_id=s5_thread,
            branch_id="v1",
            plan_id=s5_committed["dry_run_diff"]["plan_id"],
            selected_plan=s5_committed["dry_run_diff"]["plan_id"],
            idempotency_key=receipt["idempotency_key"],
            diff_sha256=receipt["diff_sha256"],
            legal_notice_sha256=receipt["legal_notice_sha256"],
            executed_by="ops-lead",
            effective_at=EFFECTIVE_AT,
            mutations=tuple(s5_committed["dry_run_request"]["mutations"]),
        )
        replay = erp_executor_node(replay_req, database_url=url)
        assert replay.applied is False
        assert replay.already_executed is True
        assert replay.rows_affected == receipt["rows_affected"]
        with connect(url) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT COUNT(*) FROM erp.execution_ledger WHERE idempotency_key = %s",
                (receipt["idempotency_key"],),
            )
            assert cur.fetchone() == (1,)


def test_mlflow_tracing_hierarchy_branches_tokens_cost_and_roi(
    e2e_env: dict[str, Any], tmp_path: Path
) -> None:
    """Local MLflow 3 traces expose branch hierarchy, tokens, EUR cost and ROI."""
    url: str = e2e_env["url"]
    s1 = e2e_env["incidents"]["S1"]
    tag = uuid.uuid4().hex[:8]
    thread_id = f"thread-f301-trace-{tag}"
    mlruns_uri = f"sqlite:///{tmp_path / 'mlflow.db'}"

    def _completion(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/chat/completions")
        return httpx.Response(
            200,
            json={
                "model": "deepseek-chat",
                "choices": [{"message": {"content": CANONICAL_GOLD_SQL}}],
                "usage": {
                    "prompt_tokens": 120,
                    "completion_tokens": 30,
                    "total_tokens": 150,
                },
            },
        )

    llm = OpenAICompatibleLLM(
        OpenAICompatibleConfig(
            provider="deepseek",
            base_url="https://api.deepseek.com/v1",
            model="deepseek-chat",
            api_key=SecretStr("unit-test-token"),
        ),
        transport=httpx.MockTransport(_completion),
    )
    settings = Settings(
        mlflow_tracking_uri=mlruns_uri,
        external_feeds_mode="snapshot",
    )
    deps = GraphDependencies(
        warehouse_path=e2e_env["warehouse_path"],
        llm=llm,
        budget_policy=LLMBudgetPolicy(app_mode="live", cache_enabled=False),
        rag_conn=e2e_env["rag_conn"],
        pdf_dir=e2e_env["corpus_dir"],
        arbitrage_config=WaiverArbitrageConfig(max_re_solves=3),
        database_url=url,
        snapshot_dir=SNAPSHOT_DIR,
        settings=settings,
    )
    initial_state: ControlTowerState = {
        "incident": s1.model_dump(mode="json"),
        "incident_id": s1.incident_id,
        "thread_id": thread_id,
        "branch_id": "v1",
        "pdf_dir": str(e2e_env["corpus_dir"]),
        "base_solver_problem": _s1_cliff_problem(s1.incident_id).model_dump(
            mode="json"
        ),
        "force_majeure_evaluations": [
            _fm_wave_eval(
                incident_id=s1.incident_id,
                node_id="TERM-CAR",
                wave_height_m=3.8,
                entity_id="CUST-IBERPLAST",
            ).model_dump(mode="json")
        ],
    }
    with open_postgres_checkpointer(url) as saver:
        graph = build_control_tower_graph(deps, checkpointer=saver)
        assert is_mlflow_tracing_active()
        v1_out = graph.invoke(initial_state, make_thread_config(thread_id))
        assert "__interrupt__" in v1_out
        assert v1_out["unlock_moves"]
        fm_move = next(
            move
            for move in v1_out["unlock_moves"]
            if move["move_type"] == "INVOKE_FORCE_MAJEURE"
        )
        fork1 = fork_from_evidence_join(
            graph,
            thread_id,
            branch_id="fork-1",
            parent_branch_id="v1",
            pending_nl_constraints=["No uses el almacen de Valencia"],
        )
        fork2 = fork_from_evidence_join(
            graph,
            thread_id,
            branch_id="fork-2",
            parent_branch_id="v1",
            structured_unlock_action={
                "move_type": "INVOKE_FORCE_MAJEURE",
                "unlock_id": fm_move["unlock_id"],
                "clause_id": fm_move["clause_id"],
            },
        )
        assert fork1.interrupts
        assert fork2.interrupts

    mlflow.flush_trace_async_logging()
    experiment = mlflow.get_experiment_by_name("control-tower")
    assert experiment is not None
    traces = mlflow.search_traces(
        locations=[experiment.experiment_id],
        filter_string=f"tags.thread_id = '{thread_id}'",
        return_type="list",
        include_spans=True,
        max_results=10,
    )
    by_branch = {trace.info.tags.get("branch_id"): trace for trace in traces}
    assert {"v1", "fork-1", "fork-2"} <= set(by_branch)

    expected_unit_cost = round((120 / 1000.0) * 0.00025 + (30 / 1000.0) * 0.0010, 8)
    expected_v1_roi = max(float(m["net_roi_eur"]) for m in v1_out["unlock_moves"])

    for branch in ("v1", "fork-1", "fork-2"):
        trace = by_branch[branch]
        assert trace.info.tags.get("incident_id") == s1.incident_id
        assert trace.info.trace_metadata.get("mlflow.trace.session") == thread_id
        assert trace.info.tags.get("unlock_roi_eur")
        roots = [span for span in trace.data.spans if span.parent_id is None]
        assert len(roots) == 1
        root = roots[0]
        assert root.name == f"incident:{s1.incident_id}:{branch}"
        root_attrs = dict(root.attributes or {})
        assert root_attrs["branch_id"] == branch
        assert root_attrs["incident_id"] == s1.incident_id
        assert float(root_attrs["latency_ms"]) > 0.0
        for key in (
            "prompt_tokens",
            "completion_tokens",
            "total_tokens",
            "cost_eur",
            "unlock_roi_eur",
        ):
            assert key in root_attrs
        if branch in {"v1", "fork-1"}:
            assert float(root_attrs["unlock_roi_eur"]) == pytest.approx(expected_v1_roi)
        else:
            assert float(root_attrs["unlock_roi_eur"]) == pytest.approx(
                float(fm_move["net_roi_eur"])
            )

        node_spans = {
            str((span.attributes or {}).get("node")): span
            for span in trace.data.spans
            if (span.attributes or {}).get("node")
        }
        if branch == "v1":
            assert {
                "intake",
                "evidence_join",
                "optimizer",
                "waiver_arbitrage",
                "hitl_approval",
            } <= set(node_spans)
        else:
            assert {
                "constraint_parser",
                "optimizer",
                "waiver_arbitrage",
                "hitl_approval",
            } <= set(node_spans)
        for node_span in node_spans.values():
            attrs = dict(node_span.attributes or {})
            assert attrs["branch_id"] == branch
            assert float(attrs["latency_ms"]) >= 0.0
            for key in (
                "prompt_tokens",
                "completion_tokens",
                "cost_eur",
                "unlock_roi_eur",
            ):
                assert key in attrs

        if branch == "v1":
            assert {"impact_sql_agent", "contracts_rag_agent"} <= set(node_spans)
            sql_attrs = dict(node_spans["impact_sql_agent"].attributes or {})
            assert sql_attrs["prompt_tokens"] == 120
            assert sql_attrs["completion_tokens"] == 30
            assert float(sql_attrs["cost_eur"]) == pytest.approx(expected_unit_cost)
            assert root_attrs["prompt_tokens"] == 120
            assert root_attrs["completion_tokens"] == 30
            assert float(root_attrs["cost_eur"]) == pytest.approx(expected_unit_cost)
            assert trace.info.token_usage == {
                "input_tokens": 120,
                "output_tokens": 30,
                "total_tokens": 150,
            }
            llm_spans = [span for span in trace.data.spans if span.span_type == "LLM"]
            assert len(llm_spans) == 1
            llm_attrs = dict(llm_spans[0].attributes or {})
            assert llm_attrs["prompt_tokens"] == 120
            assert llm_attrs["completion_tokens"] == 30
            assert float(llm_attrs["cost_eur"]) == pytest.approx(expected_unit_cost)
            assert "mlflow.chat.tokenUsage" in llm_attrs
            assert "mlflow.llm.cost" in llm_attrs
            assert trace.info.cost is not None
            assert float(trace.info.cost["total_cost"]) == pytest.approx(
                expected_unit_cost
            )
        else:
            # Time-Travel forks must never re-run SQL or RAG spans (D6).
            assert "impact_sql_agent" not in node_spans
            assert "contracts_rag_agent" not in node_spans
            assert trace.info.token_usage == {
                "input_tokens": 0,
                "output_tokens": 0,
                "total_tokens": 0,
            }


def test_mlflow_tracing_async_ainvoke_and_fork(
    e2e_env: dict[str, Any], tmp_path: Path
) -> None:
    """TracedGraph.ainvoke and async Time-Travel forks persist traced spans."""

    async def _run() -> None:
        url: str = e2e_env["url"]
        s1 = e2e_env["incidents"]["S1"]
        tag = uuid.uuid4().hex[:8]
        thread_id = f"thread-f301-async-{tag}"
        settings = Settings(
            mlflow_tracking_uri=f"sqlite:///{tmp_path / 'mlflow_async.db'}",
            external_feeds_mode="snapshot",
        )
        fake_llm = FakeLLM(default_response=CANONICAL_GOLD_SQL)
        deps = GraphDependencies(
            warehouse_path=e2e_env["warehouse_path"],
            llm=fake_llm,
            rag_conn=e2e_env["rag_conn"],
            pdf_dir=e2e_env["corpus_dir"],
            arbitrage_config=WaiverArbitrageConfig(max_re_solves=3),
            database_url=url,
            snapshot_dir=SNAPSHOT_DIR,
            settings=settings,
        )
        initial_state: ControlTowerState = {
            "incident": s1.model_dump(mode="json"),
            "incident_id": s1.incident_id,
            "thread_id": thread_id,
            "branch_id": "v1",
            "pdf_dir": str(e2e_env["corpus_dir"]),
            "base_solver_problem": _s1_cliff_problem(s1.incident_id).model_dump(
                mode="json"
            ),
            "force_majeure_evaluations": [
                _fm_wave_eval(
                    incident_id=s1.incident_id,
                    node_id="TERM-CAR",
                    wave_height_m=3.8,
                    entity_id="CUST-IBERPLAST",
                ).model_dump(mode="json")
            ],
        }
        async with open_async_postgres_checkpointer(url) as saver:
            graph = build_control_tower_graph(deps, checkpointer=saver)
            assert is_mlflow_tracing_active()
            v1_out = await graph.ainvoke(initial_state, make_thread_config(thread_id))
            assert "__interrupt__" in v1_out
            fork = await afork_from_evidence_join(
                graph,
                thread_id,
                branch_id="fork-1",
                parent_branch_id="v1",
                pending_nl_constraints=["No uses el almacen de Valencia"],
            )
            assert fork.interrupts

        mlflow.flush_trace_async_logging()
        experiment = mlflow.get_experiment_by_name("control-tower")
        assert experiment is not None
        traces = mlflow.search_traces(
            locations=[experiment.experiment_id],
            filter_string=f"tags.thread_id = '{thread_id}'",
            return_type="list",
            include_spans=True,
            max_results=10,
        )
        by_branch = {trace.info.tags.get("branch_id"): trace for trace in traces}
        assert {"v1", "fork-1"} <= set(by_branch)
        for branch in ("v1", "fork-1"):
            trace = by_branch[branch]
            assert trace.info.trace_metadata.get("mlflow.trace.session") == thread_id
            roots = [span for span in trace.data.spans if span.parent_id is None]
            assert len(roots) == 1
            assert roots[0].name == f"incident:{s1.incident_id}:{branch}"
            node_spans = {
                str((span.attributes or {}).get("node")): span
                for span in trace.data.spans
                if (span.attributes or {}).get("node")
            }
            for node_span in node_spans.values():
                attrs = dict(node_span.attributes or {})
                assert attrs["branch_id"] == branch
                assert float(attrs["latency_ms"]) >= 0.0
                assert "cost_eur" in attrs
            if branch == "v1":
                assert {"impact_sql_agent", "contracts_rag_agent"} <= set(node_spans)
            else:
                assert "impact_sql_agent" not in node_spans
                assert "contracts_rag_agent" not in node_spans

    asyncio.run(_run())
