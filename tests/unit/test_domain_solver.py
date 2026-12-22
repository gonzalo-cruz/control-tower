"""Concise invariant & S1-S5 contract tests for the pure multi-period MILP (F2-02)."""

from __future__ import annotations

import json
import subprocess
import sys
from collections import defaultdict

import pytest

from control_tower.domain.models import (
    DemandEntry,
    DisruptionWindow,
    DomainEdge,
    DomainNode,
    DomainSku,
    InventoryEntry,
    OperatorConstraint,
    SolutionPlan,
    SolverProblem,
    WaiverRelaxation,
)
from control_tower.domain.solver import (
    compute_active_corridor_scope,
    compute_edge_bucket_capacity,
    solve_pareto_frontier,
    solve_single,
)
from control_tower.evals.metrics import percentile
from control_tower.synthetic.generator import IncidentSpec, generate_dataset
from control_tower.synthetic.network import NETWORK

_TOL = 1e-2


def _problem_from_scenario(
    scenario_code: str,
    *,
    waivers: tuple[WaiverRelaxation, ...] = (),
    max_solve_time_ms: int = 1200,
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
                constraint_id=constraint.constraint_id,
                kind=constraint.kind,
                target_id=constraint.target_id,
                nl_text=constraint.nl_text,
            )
            for constraint in incident.operator_constraints
        ),
        waivers=waivers,
        max_solve_time_ms=max_solve_time_ms,
    )
    return incident, problem


def _assert_plan_invariants(problem: SolverProblem, plan: SolutionPlan) -> None:
    edge_by_id = {e.edge_id: e for e in problem.edges}
    node_by_id = {n.node_id: n for n in problem.nodes}
    incompat = {
        tuple(sorted((sku.sku_id, other)))
        for sku in problem.skus
        for other in sku.incompatible_sku_ids
    }
    waived_all_rail = any(w.waive_rail_min_lots for w in problem.waivers)
    waived_edges = {eid for w in problem.waivers for eid in w.waived_rail_edge_ids}
    lifted = {cid for w in problem.waivers for cid in w.lifted_constraint_ids}
    banned_nodes = frozenset(
        c.target_id
        for c in problem.operator_constraints
        if c.kind == "ban_node" and c.constraint_id not in lifted
    )
    banned_edges = frozenset(
        c.target_id
        for c in problem.operator_constraints
        if c.kind == "ban_edge" and c.constraint_id not in lifted
    )
    banned_modes = frozenset(
        c.target_id
        for c in problem.operator_constraints
        if c.kind == "ban_mode" and c.constraint_id not in lifted
    )

    by_edge_bucket: dict[tuple[str, int], dict[str, float]] = defaultdict(
        lambda: defaultdict(float)
    )
    inflow: dict[tuple[str, str, int], float] = defaultdict(float)
    outflow: dict[tuple[str, str, int], float] = defaultdict(float)

    for flow in plan.flows:
        by_edge_bucket[(flow.edge_id, flow.bucket_index)][flow.sku_id] += flow.tonnes
        outflow[(flow.source_node_id, flow.sku_id, flow.bucket_index)] += flow.tonnes
        inflow[(flow.target_node_id, flow.sku_id, flow.arrival_bucket)] += flow.tonnes

    # Capacity, rail min-lots, and ADR Class 3 segregation.
    for (eid, bucket), sku_totals in by_edge_bucket.items():
        edge = edge_by_id[eid]
        total = sum(sku_totals.values())
        cap = compute_edge_bucket_capacity(
            edge,
            bucket,
            problem,
            banned_nodes=banned_nodes,
            banned_edges=banned_edges,
            banned_modes=banned_modes,
        )
        assert total <= cap + _TOL, f"Capacity breach on {(eid, bucket)}: {total}>{cap}"
        if (
            edge.mode == "RAIL"
            and edge.min_lot_tonnes is not None
            and problem.enforce_rail_min_lots
            and not waived_all_rail
            and eid not in waived_edges
            and total > _TOL
        ):
            assert total + _TOL >= edge.min_lot_tonnes, (
                f"RAIL min-lot breach on {(eid, bucket)}: {total}<{edge.min_lot_tonnes}"
            )
        if problem.enforce_adr_segregation:
            for sku_a, sku_b in incompat:
                assert not (
                    sku_totals.get(sku_a, 0.0) > _TOL
                    and sku_totals.get(sku_b, 0.0) > _TOL
                ), f"ADR Class 3 co-load on {(eid, bucket)}: {sku_a}+{sku_b}"

    # Temporal inventory conservation across terminals & hubs.
    init_stock: dict[tuple[str, str], float] = defaultdict(float)
    for entry in problem.initial_inventory:
        init_stock[(entry.node_id, entry.sku_id)] += entry.quantity_t
    for waiver in problem.waivers:
        for nid, sku_map in waiver.extra_terminal_supply_t.items():
            for sid, tonnes in sku_map.items():
                init_stock[(nid, sid)] += tonnes
    ending_map = {
        (pt.node_id, pt.sku_id, pt.bucket_index): pt.ending_tonnes
        for pt in plan.inventory_trajectory
    }
    for node in problem.nodes:
        if node.node_type == "customer":
            continue
        for sku in problem.skus:
            prev = init_stock.get((node.node_id, sku.sku_id), 0.0)
            for t in range(problem.bucket_count):
                expected = (
                    prev
                    + inflow.get((node.node_id, sku.sku_id, t), 0.0)
                    - outflow.get((node.node_id, sku.sku_id, t), 0.0)
                )
                actual = ending_map.get((node.node_id, sku.sku_id, t), 0.0)
                assert actual >= -_TOL
                assert abs(actual - expected) <= 5e-2, (
                    f"Balance mismatch {(node.node_id, sku.sku_id, t)}: "
                    f"{actual} vs {expected}"
                )
                prev = actual

    # Total delivered matches total customer demand when final backlog is disallowed.
    if not problem.allow_final_backlog:
        total_demand = sum(d.quantity_t for d in problem.demands)
        assert abs(plan.metrics.total_delivered_tonnes - total_demand) <= 5e-2
        assert plan.metrics.unmet_final_tonnes <= _TOL
        for flow in plan.flows:
            assert node_by_id[flow.source_node_id].node_type != "customer"


