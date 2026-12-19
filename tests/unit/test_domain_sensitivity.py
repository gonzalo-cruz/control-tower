"""Contract tests for pure dual shadow prices & IIS extractor (F2-08)."""

from __future__ import annotations

import pytest

import control_tower.domain.sensitivity as sensitivity_mod
from control_tower.domain.models import (
    DemandEntry,
    DisruptionWindow,
    DomainEdge,
    DomainNode,
    DomainSku,
    InventoryEntry,
    OperatorConstraint,
    ParetoFrontierResult,
    SolverProblem,
    SolverStatus,
    WaiverRelaxation,
)
from control_tower.domain.sensitivity import (
    analyze_sensitivity,
    extract_iis,
    extract_shadow_prices,
)
from control_tower.domain.solver import solve_pareto_frontier, solve_single
from control_tower.synthetic.generator import IncidentSpec, generate_dataset
from control_tower.synthetic.network import NETWORK


def _problem_from_scenario(
    scenario_code: str,
    *,
    waivers: tuple[WaiverRelaxation, ...] = (),
) -> tuple[IncidentSpec, SolverProblem]:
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
        waivers=waivers,
        max_solve_time_ms=1200,
    )
    return incident, problem


def test_s1_shadow_prices_rank_disruption_and_supply_bottlenecks() -> None:
    """S1 extracts verified positive shadow prices and causal supply savings."""
    _inc, problem = _problem_from_scenario("S1")
    plan = solve_single(problem, anchor="MIN_COST")
    assert plan is not None

    report = extract_shadow_prices(problem, plan)
    assert report.status == "FEASIBLE"
    assert report.plan_id == plan.plan_id
    assert report.lp_objective_eur is not None
    # Weak duality / exactness: restricted LP never exceeds the incumbent plan.
    assert report.lp_objective_eur <= plan.metrics.total_cost_eur + 1e-2
    assert report.analysis_time_ms >= 0.0
    assert report.iis is None
    assert len(report.binding_bottlenecks) >= 5

    prices = [b.shadow_price_eur_per_unit for b in report.binding_bottlenecks]
    assert prices == sorted(prices, reverse=True)
    assert all(p > 0.0 for p in prices)

    disruption_hits = report.top_by_category.get("disruption", ())
    assert disruption_hits, "Expected TERM-CAR disruption closures in bottlenecks"
    assert all(
        b.source_constraint_id == f"DISR-{problem.incident_id}" for b in disruption_hits
    )
    assert all(b.raw_dual_value < 0.0 for b in disruption_hits)

    # Injecting +10t at the top supply bottleneck strictly lowers LP cost.
    top_supply = next(
        b
        for b in report.binding_bottlenecks
        if b.category in {"hub_supply", "terminal_supply"}
        and b.node_id is not None
        and b.sku_id is not None
    )
    assert top_supply.node_id is not None
    assert top_supply.sku_id is not None
    boosted = problem.model_copy(
        update={
            "waivers": (
                WaiverRelaxation(
                    waiver_id="PROBE-EXTRA-STOCK",
                    extra_terminal_supply_t={
                        top_supply.node_id: {top_supply.sku_id: 10.0}
                    },
                ),
            )
        }
    )
    boosted_plan = solve_single(boosted, anchor="MIN_COST")
    assert boosted_plan is not None
    boosted_report = extract_shadow_prices(boosted, boosted_plan)
    assert boosted_report.lp_objective_eur is not None
    assert boosted_report.lp_objective_eur < report.lp_objective_eur - 1.0


def test_s2_shadow_prices_expose_strike_rail_and_adr_deterministically() -> None:
    """S2 ranks TERM-TAR disruption, rail min-lot & ADR bottlenecks deterministically."""
    _inc, problem = _problem_from_scenario("S2")
    plan = solve_single(problem, anchor="MIN_COST")
    assert plan is not None

    first = extract_shadow_prices(problem, plan, top_k=30)
    second = extract_shadow_prices(problem, plan, top_k=30)
    assert first.status == "FEASIBLE"
    assert first.analysis_time_ms >= 0.0
    assert first.binding_bottlenecks == second.binding_bottlenecks

    disruptions = first.top_by_category.get("disruption", ())
    assert disruptions, "Expected TERM-TAR / SEA disruption closures on S2"
    assert any(b.edge_id is not None and "TERM-TAR" in b.edge_id for b in disruptions)
    assert "rail_min_lot" in first.top_by_category
    assert all(
        b.mode == "RAIL" and b.shadow_price_eur_per_unit > 0.0
        for b in first.top_by_category["rail_min_lot"]
    )
    # Verify ADR Class 3 segregation surfaces SOLV-IND-90 lockouts on S2.
    adr_hits = first.top_by_category.get("adr_segregation", ())
    assert adr_hits
    assert any(b.sku_id == "SOLV-IND-90" for b in adr_hits)


