"""E2E contract tests for closed-loop waiver_arbitrage node (F2-10, D17).

Drives real PostgreSQL/pgvector ``rag.contract_chunks``, real PyMuPDF PDFs,
``domain/sensitivity.py``, ``domain/force_majeure.py``, ``domain/solver.py``,
and ``domain/verifier.py`` with zero mocks or hardcoded ROI values.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg
import pytest

from control_tower.db.postgres import apply_migrations, connect
from control_tower.domain.force_majeure import (
    ForceMajeureEvaluation,
    ForceMajeureNotice,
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
from control_tower.domain.sensitivity import analyze_sensitivity
from control_tower.domain.solver import solve_single
from control_tower.domain.verifier import ClauseEvidence
from control_tower.graph.nodes.waiver_arbitrage import (
    run_waiver_arbitrage,
    waiver_arbitrage_node,
)
from control_tower.rag.ingest_pdfs import ingest_directory
from control_tower.rag.retriever import hybrid_search
from control_tower.synthetic.generator import generate_dataset
from control_tower.synthetic.network import NETWORK
from control_tower.synthetic.pdf_factory import (
    ClauseSpec,
    ContractPage,
    ContractSpec,
    build_contract_corpus,
    default_contract_specs,
)

DEFAULT_TEST_URL = (
    "postgresql://control_tower:control_tower@localhost:5432/control_tower"
)


def _db_url() -> str:
    url = os.environ.get("DATABASE_URL", DEFAULT_TEST_URL)
    try:
        with connect(url) as conn:
            apply_migrations(conn)
            conn.commit()
    except Exception as exc:  # pragma: no cover - skip only if DB unavailable
        pytest.skip(f"PostgreSQL + pgvector unavailable: {exc}")
    return url


def _spot_charter_spec() -> ContractSpec:
    """Supplemental carrier tariff containing Clause 9.2 (from generator.py)."""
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


def _ingest_corpus(
    tmp_path: Path, url: str, *, include_spot: bool = False
) -> tuple[psycopg.Connection[Any], Path]:
    specs = (
        (*default_contract_specs(), _spot_charter_spec())
        if include_spot
        else default_contract_specs()
    )
    corpus_dir = tmp_path / ("contracts_spot" if include_spot else "contracts")
    build_contract_corpus(corpus_dir, specs)
    conn = connect(url)
    ingest_directory(corpus_dir, conn=conn)
    return conn, corpus_dir


def _problem_from_scenario(scenario_code: str) -> SolverProblem:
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
        operator_constraints=tuple(
            OperatorConstraint(
                constraint_id=c.constraint_id,
                kind=c.kind,
                target_id=c.target_id,
                nl_text=c.nl_text,
            )
            for c in incident.operator_constraints
        ),
        max_solve_time_ms=1500,
    )


def _fm_wave_eval(
    *,
    node_id: str,
    wave_height_m: float,
    hours: int = 6,
    incident_id: str | None = None,
    entity_id: str | None = None,
) -> ForceMajeureEvaluation:
    start = datetime(2027, 1, 1, 0, 0, tzinfo=UTC)
    samples = tuple(
        OpenMeteoTelemetrySample(
            feed="open_meteo_marine",
            node_id=node_id,
            metric="wave_height_m",
            value=wave_height_m,
            observed_at=start + timedelta(hours=h),
        )
        for h in range(hours)
    )
    notice = ForceMajeureNotice(
        affected_node_id=node_id,
        clause_id="11.3",
        notice_submitted_at=start + timedelta(hours=4),
    )
    base = evaluate_force_majeure(open_meteo_samples=samples, notice=notice)
    if incident_id is not None or entity_id is not None:
        return base.model_copy(
            update={"incident_id": incident_id, "entity_id": entity_id}
        )
    return base


def test_s1_force_majeure_unlock_64k_eur_scoped_to_signatory(tmp_path: Path) -> None:
    """S1 retrieves Addendum 11.3, proves +64k EUR, and never leaks SLA relief."""
    url = _db_url()
    conn, corpus_dir = _ingest_corpus(tmp_path, url)
    try:
        # Multi-customer problem via HUB-VAL: CUST-IBERPLAST incurs 64,000 EUR
        # cliff; CUST-OTHER incurs 12,000 EUR SLA penalty (2 delayed buckets *
        # 6 h * 1,000 EUR/h). Addendum 11.3 must relieve ONLY CUST-IBERPLAST.
        problem = SolverProblem(
            incident_id="INC-F1-01",
            horizon_hours=12,
            bucket_hours=6,
            allow_final_backlog=True,
            nodes=(
                DomainNode(node_id="TERM-CAR", node_type="terminal"),
                DomainNode(node_id="HUB-VAL", node_type="hub"),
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
            ),
            initial_inventory=(
                InventoryEntry(
                    node_id="TERM-CAR", sku_id="PP-HOMO-25", quantity_t=60.0
                ),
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
                    disruption_id="DISR-INC-F1-01",
                    start_bucket=0,
                    end_bucket=2,
                    capacity_loss_pct=100.0,
                    disrupted_node_ids=("HUB-VAL",),
                ),
            ),
        )
        baseline_plan = solve_single(problem, anchor="MIN_COST")
        assert baseline_plan is not None
        assert baseline_plan.metrics.cliff_penalty_eur == pytest.approx(64_000.0)
        assert baseline_plan.metrics.sla_penalty_eur == pytest.approx(12_000.0)

        sensitivity = analyze_sensitivity(problem, baseline_plan)
        fm_eval = _fm_wave_eval(
            node_id="HUB-VAL",
            wave_height_m=3.8,
            hours=6,
            incident_id="INC-F1-01",
            entity_id="CUST-IBERPLAST",
        )
        assert fm_eval.eligible is True

        result = run_waiver_arbitrage(
            problem=problem,
            baseline_plan=baseline_plan,
            sensitivity=sensitivity,
            force_majeure_evaluations=(fm_eval,),
            conn=conn,
            pdf_dir=corpus_dir,
        )
        assert len(result.unlock_moves) == 1
        assert all(q.doc_types == ("ADDENDUM",) for q in result.queries)

        move = result.unlock_moves[0]
        assert move.move_type == "INVOKE_FORCE_MAJEURE"
        assert move.pdf_id == "CTR-IBERPLAST-2026-ADD"
        assert move.clause_id == "11.3"
        assert move.page_number == 5
        assert move.fee_eur == 0.0
        # CUST-OTHER's 12,000 EUR SLA penalty MUST remain untouched.
        assert move.waiver.sla_penalty_discount_pct == 0.0
        assert move.waiver.sla_waived_customer_ids == ("CUST-IBERPLAST",)
        assert move.waiver.cliff_waived_customer_ids == ("CUST-IBERPLAST",)
        assert move.gross_savings_eur == pytest.approx(64_000.0, abs=0.05)
        assert move.net_roi_eur == pytest.approx(64_000.0, abs=0.05)
        assert move.counterfactual_cost_eur == pytest.approx(12_000.0, abs=0.05)
        assert move.verified is True
        assert move.roi_verified is True
        assert move.citation_verified_independently is True
        assert move.telemetry_sha256 == fm_eval.telemetry_sha256

        # Mismatched incident_id FM eval must be rejected before RAG querying.
        wrong_inc = _fm_wave_eval(
            node_id="HUB-VAL", wave_height_m=3.8, hours=6, incident_id="OTHER-INC"
        )
        mismatch_res = run_waiver_arbitrage(
            problem=problem,
            baseline_plan=baseline_plan,
            sensitivity=sensitivity,
            force_majeure_evaluations=(wrong_inc,),
            conn=conn,
            pdf_dir=corpus_dir,
        )
        assert mismatch_res.unlock_moves == ()
        assert any(
            r.reason == "force_majeure_incident_mismatch"
            for r in mismatch_res.rejected_candidates
        )

        # Tampered external clause evidence must fail verification and block unlock.
        fm_hit = hybrid_search(
            "Force Majeure Relief Trigger clause 11.3",
            top_k=1,
            doc_types=("ADDENDUM",),
            conn=conn,
        ).hits[0]
        tampered = {
            fm_hit.chunk_id: ClauseEvidence(
                pdf_id=fm_hit.pdf_id,
                doc_type=fm_hit.doc_type,
                entity_id=fm_hit.entity_id,
                clause_id=fm_hit.clause_id,
                page_number=fm_hit.page_number,
                bbox_json=fm_hit.bbox_json,
                page_text="Unrelated contract text without the claimed quote.",
                bbox_text="Unrelated contract text without the claimed quote.",
            )
        }
        tampered_res = run_waiver_arbitrage(
            problem=problem,
            baseline_plan=baseline_plan,
            sensitivity=sensitivity,
            force_majeure_evaluations=(fm_eval,),
            conn=conn,
            clause_evidence_by_chunk=tampered,
        )
        assert tampered_res.unlock_moves == ()
        assert any(
            r.reason == "verifier_failed" for r in tampered_res.rejected_candidates
        )

        # LangGraph state wrapper round-trips JSON-serializable payloads.
        state_out = waiver_arbitrage_node(
            {
                "solver_problem": problem.model_dump(mode="json"),
                "baseline_plan": baseline_plan.model_dump(mode="json"),
                "sensitivity_report": sensitivity.model_dump(mode="json"),
                "force_majeure_evaluations": [fm_eval.model_dump(mode="json")],
            },
            conn=conn,
            pdf_dir=corpus_dir,
        )
        assert state_out["unlock_moves"][0]["net_roi_eur"] == pytest.approx(
            64_000.0, abs=0.05
        )
        assert state_out["unlock_moves"][0]["citation_verified_independently"] is True
    finally:
        conn.rollback()
        conn.close()


def test_s2_rail_waiver_clause_4_1_proves_118k4_gross_and_28x2_roi(
    tmp_path: Path,
) -> None:
    """S2 retrieves TransIberia Clause 4.1 (4,200 EUR) and proves +118.4k / 28.2x."""
    url = _db_url()
    conn, corpus_dir = _ingest_corpus(tmp_path, url)
    try:
        problem = SolverProblem(
            incident_id="INC-F2-01",
            horizon_hours=6,
            bucket_hours=6,
            nodes=(
                DomainNode(node_id="TERM-TAR", node_type="terminal"),
                DomainNode(
                    node_id="CUST-IBERPLAST",
                    node_type="customer",
                    tier="VIP",
                    sla_penalty_eur_per_hour=3400.0,
                    stoppage_cliff_eur=85_000.0,
                    stoppage_threshold_hours=36,
                    served_sku_ids=("PP-HOMO-25",),
                ),
            ),
            skus=(DomainSku(sku_id="PP-HOMO-25", food_grade=True),),
            edges=(
                DomainEdge(
                    edge_id="EDGE-TERM-TAR-IBERPLAST-RAIL",
                    source_node_id="TERM-TAR",
                    target_node_id="CUST-IBERPLAST",
                    mode="RAIL",
                    distance_km=250.0,
                    transit_hours=4.0,
                    capacity_t_per_day=400.0,
                    cost_eur_per_tonne=100.0,
                    co2_kg_per_tonne=8.0,
                    min_lot_tonnes=60.0,
                ),
                DomainEdge(
                    edge_id="EDGE-TERM-TAR-IBERPLAST-TRUCK",
                    source_node_id="TERM-TAR",
                    target_node_id="CUST-IBERPLAST",
                    mode="TRUCK",
                    distance_km=250.0,
                    transit_hours=4.0,
                    capacity_t_per_day=400.0,
                    cost_eur_per_tonne=100.0 + (118_400.0 / 30.0),
                    co2_kg_per_tonne=32.0,
                ),
            ),
            initial_inventory=(
                InventoryEntry(
                    node_id="TERM-TAR", sku_id="PP-HOMO-25", quantity_t=60.0
                ),
            ),
            demands=(
                DemandEntry(
                    customer_id="CUST-IBERPLAST",
                    sku_id="PP-HOMO-25",
                    bucket_index=0,
                    quantity_t=30.0,
                ),
            ),
        )
        baseline_plan = solve_single(problem, anchor="MIN_COST")
        assert baseline_plan is not None
        sensitivity = analyze_sensitivity(problem, baseline_plan)

        result = run_waiver_arbitrage(
            problem=problem,
            baseline_plan=baseline_plan,
            sensitivity=sensitivity,
            conn=conn,
            pdf_dir=corpus_dir,
        )
        assert len(result.unlock_moves) == 1
        move = result.unlock_moves[0]
        assert move.move_type == "APPLY_WAIVER"
        assert move.pdf_id == "CTR-TRANSIBERIA"
        assert move.clause_id == "4.1"
        assert move.fee_eur == pytest.approx(4200.0)
        assert move.gross_savings_eur == pytest.approx(118_400.0, abs=0.05)
        assert move.net_roi_eur == pytest.approx(114_200.0, abs=0.05)
        assert round(move.roi_ratio or 0.0, 1) == 28.2
        assert move.roi_verified is True
        assert move.citation_verified_independently is True
    finally:
        conn.rollback()
        conn.close()


def test_s2_real_network_honestly_rejects_negative_roi_rail_waiver(
    tmp_path: Path,
) -> None:
    """On raw S2 (zero cliff/SLA), Clause 4.1 stays selected yet rejected on net ROI."""
    url = _db_url()
    conn, corpus_dir = _ingest_corpus(tmp_path, url)
    try:
        problem = _problem_from_scenario("S2")
        baseline_plan = solve_single(problem, anchor="MIN_COST")
        assert baseline_plan is not None
        sensitivity = analyze_sensitivity(problem, baseline_plan, top_k=30)

        result = run_waiver_arbitrage(
            problem=problem,
            baseline_plan=baseline_plan,
            sensitivity=sensitivity,
            conn=conn,
            pdf_dir=corpus_dir,
        )
        assert any(
            bid.startswith("rail_min_lot:") for bid in result.considered_bottleneck_ids
        )
        assert result.unlock_moves == ()
        rejected_rail = [
            r
            for r in result.rejected_candidates
            if r.move_type == "APPLY_WAIVER" and r.reason == "non_positive_net_roi"
        ]
        assert len(rejected_rail) == 1
        assert rejected_rail[0].fee_eur == pytest.approx(4200.0)
        assert rejected_rail[0].net_roi_eur is not None
        assert rejected_rail[0].net_roi_eur < 0.0
    finally:
        conn.rollback()
        conn.close()


def test_s4_infeasible_iis_spot_rescue_honest_backlog_and_caller_exposure(
    tmp_path: Path,
) -> None:
    """S4 rescues INFEASIBLE via Clause 9.2 using verified backlog or caller exposure."""
    url = _db_url()
    conn, corpus_dir = _ingest_corpus(tmp_path, url, include_spot=True)
    try:
        problem = _problem_from_scenario("S4")
        assert solve_single(problem, anchor="MIN_COST") is None
        sensitivity = analyze_sensitivity(problem, None)
        assert sensitivity.iis is not None

        # Without caller exposure: real solver backlog delta (zero heuristic cliffs).
        result = run_waiver_arbitrage(
            problem=problem,
            baseline_plan=None,
            sensitivity=sensitivity,
            conn=conn,
            pdf_dir=corpus_dir,
        )
        assert result.re_solve_count == 2  # spot counterfactual + backlog exposure
        assert len(result.unlock_moves) == 1
        move = result.unlock_moves[0]
        assert move.move_type == "SPOT_CHARTER"
        assert move.pdf_id == "CTR-TRANSIBERIA-SPOT"
        assert move.clause_id == "9.2"
        assert move.fee_eur == pytest.approx(6800.0)
        assert move.rescues_infeasible is True
        assert move.counterfactual_status == "OPTIMAL"
        assert move.exposure_basis == "solver_backlog_delta"
        assert move.roi_verified is False
        assert move.citation_verified_independently is True
        # Matches real S4 backlog plan cost (no fabricated 375k EUR VIP cliffs).
        assert move.baseline_cost_eur == pytest.approx(143_530.83, abs=1.0)
        assert move.waiver.lifted_constraint_ids == ()
        assert set(move.waiver.extra_terminal_supply_t).isdisjoint(
            {"TERM-HUE", "TERM-PUE"}
        )

        # With explicit caller exposure (e.g. Gold 72 h exposure).
        caller_res = run_waiver_arbitrage(
            problem=problem,
            baseline_plan=None,
            sensitivity=sensitivity,
            infeasible_exposure_eur=396_455.63,
            conn=conn,
            pdf_dir=corpus_dir,
        )
        assert len(caller_res.unlock_moves) == 1
        c_move = caller_res.unlock_moves[0]
        assert c_move.exposure_basis == "caller_infeasible_exposure"
        assert c_move.baseline_cost_eur == pytest.approx(396_455.63)
        assert c_move.net_roi_eur == pytest.approx(
            396_455.63 - c_move.counterfactual_cost_eur, abs=0.05
        )
        assert c_move.roi_verified is False
        assert c_move.net_roi_eur > 0.0
    finally:
        conn.rollback()
        conn.close()


def test_infeasible_rail_min_lot_charges_per_lane_fee(tmp_path: Path) -> None:
    """INFEASIBLE + RAIL-MIN-LOTS with 2 lanes charges 2 * 4,200 = 8,400 EUR."""
    url = _db_url()
    conn, corpus_dir = _ingest_corpus(tmp_path, url)
    try:
        problem = SolverProblem(
            incident_id="INC-RAIL-IIS",
            horizon_hours=6,
            bucket_hours=6,
            nodes=(
                DomainNode(node_id="TERM-TAR", node_type="terminal"),
                DomainNode(
                    node_id="CUST-A",
                    node_type="customer",
                    tier="STANDARD",
                    served_sku_ids=("PP-HOMO-25",),
                ),
                DomainNode(
                    node_id="CUST-B",
                    node_type="customer",
                    tier="STANDARD",
                    served_sku_ids=("PP-HOMO-25",),
                ),
            ),
            skus=(DomainSku(sku_id="PP-HOMO-25", food_grade=True),),
            edges=(
                DomainEdge(
                    edge_id="EDGE-R1",
                    source_node_id="TERM-TAR",
                    target_node_id="CUST-A",
                    mode="RAIL",
                    distance_km=200.0,
                    transit_hours=3.0,
                    capacity_t_per_day=400.0,
                    cost_eur_per_tonne=50.0,
                    co2_kg_per_tonne=5.0,
                    min_lot_tonnes=60.0,
                ),
                DomainEdge(
                    edge_id="EDGE-R2",
                    source_node_id="TERM-TAR",
                    target_node_id="CUST-B",
                    mode="RAIL",
                    distance_km=220.0,
                    transit_hours=3.0,
                    capacity_t_per_day=400.0,
                    cost_eur_per_tonne=55.0,
                    co2_kg_per_tonne=5.5,
                    min_lot_tonnes=60.0,
                ),
            ),
            initial_inventory=(
                InventoryEntry(
                    node_id="TERM-TAR", sku_id="PP-HOMO-25", quantity_t=60.0
                ),
            ),
            demands=(
                DemandEntry(
                    customer_id="CUST-A",
                    sku_id="PP-HOMO-25",
                    bucket_index=0,
                    quantity_t=30.0,
                ),
                DemandEntry(
                    customer_id="CUST-B",
                    sku_id="PP-HOMO-25",
                    bucket_index=0,
                    quantity_t=30.0,
                ),
            ),
        )
        sensitivity = analyze_sensitivity(problem, None)
        assert sensitivity.status == "INFEASIBLE"
        assert sensitivity.iis is not None
        assert sensitivity.iis.constraint_ids == ("RAIL-MIN-LOTS",)

        result = run_waiver_arbitrage(
            problem=problem,
            baseline_plan=None,
            sensitivity=sensitivity,
            infeasible_exposure_eur=100_000.0,
            conn=conn,
            pdf_dir=corpus_dir,
        )
        assert len(result.unlock_moves) == 1
        move = result.unlock_moves[0]
        assert move.move_type == "APPLY_WAIVER"
        assert move.fee_eur == pytest.approx(8400.0)
        assert move.waiver.waive_rail_min_lots is False
        assert move.waiver.waived_rail_edge_ids == ("EDGE-R1", "EDGE-R2")
        assert move.counterfactual_status == "OPTIMAL"
        assert move.citation_verified_independently is True
    finally:
        conn.rollback()
        conn.close()


def test_s5_ineligible_force_majeure_blocked_without_unlock(tmp_path: Path) -> None:
    """S5 sub-threshold wave (3.02 m <= 3.5 m) blocks Force Majeure UnlockMove."""
    url = _db_url()
    conn, corpus_dir = _ingest_corpus(tmp_path, url)
    try:
        problem = _problem_from_scenario("S5")
        baseline_plan = solve_single(problem, anchor="MIN_COST")
        assert baseline_plan is not None
        sensitivity = analyze_sensitivity(problem, baseline_plan)

        ineligible_fm = _fm_wave_eval(node_id="TERM-BIL", wave_height_m=3.02, hours=6)
        assert ineligible_fm.eligible is False

        result = run_waiver_arbitrage(
            problem=problem,
            baseline_plan=baseline_plan,
            sensitivity=sensitivity,
            force_majeure_evaluations=(ineligible_fm,),
            conn=conn,
            pdf_dir=corpus_dir,
        )
        assert all(m.move_type != "INVOKE_FORCE_MAJEURE" for m in result.unlock_moves)
        assert not any("Force Majeure" in q.query for q in result.queries)
        assert any(
            r.move_type == "INVOKE_FORCE_MAJEURE"
            and r.reason == "force_majeure_ineligible"
            for r in result.rejected_candidates
        )
    finally:
        conn.rollback()
        conn.close()