@pytest.mark.parametrize("scenario_code", ["S1", "S2", "S3", "S5"])
def test_feasible_headline_scenarios_satisfy_milp_invariants_and_pareto(
    scenario_code: str,
) -> None:
    """S1, S2, S3, S5 produce OPTIMAL non-dominated 3-axis Pareto frontiers."""
    _inc, problem = _problem_from_scenario(scenario_code)
    result = solve_pareto_frontier(problem)

    assert result.status == "OPTIMAL"
    assert result.solver_backend == "SCIP+GLOP"
    assert len(result.plans) >= 4
    assert set(result.anchors) == {"MIN_COST", "MIN_DELAY", "PROTECT_VIP", "MIN_CARBON"}
    plan_ids = {p.plan_id for p in result.plans}
    assert set(result.anchors.values()) <= plan_ids
    # 2-layer GLOP+SCIP MPModelProto sweep over the 18-20 hub Iberian Digital Twin.
    assert result.total_solve_time_ms < 2000.0

    min_delay_plan = next(
        p for p in result.plans if p.plan_id == result.anchors["MIN_DELAY"]
    )
    max_solve_ms = 300.0
    assert min_delay_plan.solve_time_ms < max_solve_ms

    for plan in result.plans:
        _assert_plan_invariants(problem, plan)
        assert plan.metrics.total_cost_eur > 0.0
        assert plan.metrics.scope3_tco2e > 0.0

    if scenario_code == "S2":
        # Open-Meteo / strike closes SEA lanes completely on S2.
        assert all(p.metrics.sea_share_pct == 0.0 for p in result.plans)

    # Strict non-dominance across the 3-axis Pareto frontier.
    for i, a in enumerate(result.plans):
        ad = a.metrics.total_delay_hours + a.metrics.weighted_transit_hours
        for j, b in enumerate(result.plans):
            if i == j:
                continue
            bd = b.metrics.total_delay_hours + b.metrics.weighted_transit_hours
            dominates = (
                a.metrics.total_cost_eur <= b.metrics.total_cost_eur + 1e-4
                and ad <= bd + 1e-4
                and a.metrics.scope3_tco2e <= b.metrics.scope3_tco2e + 1e-4
                and (
                    a.metrics.total_cost_eur < b.metrics.total_cost_eur - 1e-4
                    or ad < bd - 1e-4
                    or a.metrics.scope3_tco2e < b.metrics.scope3_tco2e - 1e-4
                )
            )
            assert not dominates, f"{a.plan_id} unexpectedly dominates {b.plan_id}"


