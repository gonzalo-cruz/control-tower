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
from control_tower.graph.nodes.waiver_arbitrage import (
    run_waiver_arbitrage,
    waiver_arbitrage_node,
)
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
) -> psycopg.Connection[Any]:
    specs = (
        (*default_contract_specs(), _spot_charter_spec())
        if include_spot
        else default_contract_specs()
    )
    corpus_dir = tmp_path / ("contracts_spot" if include_spot else "contracts")
    build_contract_corpus(corpus_dir, specs)
    conn = connect(url)
    ingest_directory(corpus_dir, conn=conn)
    return conn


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
    return evaluate_force_majeure(open_meteo_samples=samples, notice=notice)


def test_s1_force_majeure_unlock_64k_eur_telemetry_verified(tmp_path: Path) -> None:
    """S1 retrieves Addendum 11.3 from pgvector and proves +64,000 EUR Force Majeure ROI."""
    url = _db_url()
    conn = _ingest_corpus(tmp_path, url)
    try:
        # 2-bucket delay under disruption triggers exactly 64,000 EUR cliff exposure
        # for CUST-IBERPLAST; Force Majeure (fee=0) suspends it completely.
        problem = SolverProblem(
            incident_id="INC-F1-01",
            horizon_hours=12,
            bucket_hours=6,
            allow_final_backlog=True,
            nodes=(
                DomainNode(node_id="TERM-CAR", node_type="terminal"),
                DomainNode(
                    node_id="CUST-IBERPLAST",
                    node_type="customer",
                    tier="VIP",
                    sla_penalty_eur_per_hour=0.0,
                    stoppage_cliff_eur=64_000.0,
                    stoppage_threshold_hours=6,
                    served_sku_ids=("PP-HOMO-25",),
                ),
            ),
            skus=(DomainSku(sku_id="PP-HOMO-25", food_grade=True),),
            edges=(
                DomainEdge(
                    edge_id="EDGE-TERM-CAR-IBERPLAST-TRUCK",
                    source_node_id="TERM-CAR",
                    target_node_id="CUST-IBERPLAST",
                    mode="TRUCK",
                    distance_km=240.0,
                    transit_hours=4.0,
                    capacity_t_per_day=400.0,
                    cost_eur_per_tonne=20.0,
                    co2_kg_per_tonne=12.0,
                ),
            ),
            initial_inventory=(
                InventoryEntry(
                    node_id="TERM-CAR", sku_id="PP-HOMO-25", quantity_t=30.0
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
            disruptions=(
                DisruptionWindow(
                    disruption_id="DISR-INC-F1-01",
                    start_bucket=0,
                    end_bucket=2,
                    capacity_loss_pct=100.0,
                    disrupted_node_ids=("TERM-CAR",),
                ),
            ),
        )
        baseline_plan = solve_single(problem, anchor="MIN_COST")
        assert baseline_plan is not None
        assert baseline_plan.metrics.cliff_penalty_eur == pytest.approx(64_000.0)

        sensitivity = analyze_sensitivity(problem, baseline_plan)
        fm_eval = _fm_wave_eval(node_id="HUB-VAL", wave_height_m=3.8, hours=6)
        assert fm_eval.eligible is True
        assert fm_eval.telemetry_sha256 is not None

        result = run_waiver_arbitrage(
            problem=problem,
            baseline_plan=baseline_plan,
            sensitivity=sensitivity,
            force_majeure_evaluations=(fm_eval,),
            conn=conn,
        )
        assert result.baseline_status == "FEASIBLE"
        assert len(result.unlock_moves) == 1

        move = result.unlock_moves[0]
        assert move.move_type == "INVOKE_FORCE_MAJEURE"
        assert move.pdf_id == "CTR-IBERPLAST-2026-ADD"
        assert move.clause_id == "11.3"
        assert move.page_number == 5
        assert move.fee_eur == 0.0
        assert move.gross_savings_eur == pytest.approx(64_000.0, abs=0.05)
        assert move.net_roi_eur == pytest.approx(64_000.0, abs=0.05)
        assert move.roi_ratio is None
        assert move.telemetry_sha256 == fm_eval.telemetry_sha256
        assert move.verified is True
        assert move.exposure_basis == "solver_feasible_delta"
        assert all(0.0 <= coord <= 1.0 for coord in move.bbox_json)
        assert "3.5 m" in move.verbatim_quote

        # LangGraph state wrapper must round-trip JSON-serializable payloads.
        state_out = waiver_arbitrage_node(
            {
                "solver_problem": problem.model_dump(mode="json"),
                "baseline_plan": baseline_plan.model_dump(mode="json"),
                "sensitivity_report": sensitivity.model_dump(mode="json"),
                "force_majeure_evaluations": [fm_eval.model_dump(mode="json")],
            },
            conn=conn,
        )
        assert len(state_out["unlock_moves"]) == 1
        assert state_out["unlock_moves"][0]["net_roi_eur"] == pytest.approx(
            64_000.0, abs=0.05
        )
    finally:
        conn.rollback()
        conn.close()


def test_s2_rail_waiver_clause_4_1_proves_118k4_gross_and_28x2_roi(
    tmp_path: Path,
) -> None:
    """S2 retrieves TransIberia Clause 4.1 (4,200 EUR) and proves +118.4k EUR / 28.2x ROI."""
    url = _db_url()
    conn = _ingest_corpus(tmp_path, url)
    try:
        # 30 t demand is below the 60 t rail minimum lot. Without Clause 4.1 waiver,
        # the lane is blocked and the backup truck costs +3,946.6667 EUR/t * 30 t =
        # +118,400 EUR more than rail. Paying the 4,200 EUR waiver fee unlocks rail
        # directly, giving exact net ROI 114,200 EUR (28.2x ROI).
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
        assert baseline_plan.metrics.truck_share_pct == pytest.approx(100.0)

        sensitivity = analyze_sensitivity(problem, baseline_plan)
        assert "rail_min_lot" in sensitivity.top_by_category

        result = run_waiver_arbitrage(
            problem=problem,
            baseline_plan=baseline_plan,
            sensitivity=sensitivity,
            conn=conn,
        )
        assert result.baseline_status == "FEASIBLE"
        assert len(result.unlock_moves) == 1

        move = result.unlock_moves[0]
        assert move.move_type == "APPLY_WAIVER"
        assert move.pdf_id == "CTR-TRANSIBERIA"
        assert move.clause_id == "4.1"
        assert move.page_number == 3
        assert move.fee_eur == pytest.approx(4200.0)
        assert move.gross_savings_eur == pytest.approx(118_400.0, abs=0.05)
        assert move.net_roi_eur == pytest.approx(114_200.0, abs=0.05)
        assert move.roi_ratio == pytest.approx(118_400.0 / 4200.0, abs=0.01)
        assert round(move.roi_ratio or 0.0, 1) == 28.2
        assert move.waiver.waived_rail_edge_ids == ("EDGE-TERM-TAR-IBERPLAST-RAIL",)
        assert move.verified is True
        assert "4,200 EUR" in move.verbatim_quote
        assert all(0.0 <= coord <= 1.0 for coord in move.bbox_json)
    finally:
        conn.rollback()
        conn.close()


def test_s2_real_network_honestly_rejects_negative_roi_rail_waiver(
    tmp_path: Path,
) -> None:
    """On raw S2 (zero cliff/SLA), Clause 4.1 stays selected yet rejected on net ROI."""
    url = _db_url()
    conn = _ingest_corpus(tmp_path, url)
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
        )
        # rail_min_lot must survive the top-3 bottleneck budget (D17).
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


def test_s4_infeasible_iis_triggers_spot_charter_rescue_clause_9_2(
    tmp_path: Path,
) -> None:
    """Real full-network S4 IIS queries Clause 9.2 and rescues with both bans intact."""
    url = _db_url()
    conn = _ingest_corpus(tmp_path, url, include_spot=True)
    try:
        problem = _problem_from_scenario("S4")
        assert solve_single(problem, anchor="MIN_COST") is None

        sensitivity = analyze_sensitivity(problem, None)
        assert sensitivity.status == "INFEASIBLE"
        assert sensitivity.iis is not None
        assert sensitivity.iis.constraint_ids == (
            "DISR-INC-F5-01",
            "OP-BAN-NODE-TERM-PUE",
        )

        result = run_waiver_arbitrage(
            problem=problem,
            baseline_plan=None,
            sensitivity=sensitivity,
            conn=conn,
        )
        assert result.baseline_status == "INFEASIBLE"
        assert result.re_solve_count >= 1
        assert len(result.unlock_moves) == 1

        move = result.unlock_moves[0]
        assert move.move_type == "SPOT_CHARTER"
        assert move.pdf_id == "CTR-TRANSIBERIA-SPOT"
        assert move.clause_id == "9.2"
        assert move.fee_eur == pytest.approx(6800.0)
        assert move.rescues_infeasible is True
        assert move.counterfactual_status == "OPTIMAL"
        assert move.exposure_basis == "iis_vip_cliff_sla_exposure"
        assert move.unmet_avoided_tonnes == pytest.approx(
            sum(sensitivity.iis.shortfall_by_sku_t.values()), abs=0.01
        )
        assert move.net_roi_eur > 0.0
        assert move.verified is True
        assert move.source_bottleneck_ids == (
            "DISR-INC-F5-01",
            "OP-BAN-NODE-TERM-PUE",
        )
        # Operator bans remain strictly enforced; spot supply enters an open terminal.
        assert move.waiver.lifted_constraint_ids == ()
        target_terminals = set(move.waiver.extra_terminal_supply_t)
        assert target_terminals.isdisjoint({"TERM-HUE", "TERM-PUE"})
        assert "EUR 6,800.00" in move.verbatim_quote
        assert all(0.0 <= coord <= 1.0 for coord in move.bbox_json)
    finally:
        conn.rollback()
        conn.close()


def test_s5_ineligible_force_majeure_blocked_without_unlock(tmp_path: Path) -> None:
    """S5 sub-threshold wave (3.02 m <= 3.5 m) blocks Force Majeure UnlockMove."""
    url = _db_url()
    conn = _ingest_corpus(tmp_path, url)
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
