"""Hard invariant tests for Force Majeure evaluator and independent verifier."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from control_tower.domain.force_majeure import (
    DgtIncidentTelemetry,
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
    EdgeFlowPoint,
    InventoryEntry,
    OperatorConstraint,
    ParetoFrontierResult,
    SolverProblem,
    WaiverRelaxation,
)
from control_tower.domain.solver import solve_pareto_frontier, solve_single
from control_tower.domain.verifier import (
    CitationClaim,
    ClauseEvidence,
    WaiverRoiClaim,
    verify_citation,
    verify_pareto_frontier,
    verify_plan,
    verify_unlock_move,
)
from control_tower.synthetic.generator import generate_dataset
from control_tower.synthetic.network import NETWORK
from control_tower.synthetic.pdf_factory import (
    ClauseCitation,
    build_contract_corpus,
)


def _problem_from_scenario(
    scenario_code: str,
) -> tuple[SolverProblem, str]:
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
        InventoryEntry(
            node_id=row.node_id,
            sku_id=row.sku_id,
            quantity_t=row.quantity_t,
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
    problem = SolverProblem(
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
        max_solve_time_ms=1200,
    )
    return problem, incident.scenario_code or ""


@pytest.fixture(scope="module")
def s1_solution() -> tuple[SolverProblem, ParetoFrontierResult]:
    problem, _ = _problem_from_scenario("S1")
    result = solve_pareto_frontier(problem)
    assert result.status == "OPTIMAL"
    return problem, result


@pytest.fixture(scope="module")
def contract_citations(
    tmp_path_factory: pytest.TempPathFactory,
) -> dict[str, tuple[CitationClaim, ClauseEvidence]]:
    output_dir: Path = tmp_path_factory.mktemp("force_majeure_contracts")
    manifest = build_contract_corpus(output_dir)
    result: dict[str, tuple[CitationClaim, ClauseEvidence]] = {}
    for pdf_id, clause_id in (
        ("CTR-IBERPLAST-2026-ADD", "11.3"),
        ("CTR-TRANSIBERIA", "4.1"),
    ):
        clause = manifest.pdf(pdf_id).clause(clause_id)
        citation: ClauseCitation = ClauseCitation(
            pdf_id=pdf_id,
            doc_type=manifest.pdf(pdf_id).doc_type,
            entity_id=manifest.pdf(pdf_id).entity_id,
            clause_id=clause.clause_id,
            page_number=clause.page_number,
            bbox_json=clause.bbox_json,
            verbatim_quote=clause.verbatim_quote,
        )
        claim = CitationClaim(
            pdf_id=citation.pdf_id,
            doc_type=citation.doc_type,
            entity_id=citation.entity_id,
            clause_id=citation.clause_id,
            page_number=citation.page_number,
            bbox_json=citation.bbox_json,
            verbatim_quote=citation.verbatim_quote,
        )
        evidence = ClauseEvidence(
            pdf_id=pdf_id,
            doc_type=citation.doc_type,
            entity_id=citation.entity_id,
            clause_id=citation.clause_id,
            page_number=citation.page_number,
            bbox_json=clause.bbox_json,
            page_text=clause.content,
            bbox_text=clause.verbatim_quote,
        )
        result[f"{pdf_id}:{clause_id}"] = (claim, evidence)
    return result


def test_force_majeure_thresholds_notice_window_and_dgt_signals() -> None:
    base = datetime(2026, 12, 19, 0, 0, tzinfo=UTC)
    waves = tuple(
        OpenMeteoTelemetrySample(
            node_id="HUB-VAL",
            metric="wave_height_m",
            value=3.8 + 0.05 * index,
            observed_at=base + timedelta(hours=index),
        )
        for index in range(6)
    )
    notice = ForceMajeureNotice(
        affected_node_id="HUB-VAL",
        notice_submitted_at=base + timedelta(hours=6),
    )
    eligible = evaluate_force_majeure(open_meteo_samples=waves, notice=notice)
    assert eligible.eligible
    assert eligible.trigger_kind == "open_meteo_wave"
    assert eligible.notice_timely
    assert eligible.run_duration_hours == pytest.approx(6.0)
    assert eligible.notice_deadline_at == base + timedelta(hours=12)
    assert eligible.telemetry_sha256 is not None
    assert len(eligible.telemetry_sha256) == 64

    at_deadline = evaluate_force_majeure(
        open_meteo_samples=waves,
        notice=notice.model_copy(
            update={"notice_submitted_at": base + timedelta(hours=12)}
        ),
    )
    assert at_deadline.eligible

    expired = evaluate_force_majeure(
        open_meteo_samples=waves,
        notice=notice.model_copy(
            update={"notice_submitted_at": base + timedelta(hours=12, seconds=1)}
        ),
    )
    assert not expired.eligible
    assert "notice_window_expired" in expired.blocking_reasons

    missing_notice = evaluate_force_majeure(open_meteo_samples=waves)
    assert not missing_notice.eligible
    assert "notice_missing" in missing_notice.blocking_reasons

    short_wave = evaluate_force_majeure(open_meteo_samples=waves[:5], notice=notice)
    assert not short_wave.eligible
    assert "duration_below_threshold" in short_wave.blocking_reasons

    flat_threshold = tuple(sample.model_copy(update={"value": 3.5}) for sample in waves)
    below_threshold = evaluate_force_majeure(
        open_meteo_samples=flat_threshold, notice=notice
    )
    assert not below_threshold.eligible
    assert "threshold_not_met" in below_threshold.blocking_reasons

    gust = (
        OpenMeteoTelemetrySample(
            feed="open_meteo_weather",
            node_id="HUB-VAL",
            metric="wind_gusts_kmh",
            value=95.0,
            observed_at=base,
        ),
    )
    gust_eval = evaluate_force_majeure(open_meteo_samples=gust, notice=notice)
    assert gust_eval.eligible
    assert gust_eval.trigger_kind == "open_meteo_wind"

    digest = "a" * 64
    dgt_closure = DgtIncidentTelemetry(
        incident_id="DGT-1",
        node_id="HUB-VAL",
        corridor_id="AP-7",
        alert_level="NEGRO",
        is_closure=True,
        force_majeure_eligible=True,
        observed_at=base + timedelta(hours=1),
        started_at=base,
        telemetry_sha256=digest,
    )
    dgt_eval = evaluate_force_majeure(
        dgt_incidents=(dgt_closure,),
        notice=notice.model_copy(
            update={"notice_submitted_at": base + timedelta(hours=2)}
        ),
    )
    assert dgt_eval.eligible
    assert dgt_eval.trigger_kind == "dgt_closure"
    assert dgt_eval.telemetry_sha256 == digest

    blocked_dgt = dgt_closure.model_copy(
        update={"alert_level": "NARANJA", "force_majeure_eligible": False}
    )
    dgt_blocked = evaluate_force_majeure(dgt_incidents=(blocked_dgt,), notice=notice)
    assert not dgt_blocked.eligible
    assert "dgt_not_force_majeure" in dgt_blocked.blocking_reasons


def test_valid_solver_plans_pass_verifier_and_infeasible_is_honest(
    s1_solution: tuple[SolverProblem, ParetoFrontierResult],
) -> None:
    problem, result = s1_solution
    report = verify_pareto_frontier(problem, result)
    assert report.valid, report.issues
    assert report.checked_flows > 0
    assert report.checked_inventory_points > 0
    per_plan = verify_plan(problem, result.plans[0])
    assert per_plan.valid, per_plan.issues
    assert per_plan.recomputed_metrics["scope3_tco2e"] > 0.0
    assert per_plan.recomputed_metrics["total_cost_eur"] > 0.0

    mismatched = result.model_copy(update={"incident_id": "OTHER-INCIDENT"})
    mismatch_report = verify_pareto_frontier(problem, mismatched)
    assert any(issue.code == "incident_id_mismatch" for issue in mismatch_report.issues)

    cliff_problem = SolverProblem(
        incident_id="COUPLED-VIP-CLIFF",
        nodes=(
            DomainNode(node_id="T1", node_type="terminal"),
            DomainNode(
                node_id="C1",
                node_type="customer",
                tier="VIP",
                sla_penalty_eur_per_hour=1000.0,
                stoppage_cliff_eur=85_000.0,
                stoppage_threshold_hours=24,
                served_sku_ids=("PP-HOMO-25",),
            ),
        ),
        skus=(DomainSku(sku_id="PP-HOMO-25", food_grade=True),),
        edges=(
            DomainEdge(
                edge_id="E-TC",
                source_node_id="T1",
                target_node_id="C1",
                mode="TRUCK",
                distance_km=100.0,
                transit_hours=2.0,
                capacity_t_per_day=400.0,
                cost_eur_per_tonne=20.0,
                co2_kg_per_tonne=10.0,
            ),
        ),
        initial_inventory=(),
        demands=(
            DemandEntry(
                customer_id="C1",
                sku_id="PP-HOMO-25",
                bucket_index=0,
                quantity_t=10.0,
            ),
        ),
        allow_final_backlog=True,
    )
    cliff_plan = solve_single(cliff_problem)
    assert cliff_plan is not None
    cliff_report = verify_plan(cliff_problem, cliff_plan)
    assert cliff_report.valid, cliff_report.issues
    assert cliff_plan.metrics.vip_cliffs_triggered == ("C1",)
    assert cliff_plan.metrics.cliff_penalty_eur == pytest.approx(85_000.0)
    assert cliff_plan.metrics.unmet_final_tonnes == pytest.approx(10.0)

    hallucinated = result.model_copy(
        update={"status": "INFEASIBLE", "plans": result.plans[:1], "anchors": {}}
    )
    bad_infeasible = verify_pareto_frontier(problem, hallucinated)
    assert not bad_infeasible.valid
    assert any(
        issue.code == "infeasible_result_has_plans" for issue in bad_infeasible.issues
    )
    clean_infeasible = result.model_copy(
        update={"status": "INFEASIBLE", "plans": (), "anchors": {}}
    )
    assert verify_pareto_frontier(problem, clean_infeasible).valid


def test_verifier_blocks_physical_capacity_conservation_scope3_and_bans(
    s1_solution: tuple[SolverProblem, ParetoFrontierResult],
) -> None:
    problem, result = s1_solution
    plan = result.plans[0]

    overflow_flow = plan.flows[0].model_copy(update={"tonnes": 1_000_000.0})
    capacity_bad = plan.model_copy(update={"flows": (overflow_flow, *plan.flows[1:])})
    capacity_codes = {issue.code for issue in verify_plan(problem, capacity_bad).issues}
    assert "capacity_exceeded" in capacity_codes

    late_arrival_flow = plan.flows[0].model_copy(
        update={"arrival_bucket": problem.bucket_count}
    )
    post_horizon = plan.model_copy(update={"flows": (*plan.flows, late_arrival_flow)})
    post_horizon_codes = {
        issue.code for issue in verify_plan(problem, post_horizon).issues
    }
    assert "flow_arrival_out_of_horizon" in post_horizon_codes

    node_by_id = {node.node_id: node for node in problem.nodes}
    unordered_edge = None
    unordered_sku_id = None
    for edge in problem.edges:
        target = node_by_id[edge.target_node_id]
        if target.node_type != "customer":
            continue
        demanded = {
            demand.sku_id
            for demand in problem.demands
            if demand.customer_id == edge.target_node_id
        }
        missing = [sku.sku_id for sku in problem.skus if sku.sku_id not in demanded]
        if missing:
            unordered_edge = edge
            unordered_sku_id = missing[0]
            break
    assert unordered_edge is not None
    assert unordered_sku_id is not None
    unordered_flow = EdgeFlowPoint(
        edge_id=unordered_edge.edge_id,
        source_node_id=unordered_edge.source_node_id,
        target_node_id=unordered_edge.target_node_id,
        mode=unordered_edge.mode,
        sku_id=unordered_sku_id,
        bucket_index=0,
        arrival_bucket=unordered_edge.transit_buckets(problem.bucket_hours),
        tonnes=5.0,
        cost_eur=5.0 * unordered_edge.effective_cost_eur_per_tonne(),
        co2_t=5.0 * unordered_edge.effective_co2_t_per_tonne(),
    )
    unordered = plan.model_copy(update={"flows": (*plan.flows, unordered_flow)})
    unordered_codes = {issue.code for issue in verify_plan(problem, unordered).issues}
    assert "flow_sku_not_demanded" in unordered_codes

    point = plan.inventory_trajectory[0]
    shifted_point = point.model_copy(update={"ending_tonnes": point.ending_tonnes + 25})
    conservation_bad = plan.model_copy(
        update={
            "inventory_trajectory": (
                shifted_point,
                *plan.inventory_trajectory[1:],
            )
        }
    )
    conservation_codes = {
        issue.code for issue in verify_plan(problem, conservation_bad).issues
    }
    assert "inventory_conservation_violation" in conservation_codes

    metrics_bad = plan.model_copy(
        update={
            "metrics": plan.metrics.model_copy(
                update={"scope3_tco2e": plan.metrics.scope3_tco2e + 10.0}
            )
        }
    )
    scope3_codes = {issue.code for issue in verify_plan(problem, metrics_bad).issues}
    assert "metric_scope3_tco2e_mismatch" in scope3_codes

    assert any(flow.mode == "TRUCK" for flow in plan.flows)
    banned_problem = problem.model_copy(
        update={
            "operator_constraints": (
                *problem.operator_constraints,
                OperatorConstraint(
                    constraint_id="OP-TEST-BAN-TRUCK",
                    kind="ban_mode",
                    target_id="TRUCK",
                ),
            )
        }
    )
    banned_codes = {issue.code for issue in verify_plan(banned_problem, plan).issues}
    assert "banned_mode_used" in banned_codes


def test_verifier_blocks_adr_coload_and_rail_min_lot_violations() -> None:
    adr_nodes = (
        DomainNode(node_id="T1", node_type="terminal"),
        DomainNode(
            node_id="C1",
            node_type="customer",
            tier="STANDARD",
            served_sku_ids=("PP-HOMO-25", "SOLV-IND-90"),
        ),
    )
    adr_skus = (
        DomainSku(
            sku_id="PP-HOMO-25",
            food_grade=True,
            incompatible_sku_ids=("SOLV-IND-90",),
        ),
        DomainSku(
            sku_id="SOLV-IND-90",
            hazardous=True,
            adr_class=3,
            incompatible_sku_ids=("PP-HOMO-25",),
        ),
    )
    adr_problem = SolverProblem(
        incident_id="ADR-STRICT",
        horizon_hours=6,
        bucket_hours=6,
        nodes=adr_nodes,
        skus=adr_skus,
        edges=(
            DomainEdge(
                edge_id="E-TRUCK",
                source_node_id="T1",
                target_node_id="C1",
                mode="TRUCK",
                distance_km=200.0,
                transit_hours=2.0,
                capacity_t_per_day=400.0,
                cost_eur_per_tonne=100.0,
                co2_kg_per_tonne=20.0,
            ),
        ),
        initial_inventory=(
            InventoryEntry(node_id="T1", sku_id="PP-HOMO-25", quantity_t=20.0),
            InventoryEntry(node_id="T1", sku_id="SOLV-IND-90", quantity_t=20.0),
        ),
        demands=(
            DemandEntry(
                customer_id="C1",
                sku_id="PP-HOMO-25",
                bucket_index=0,
                quantity_t=10.0,
            ),
            DemandEntry(
                customer_id="C1",
                sku_id="SOLV-IND-90",
                bucket_index=0,
                quantity_t=10.0,
            ),
        ),
    )
    assert solve_single(adr_problem) is None
    relaxed_adr = solve_single(
        adr_problem.model_copy(update={"enforce_adr_segregation": False})
    )
    assert relaxed_adr is not None
    adr_codes = {issue.code for issue in verify_plan(adr_problem, relaxed_adr).issues}
    assert "adr_segregation_violation" in adr_codes

    rail_problem = SolverProblem(
        incident_id="RAIL-MINLOT-STRICT",
        horizon_hours=6,
        bucket_hours=6,
        nodes=(
            DomainNode(node_id="T1", node_type="terminal"),
            DomainNode(
                node_id="C1",
                node_type="customer",
                tier="STANDARD",
                served_sku_ids=("PP-HOMO-25",),
            ),
        ),
        skus=(DomainSku(sku_id="PP-HOMO-25", food_grade=True),),
        edges=(
            DomainEdge(
                edge_id="E-RAIL",
                source_node_id="T1",
                target_node_id="C1",
                mode="RAIL",
                distance_km=300.0,
                transit_hours=4.0,
                capacity_t_per_day=800.0,
                cost_eur_per_tonne=30.0,
                co2_kg_per_tonne=6.0,
                min_lot_tonnes=60.0,
            ),
            DomainEdge(
                edge_id="E-TRUCK",
                source_node_id="T1",
                target_node_id="C1",
                mode="TRUCK",
                distance_km=300.0,
                transit_hours=3.0,
                capacity_t_per_day=800.0,
                cost_eur_per_tonne=120.0,
                co2_kg_per_tonne=30.0,
            ),
        ),
        initial_inventory=(
            InventoryEntry(node_id="T1", sku_id="PP-HOMO-25", quantity_t=50.0),
        ),
        demands=(
            DemandEntry(
                customer_id="C1",
                sku_id="PP-HOMO-25",
                bucket_index=0,
                quantity_t=30.0,
            ),
        ),
    )
    relaxed_rail = solve_single(
        rail_problem.model_copy(update={"enforce_rail_min_lots": False})
    )
    assert relaxed_rail is not None
    rail_codes = {
        issue.code for issue in verify_plan(rail_problem, relaxed_rail).issues
    }
    assert "rail_min_lot_violation" in rail_codes


def test_verifier_blocks_invalid_bbox_and_non_verbatim_citations(
    contract_citations: dict[str, tuple[CitationClaim, ClauseEvidence]],
) -> None:
    claim, evidence = contract_citations["CTR-IBERPLAST-2026-ADD:11.3"]
    valid = verify_citation(claim, evidence)
    assert valid.valid, valid.issues

    bad_bbox = verify_citation(
        claim.model_copy(update={"bbox_json": (0.8, 0.2, 0.1, 0.6)}), evidence
    )
    assert not bad_bbox.valid
    assert any(issue.code == "citation_bbox_invalid" for issue in bad_bbox.issues)

    outside_bbox = verify_citation(
        claim.model_copy(update={"bbox_json": (0.9, 0.2, 1.2, 0.6)}), evidence
    )
    assert any(issue.code == "citation_bbox_invalid" for issue in outside_bbox.issues)

    wrong_quote = verify_citation(
        claim.model_copy(
            update={"verbatim_quote": claim.verbatim_quote.replace("3.5 m", "3.0 m")}
        ),
        evidence,
    )
    assert not wrong_quote.valid
    assert any(
        issue.code == "citation_quote_not_verbatim" for issue in wrong_quote.issues
    )

    wrong_page = verify_citation(
        claim.model_copy(update={"page_number": claim.page_number + 1}), evidence
    )
    assert any(issue.code == "citation_page_mismatch" for issue in wrong_page.issues)

    wrong_bbox_text = verify_citation(
        claim,
        evidence.model_copy(update={"bbox_text": "unrelated clause text"}),
    )
    assert any(
        issue.code == "citation_bbox_text_mismatch" for issue in wrong_bbox_text.issues
    )


def test_verifier_proves_waiver_roi_and_gates_force_majeure_and_citations(
    contract_citations: dict[str, tuple[CitationClaim, ClauseEvidence]],
) -> None:
    rail_problem = SolverProblem(
        incident_id="RAIL-WAIVER-ROI",
        horizon_hours=6,
        bucket_hours=6,
        nodes=(
            DomainNode(node_id="T1", node_type="terminal"),
            DomainNode(
                node_id="C1",
                node_type="customer",
                tier="STANDARD",
                served_sku_ids=("PP-HOMO-25",),
            ),
        ),
        skus=(DomainSku(sku_id="PP-HOMO-25", food_grade=True),),
        edges=(
            DomainEdge(
                edge_id="E-RAIL",
                source_node_id="T1",
                target_node_id="C1",
                mode="RAIL",
                distance_km=300.0,
                transit_hours=4.0,
                capacity_t_per_day=800.0,
                cost_eur_per_tonne=30.0,
                co2_kg_per_tonne=6.0,
                min_lot_tonnes=60.0,
            ),
            DomainEdge(
                edge_id="E-TRUCK",
                source_node_id="T1",
                target_node_id="C1",
                mode="TRUCK",
                distance_km=300.0,
                transit_hours=3.0,
                capacity_t_per_day=800.0,
                cost_eur_per_tonne=120.0,
                co2_kg_per_tonne=30.0,
            ),
        ),
        initial_inventory=(
            InventoryEntry(node_id="T1", sku_id="PP-HOMO-25", quantity_t=50.0),
        ),
        demands=(
            DemandEntry(
                customer_id="C1",
                sku_id="PP-HOMO-25",
                bucket_index=0,
                quantity_t=30.0,
            ),
        ),
    )
    baseline_plan = solve_single(rail_problem)
    assert baseline_plan is not None
    waived_problem = rail_problem.model_copy(
        update={
            "waivers": (
                WaiverRelaxation(
                    waiver_id="W-4.1",
                    fee_eur=500.0,
                    waive_rail_min_lots=True,
                ),
            )
        }
    )
    counterfactual_plan = solve_single(waived_problem)
    assert counterfactual_plan is not None
    assert baseline_plan.metrics.total_cost_eur == pytest.approx(3600.0)
    assert counterfactual_plan.metrics.total_cost_eur == pytest.approx(1400.0)

    citation_claim, clause_evidence = contract_citations["CTR-TRANSIBERIA:4.1"]
    claim = WaiverRoiClaim(
        unlock_id="S2-UNLOCK-RAIL-WAIVER-4.1",
        move_type="APPLY_WAIVER",
        fee_eur=500.0,
        gross_savings_eur=2700.0,
        net_roi_eur=2200.0,
        roi_ratio=5.4,
        citation=citation_claim,
    )
    valid = verify_unlock_move(
        baseline_problem=rail_problem,
        baseline_plan=baseline_plan,
        counterfactual_problem=waived_problem,
        counterfactual_plan=counterfactual_plan,
        claim=claim,
        clause_evidence=clause_evidence,
    )
    assert valid.valid, valid.issues
    assert valid.recomputed_metrics["gross_savings_eur"] == pytest.approx(2700.0)
    assert valid.recomputed_metrics["net_roi_eur"] == pytest.approx(2200.0)

    overstated = verify_unlock_move(
        baseline_problem=rail_problem,
        baseline_plan=baseline_plan,
        counterfactual_problem=waived_problem,
        counterfactual_plan=counterfactual_plan,
        claim=claim.model_copy(update={"net_roi_eur": 9999.0}),
        clause_evidence=clause_evidence,
    )
    assert any(issue.code == "waiver_net_roi_mismatch" for issue in overstated.issues)

    fee_not_charged = verify_unlock_move(
        baseline_problem=rail_problem,
        baseline_plan=baseline_plan,
        counterfactual_problem=waived_problem,
        counterfactual_plan=baseline_plan,
        claim=claim,
        clause_evidence=clause_evidence,
    )
    assert any(
        issue.code == "counterfactual_fee_not_charged"
        for issue in fee_not_charged.issues
    )

    expensive_problem = rail_problem.model_copy(
        update={
            "waivers": (
                WaiverRelaxation(
                    waiver_id="W-4.1-EXPENSIVE",
                    fee_eur=5000.0,
                    waive_rail_min_lots=True,
                ),
            )
        }
    )
    expensive_plan = solve_single(expensive_problem)
    assert expensive_plan is not None
    negative = verify_unlock_move(
        baseline_problem=rail_problem,
        baseline_plan=baseline_plan,
        counterfactual_problem=expensive_problem,
        counterfactual_plan=expensive_plan,
        claim=claim.model_copy(
            update={
                "fee_eur": 5000.0,
                "gross_savings_eur": 2700.0,
                "net_roi_eur": -2300.0,
                "roi_ratio": 0.54,
            }
        ),
        clause_evidence=clause_evidence,
    )
    assert any(issue.code == "waiver_non_positive_roi" for issue in negative.issues)

    invalid_bbox_claim = claim.model_copy(
        update={
            "citation": citation_claim.model_copy(
                update={"bbox_json": (0.1, 0.1, 0.1, 0.5)}
            )
        }
    )
    bbox_blocked = verify_unlock_move(
        baseline_problem=rail_problem,
        baseline_plan=baseline_plan,
        counterfactual_problem=waived_problem,
        counterfactual_plan=counterfactual_plan,
        claim=invalid_bbox_claim,
        clause_evidence=clause_evidence,
    )
    assert any(issue.code == "citation_bbox_invalid" for issue in bbox_blocked.issues)

    base = datetime(2026, 12, 19, 0, 0, tzinfo=UTC)
    ineligible_fm = evaluate_force_majeure(
        open_meteo_samples=(
            OpenMeteoTelemetrySample(
                node_id="HUB-VAL",
                metric="wave_height_m",
                value=2.0,
                observed_at=base,
            ),
        ),
        notice=ForceMajeureNotice(
            affected_node_id="HUB-VAL",
            notice_submitted_at=base,
        ),
    )
    fm_claim = WaiverRoiClaim(
        unlock_id="S1-UNLOCK-FM-11.3",
        move_type="INVOKE_FORCE_MAJEURE",
        fee_eur=0.0,
        gross_savings_eur=2700.0,
        net_roi_eur=2700.0,
        citation=citation_claim,
    )
    fm_blocked = verify_unlock_move(
        baseline_problem=rail_problem,
        baseline_plan=baseline_plan,
        counterfactual_problem=waived_problem,
        counterfactual_plan=baseline_plan,
        claim=fm_claim,
        clause_evidence=clause_evidence,
        force_majeure_evaluation=ineligible_fm,
    )
    assert any(
        issue.code == "force_majeure_not_eligible" for issue in fm_blocked.issues
    )