def test_s4_is_honestly_infeasible_under_150ms_and_rescued_by_waiver() -> None:
    """S4 returns INFEASIBLE fast with SKU shortfalls, minimal IIS & waiver rescue."""
    _inc, problem = _problem_from_scenario("S4")
    result = solve_pareto_frontier(problem)

    assert result.status == "INFEASIBLE"
    assert result.plans == ()
    assert result.total_solve_time_ms < 150.0
    assert result.infeasible_reason is not None
    assert set(result.shortfall_by_sku_t) == {
        "ADD-LUB-40",
        "HDPE-BLOW-10",
        "PP-HOMO-25",
        "SOLV-IND-90",
    }
    assert all(gap > 0.0 for gap in result.shortfall_by_sku_t.values())

    # Lifting only OP-BAN-MODE-RAIL remains INFEASIBLE (minimal IIS = HUE + PUE).
    _inc_r, rail_lifted = _problem_from_scenario(
        "S4",
        waivers=(
            WaiverRelaxation(
                waiver_id="LIFT-RAIL-ONLY",
                lifted_constraint_ids=("OP-BAN-MODE-RAIL",),
            ),
        ),
    )
    assert solve_pareto_frontier(rail_lifted).status == "INFEASIBLE"

    # Lifting OP-BAN-NODE-TERM-PUE rescues S4.
    rescue_waiver = WaiverRelaxation(
        waiver_id="RESCUE-LIFT-PUE",
        fee_eur=6800.0,
        lifted_constraint_ids=("OP-BAN-NODE-TERM-PUE",),
    )
    _inc2, rescued_problem = _problem_from_scenario(
        "S4", waivers=(rescue_waiver,), max_solve_time_ms=1000
    )
    rescued = solve_single(rescued_problem, anchor="MIN_COST")
    assert rescued is not None
    assert rescued.metrics.waiver_fee_eur == 6800.0
    _assert_plan_invariants(rescued_problem, rescued)

    # Emergency spot-charter extra supply rescues S4 while both bans remain active.
    spot_charter = WaiverRelaxation(
        waiver_id="UNLOCK-INC-F5-01-SPOT_CHARTER",
        fee_eur=6800.0,
        extra_terminal_supply_t={
            "TERM-CAR": {k: v + 1.0 for k, v in result.shortfall_by_sku_t.items()}
        },
    )
    _inc3, spot_problem = _problem_from_scenario(
        "S4", waivers=(spot_charter,), max_solve_time_ms=1000
    )
    spot_plan = solve_single(spot_problem, anchor="MIN_COST")
    assert spot_plan is not None
    assert spot_plan.metrics.waiver_fee_eur == 6800.0
    _assert_plan_invariants(spot_problem, spot_plan)