def test_s4_extracts_exact_minimal_iis_and_elastic_shortfall_parity() -> None:
    """S4 returns exact minimal IIS (HUE + PUE, dropping RAIL) & SKU shortfalls."""
    _inc, problem = _problem_from_scenario("S4")
    pareto = solve_pareto_frontier(problem)
    assert pareto.status == "INFEASIBLE"

    report = analyze_sensitivity(problem, None)
    assert report.status == "INFEASIBLE"
    assert report.analysis_time_ms >= 0.0
    iis = report.iis
    assert iis is not None

    # Minimal IIS drops redundant OP-BAN-MODE-RAIL.
    assert iis.constraint_ids == (f"DISR-{problem.incident_id}", "OP-BAN-NODE-TERM-PUE")
    assert iis.relaxation_candidates == iis.constraint_ids
    assert iis.constraint_kinds == {
        f"DISR-{problem.incident_id}": "disruption",
        "OP-BAN-NODE-TERM-PUE": "ban_node",
    }

    # Exact shortfall parity against solver.py and internal bucket consistency.
    assert iis.shortfall_by_sku_t == pareto.shortfall_by_sku_t
    assert iis.total_shortfall_tonnes == pytest.approx(
        sum(pareto.shortfall_by_sku_t.values()), abs=0.05
    )
    for sku_id, total in iis.shortfall_by_sku_t.items():
        buckets = iis.shortfall_by_sku_bucket[sku_id]
        assert all(lbl.startswith("T+") and lbl.endswith("h") for lbl in buckets)
        assert sum(buckets.values()) == pytest.approx(total, abs=0.01)

    # Irreducibility: lifting OP-BAN-MODE-RAIL alone stays INFEASIBLE, while
    # lifting OP-BAN-NODE-TERM-PUE (an IIS member) restores feasibility.
    rail_lifted = problem.model_copy(
        update={
            "waivers": (
                WaiverRelaxation(
                    waiver_id="LIFT-RAIL",
                    lifted_constraint_ids=("OP-BAN-MODE-RAIL",),
                ),
            )
        }
    )
    assert extract_iis(rail_lifted) is not None

    pue_lifted = problem.model_copy(
        update={
            "waivers": (
                WaiverRelaxation(
                    waiver_id="LIFT-PUE",
                    lifted_constraint_ids=("OP-BAN-NODE-TERM-PUE",),
                ),
            )
        }
    )
    assert extract_iis(pue_lifted) is None


def test_extract_iis_none_on_feasible_and_detects_adr_only_conflict() -> None:
    """Feasible S1 yields no IIS; pure ADR co-load conflict isolates ADR-SEGREGATION."""
    _inc, s1 = _problem_from_scenario("S1")
    assert extract_iis(s1) is None

    adr_problem = SolverProblem(
        incident_id="ADR-ONLY",
        horizon_hours=6,
        bucket_hours=6,
        nodes=(
            DomainNode(node_id="T1", node_type="terminal"),
            DomainNode(
                node_id="C1",
                node_type="customer",
                tier="STANDARD",
                served_sku_ids=("PP-HOMO-25", "SOLV-IND-90"),
            ),
        ),
        skus=(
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
        ),
        edges=(
            DomainEdge(
                edge_id="E-TRUCK",
                source_node_id="T1",
                target_node_id="C1",
                mode="TRUCK",
                distance_km=150.0,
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
                customer_id="C1", sku_id="PP-HOMO-25", bucket_index=0, quantity_t=10.0
            ),
            DemandEntry(
                customer_id="C1", sku_id="SOLV-IND-90", bucket_index=0, quantity_t=10.0
            ),
        ),
    )
    iis = extract_iis(adr_problem)
    assert iis is not None
    assert iis.constraint_ids == ("ADR-SEGREGATION",)
    assert iis.constraint_kinds == {"ADR-SEGREGATION": "adr_segregation"}
    assert iis.total_shortfall_tonnes == 0.0
    assert (
        extract_iis(adr_problem.model_copy(update={"enforce_adr_segregation": False}))
        is None
    )


def test_exact_rail_min_lot_shadow_price_matches_mode_spread() -> None:
    """Locked 60t rail lane on 30t demand has exact 90 EUR/t shadow price."""
    problem = SolverProblem(
        incident_id="EXACT-DUAL",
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
                customer_id="C1", sku_id="PP-HOMO-25", bucket_index=0, quantity_t=30.0
            ),
        ),
    )
    locked = solve_single(problem)
    assert locked is not None
    report = extract_shadow_prices(problem, locked)
    rail_hits = report.top_by_category["rail_min_lot"]
    assert len(rail_hits) == 1
    assert rail_hits[0].edge_id == "E-RAIL"
    assert rail_hits[0].shadow_price_eur_per_unit == pytest.approx(90.0, abs=1e-2)
    assert rail_hits[0].raw_dual_value == pytest.approx(-90.0, abs=1e-2)

    waived = problem.model_copy(
        update={
            "waivers": (
                WaiverRelaxation(
                    waiver_id="W-4.1", fee_eur=500.0, waive_rail_min_lots=True
                ),
            )
        }
    )
    unlocked = solve_single(waived)
    assert unlocked is not None
    unlocked_report = extract_shadow_prices(waived, unlocked)
    assert "rail_min_lot" not in unlocked_report.top_by_category