def test_vip_furnace_restart_cliff_is_step_function_and_waivable() -> None:
    """Stoppage cliff fires strictly at >= threshold consecutive stockout buckets."""
    nodes = (
        DomainNode(node_id="TERM-A", node_type="terminal"),
        DomainNode(node_id="HUB-A", node_type="hub"),
        DomainNode(
            node_id="CUST-VIP",
            node_type="customer",
            tier="VIP",
            sla_penalty_eur_per_hour=1000.0,
            stoppage_cliff_eur=85_000.0,
            stoppage_threshold_hours=24,  # 4 consecutive 6 h buckets
            served_sku_ids=("PP-HOMO-25",),
        ),
    )
    skus = (DomainSku(sku_id="PP-HOMO-25", food_grade=True),)
    edges = (
        DomainEdge(
            edge_id="E-TH",
            source_node_id="TERM-A",
            target_node_id="HUB-A",
            mode="TRUCK",
            distance_km=100.0,
            transit_hours=2.0,
            capacity_t_per_day=400.0,
            cost_eur_per_tonne=20.0,
            co2_kg_per_tonne=10.0,
        ),
        DomainEdge(
            edge_id="E-HC",
            source_node_id="HUB-A",
            target_node_id="CUST-VIP",
            mode="TRUCK",
            distance_km=20.0,
            transit_hours=1.0,
            capacity_t_per_day=400.0,
            cost_eur_per_tonne=10.0,
            co2_kg_per_tonne=2.0,
        ),
    )
    inventory = (
        InventoryEntry(node_id="TERM-A", sku_id="PP-HOMO-25", quantity_t=100.0),
    )
    demands = (
        DemandEntry(
            customer_id="CUST-VIP", sku_id="PP-HOMO-25", bucket_index=0, quantity_t=10.0
        ),
    )

    def _run(
        outage_end_bucket: int, waivers: tuple[WaiverRelaxation, ...] = ()
    ) -> SolutionPlan:
        prob = SolverProblem(
            incident_id=f"CLIFF-{outage_end_bucket}",
            horizon_hours=48,
            bucket_hours=6,
            nodes=nodes,
            skus=skus,
            edges=edges,
            initial_inventory=inventory,
            demands=demands,
            disruptions=(
                DisruptionWindow(
                    disruption_id="OUTAGE",
                    start_bucket=0,
                    end_bucket=outage_end_bucket,
                    capacity_loss_pct=100.0,
                    disrupted_node_ids=("TERM-A",),
                ),
            ),
            waivers=waivers,
        )
        plan = solve_single(prob, anchor="MIN_COST")
        assert plan is not None
        _assert_plan_invariants(prob, plan)
        return plan

    # Backlog in buckets 0, 1, 2 (18 h < 24 h) -> no cliff.
    below = _run(3)
    assert below.metrics.vip_cliffs_triggered == ()
    assert below.metrics.cliff_penalty_eur == 0.0

    # Backlog in buckets 0, 1, 2, 3 (24 h == threshold) -> cliff fires!
    at_threshold = _run(4)
    assert at_threshold.metrics.vip_cliffs_triggered == ("CUST-VIP",)
    assert at_threshold.metrics.cliff_penalty_eur == 85_000.0

    # Force Majeure waiver eliminates cliff & SLA penalty.
    fm_waived = _run(
        4,
        waivers=(
            WaiverRelaxation(
                waiver_id="FM-11.3",
                fee_eur=0.0,
                sla_penalty_discount_pct=100.0,
                cliff_waived_customer_ids=("CUST-VIP",),
            ),
        ),
    )
    assert fm_waived.metrics.vip_cliffs_triggered == ()
    assert fm_waived.metrics.cliff_penalty_eur == 0.0
    assert fm_waived.metrics.sla_penalty_eur == 0.0


def test_adr_segregation_and_rail_min_lot_waiver_economics() -> None:
    """ADR Class 3 forbids co-loading; paid rail waiver unlocks sub-60t rail lots."""
    nodes = (
        DomainNode(node_id="T1", node_type="terminal"),
        DomainNode(
            node_id="C1",
            node_type="customer",
            tier="STANDARD",
            sla_penalty_eur_per_hour=100.0,
            served_sku_ids=("PP-HOMO-25", "SOLV-IND-90"),
        ),
    )
    skus = (
        DomainSku(
            sku_id="PP-HOMO-25", food_grade=True, incompatible_sku_ids=("SOLV-IND-90",)
        ),
        DomainSku(
            sku_id="SOLV-IND-90",
            hazardous=True,
            adr_class=3,
            incompatible_sku_ids=("PP-HOMO-25",),
        ),
    )
    single_edge = (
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
    )
    adr_problem = SolverProblem(
        incident_id="ADR-BLOCK",
        horizon_hours=6,
        bucket_hours=6,
        nodes=nodes,
        skus=skus,
        edges=single_edge,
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
    assert solve_single(adr_problem) is None
    relaxed = solve_single(
        adr_problem.model_copy(update={"enforce_adr_segregation": False})
    )
    assert relaxed is not None

    # Rail min-lot waiver unlocks cheaper 30t rail shipment (net positive savings).
    rail_edges = (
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
    )
    rail_problem = SolverProblem(
        incident_id="RAIL-WAIVER",
        horizon_hours=6,
        bucket_hours=6,
        nodes=(
            nodes[0],
            DomainNode(
                node_id="C1",
                node_type="customer",
                tier="STANDARD",
                served_sku_ids=("PP-HOMO-25",),
            ),
        ),
        skus=(DomainSku(sku_id="PP-HOMO-25", food_grade=True),),
        edges=rail_edges,
        initial_inventory=(
            InventoryEntry(node_id="T1", sku_id="PP-HOMO-25", quantity_t=50.0),
        ),
        demands=(
            DemandEntry(
                customer_id="C1", sku_id="PP-HOMO-25", bucket_index=0, quantity_t=30.0
            ),
        ),
    )
    locked = solve_single(rail_problem)
    assert locked is not None
    assert locked.metrics.rail_share_pct == 0.0
    assert locked.metrics.total_cost_eur == pytest.approx(3600.0)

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
    unlocked = solve_single(waived_problem)
    assert unlocked is not None
    assert unlocked.metrics.rail_share_pct == 100.0
    # 30t * 30 EUR/t + 500 EUR waiver fee = 1,400 EUR (< 3,600 EUR locked).
    assert unlocked.metrics.total_cost_eur == pytest.approx(1400.0)


def test_telemetry_enrichment_miteco_redata_and_marine_closure() -> None:
    """MITECO fuel, REData grid carbon, and Open-Meteo marine gates are causal."""
    truck_low = DomainEdge(
        edge_id="E-T",
        source_node_id="A",
        target_node_id="B",
        mode="TRUCK",
        distance_km=400.0,
        transit_hours=4.0,
        capacity_t_per_day=400.0,
        cost_eur_per_tonne=70.0,
        co2_kg_per_tonne=42.0,
        fuel_price_eur_per_l=1.45,
    )
    truck_high = truck_low.model_copy(update={"fuel_price_eur_per_l": 1.95})
    assert (
        truck_high.effective_cost_eur_per_tonne()
        > truck_low.effective_cost_eur_per_tonne()
    )

    rail_green = DomainEdge(
        edge_id="E-R",
        source_node_id="A",
        target_node_id="B",
        mode="RAIL",
        distance_km=400.0,
        transit_hours=6.0,
        capacity_t_per_day=800.0,
        cost_eur_per_tonne=35.0,
        co2_kg_per_tonne=12.0,
        min_lot_tonnes=60.0,
        grid_carbon_gco2_kwh=100.0,
    )
    rail_dirty = rail_green.model_copy(update={"grid_carbon_gco2_kwh": 300.0})
    assert rail_green.effective_co2_kg_per_tonne() == pytest.approx(8.0)
    assert rail_dirty.effective_co2_kg_per_tonne() == pytest.approx(24.0)

    sea_calm = DomainEdge(
        edge_id="E-S",
        source_node_id="A",
        target_node_id="B",
        mode="SEA",
        distance_km=300.0,
        transit_hours=12.0,
        capacity_t_per_day=1200.0,
        cost_eur_per_tonne=25.0,
        co2_kg_per_tonne=5.0,
        wave_height_m=1.2,
    )
    sea_storm = sea_calm.model_copy(update={"wave_height_m": 3.8})
    prob = SolverProblem(
        incident_id="WEATHER",
        nodes=(
            DomainNode(node_id="A", node_type="terminal"),
            DomainNode(node_id="B", node_type="hub"),
        ),
        skus=(DomainSku(sku_id="PP-HOMO-25"),),
        edges=(sea_calm,),
        initial_inventory=(),
        demands=(),
    )
    assert compute_edge_bucket_capacity(sea_calm, 0, prob) == pytest.approx(300.0)
    assert compute_edge_bucket_capacity(sea_storm, 0, prob) == 0.0


def test_active_corridor_scope_and_warm_start_preserve_optimal_milp() -> None:
    """Active-corridor scoping prunes deadhead lanes; warm start keeps the optimum."""
    _incident, problem = _problem_from_scenario("S1")
    scope = compute_active_corridor_scope(problem)
    demanded_skus = {demand.sku_id for demand in problem.demands}
    scoped_pairs = sum(len(scope.edges_for(sku_id)) for sku_id in demanded_skus)
    assert scoped_pairs > 0
    assert scoped_pairs < len(problem.edges) * len(demanded_skus)
    assert scope.edge_ids <= {edge.edge_id for edge in problem.edges}

    base = solve_single(problem, anchor="MIN_COST")
    assert base is not None
    _assert_plan_invariants(problem, base)

    fork_problem = problem.model_copy(
        update={
            "operator_constraints": (
                *problem.operator_constraints,
                OperatorConstraint(
                    constraint_id="OP-BAN-MODE-RAIL",
                    kind="ban_mode",
                    target_id="RAIL",
                    nl_text="No uses ferrocarril",
                ),
            )
        }
    )
    cold = solve_single(fork_problem, anchor="MIN_COST")
    warm = solve_single(fork_problem, anchor="MIN_COST", warm_start=base)
    assert cold is not None and warm is not None
    _assert_plan_invariants(fork_problem, warm)
    assert warm.metrics.total_cost_eur == pytest.approx(
        cold.metrics.total_cost_eur, abs=0.05
    )
    assert warm.metrics.total_delay_hours == pytest.approx(
        cold.metrics.total_delay_hours, abs=0.05
    )


def test_warm_start_fork_p95_under_300ms_benchmark() -> None:
    """CI benchmark: warm-start + active-corridor forks keep p95 under 300 ms."""
    script = """
import gc
import json
import time

from control_tower.domain.models import WaiverRelaxation
from control_tower.domain.solver import solve_pareto_frontier
from control_tower.evals.runner import build_incident_problem
from control_tower.synthetic.generator import generate_dataset
from control_tower.synthetic.network import NETWORK

assert 18 <= len(NETWORK.terminals) + len(NETWORK.hubs) <= 20
dataset = generate_dataset(seed=202701)
latencies = []
gc.collect()
gc.disable()
try:
  for scenario_code in ("S1", "S2", "S3", "S5"):
    incident = next(
        item for item in dataset.incidents if item.scenario_code == scenario_code
    )
    problem = build_incident_problem(dataset, incident).model_copy(
        update={"max_solve_time_ms": 900}
    )
    base_frontier = solve_pareto_frontier(problem)
    assert base_frontier.plans
    for index in range(5):
        fork_problem = problem.model_copy(
            update={
                "incident_id": f"BENCH-{scenario_code}-{index}",
                "waivers": (
                    *problem.waivers,
                    WaiverRelaxation(
                        waiver_id=f"BENCH-{scenario_code}-W{index}",
                        fee_eur=25.0 + 10.0 * index,
                    ),
                ),
            }
        )
        started = time.perf_counter()
        result = solve_pareto_frontier(
            fork_problem,
            warm_starts=base_frontier.plans,
        )
        latencies.append((time.perf_counter() - started) * 1000.0)
        assert result.status in {"OPTIMAL", "FEASIBLE"}
        assert result.plans
finally:
  gc.enable()
print(json.dumps({"latencies_ms": latencies}))
"""
    completed = subprocess.run(
        [sys.executable, "-c", script],
        check=True,
        capture_output=True,
        text=True,
        timeout=180,
    )
    latencies_ms = json.loads(completed.stdout)["latencies_ms"]
    assert len(latencies_ms) == 20
    p95_ms = percentile(latencies_ms, 95.0)
    assert p95_ms < 300.0, (
        f"warm-start fork p95={p95_ms:.1f} ms exceeds 300 ms; "
        f"samples={sorted(round(v, 1) for v in latencies_ms)}"
    )


@pytest.mark.parametrize("scenario_code", ["S1", "S2", "S3", "S5"])
def test_corridor_scope_matches_unscoped_optimum(scenario_code: str) -> None:
    """Rail min-lot padding stays in scope so scoped solves match v1 costs."""
    _incident, problem = _problem_from_scenario(scenario_code)
    scope = compute_active_corridor_scope(problem)
    railway_min_lot_edges = {
        edge.edge_id
        for edge in problem.edges
        if edge.mode == "RAIL"
        and edge.min_lot_tonnes
        and any(
            compute_edge_bucket_capacity(edge, bucket, problem) > 0.0
            for bucket in range(problem.bucket_count)
        )
    }
    for sku_id in {demand.sku_id for demand in problem.demands}:
        assert railway_min_lot_edges <= scope.edges_for(sku_id)
    for anchor in ("MIN_COST", "MIN_DELAY", "PROTECT_VIP", "MIN_CARBON"):
        scoped = solve_single(problem, anchor=anchor, apply_corridor_scope=True)
        unscoped = solve_single(problem, anchor=anchor, apply_corridor_scope=False)
        assert scoped is not None and unscoped is not None
        _assert_plan_invariants(problem, scoped)
        assert scoped.metrics.total_cost_eur == pytest.approx(
            unscoped.metrics.total_cost_eur, abs=0.05
        )
        assert scoped.metrics.total_delay_hours == pytest.approx(
            unscoped.metrics.total_delay_hours, abs=0.05
        )
        assert scoped.metrics.scope3_tco2e == pytest.approx(
            unscoped.metrics.scope3_tco2e, abs=0.01
        )