def test_backlog_feasible_data_only_shortfall_and_timeout_guard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Guardrail: allow_final_backlog stays FEASIBLE; data shortfall & TIMEOUT sound."""
    base = SolverProblem(
        incident_id="SHORTFALL-BASE",
        horizon_hours=12,
        bucket_hours=6,
        nodes=(
            DomainNode(node_id="T1", node_type="terminal"),
            DomainNode(
                node_id="C1",
                node_type="customer",
                tier="STANDARD",
                sla_penalty_eur_per_hour=100.0,
                served_sku_ids=("PP-HOMO-25",),
            ),
        ),
        skus=(DomainSku(sku_id="PP-HOMO-25", food_grade=True),),
        edges=(
            DomainEdge(
                edge_id="E1",
                source_node_id="T1",
                target_node_id="C1",
                mode="TRUCK",
                distance_km=50.0,
                transit_hours=1.0,
                capacity_t_per_day=400.0,
                cost_eur_per_tonne=10.0,
                co2_kg_per_tonne=5.0,
            ),
        ),
        initial_inventory=(
            InventoryEntry(node_id="T1", sku_id="PP-HOMO-25", quantity_t=5.0),
        ),
        demands=(
            DemandEntry(
                customer_id="C1", sku_id="PP-HOMO-25", bucket_index=0, quantity_t=10.0
            ),
        ),
    )

    # F1: backlog absorbs unmet demand -> FEASIBLE (never INFEASIBLE / empty IIS).
    with_backlog = base.model_copy(update={"allow_final_backlog": True})
    assert solve_single(with_backlog) is not None
    assert extract_iis(with_backlog) is None
    backlog_report = analyze_sensitivity(with_backlog, None)
    assert backlog_report.status == "FEASIBLE"
    assert backlog_report.iis is None

    # F3: data-only shortfall with no disruptions/bans gives non-vacuous message.
    data_iis = extract_iis(base)
    assert data_iis is not None
    assert data_iis.constraint_ids == ()
    assert data_iis.relaxation_candidates == ()
    assert data_iis.total_shortfall_tonnes == pytest.approx(5.0)
    assert "Structural supply/capacity shortfall" in data_iis.explanation
    assert "Lifting any single constraint" not in data_iis.explanation

    # F2: TIMEOUT on a combinatorial relaxation probe keeps candidate conservatively.
    adr_problem = SolverProblem(
        incident_id="TIMEOUT-GUARD",
        horizon_hours=6,
        bucket_hours=6,
        nodes=(
            DomainNode(node_id="T1", node_type="terminal"),
            DomainNode(
                node_id="C1",
                node_type="customer",
                tier="STANDARD",
                served_sku_ids=("PP-HOMO-25", "SOLV-IND-90"),
            ),
        ),
        skus=(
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
        ),
        edges=(
            DomainEdge(
                edge_id="E-TRUCK",
                source_node_id="T1",
                target_node_id="C1",
                mode="TRUCK",
                distance_km=150.0,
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
                customer_id="C1", sku_id="PP-HOMO-25", bucket_index=0, quantity_t=10.0
            ),
            DemandEntry(
                customer_id="C1", sku_id="SOLV-IND-90", bucket_index=0, quantity_t=10.0
            ),
        ),
    )
    calls = 0

    def _fake_frontier(
        prob: SolverProblem, *, max_points: int = 7
    ) -> ParetoFrontierResult:
        nonlocal calls
        calls += 1
        # First call proves initial INFEASIBLE; subsequent trial probes time out.
        st: SolverStatus = "INFEASIBLE" if calls == 1 else "TIMEOUT"
        return ParetoFrontierResult(
            incident_id=prob.incident_id,
            status=st,
            total_solve_time_ms=1.0,
        )

    monkeypatch.setattr(sensitivity_mod, "solve_pareto_frontier", _fake_frontier)
    guarded = extract_iis(adr_problem)
    assert guarded is not None
    assert "ADR-SEGREGATION" in guarded.constraint_ids
    assert "timed out" in guarded.explanation

    # Initial TIMEOUT must not fabricate an IIS.
    calls = 1
    assert extract_iis(adr_problem) is None
