"""Pure Time-Expanded Multi-Period MILP & 3-axis Pareto solver (D5, D16, D19).

Formulates the 72 h Iberian disruption problem in 6 h discrete buckets with:

* temporal inventory conservation across terminals and logistics hubs,
* non-linear step-function VIP factory stoppage / furnace-restart cliffs,
* ADR Class 3 hazmat segregation (incompatible SKUs cannot share an edge/bucket),
* binary minimum-lot constraints on ``RAIL`` lanes (relaxable by waiver),
* live Scope 3 ``tCO2e`` accounting (MITECO diesel + REData electric rail),
* 3-axis Pareto frontier (``Cost EUR x Delay h x Scope 3 tCO2e``) anchored by
  ``MIN_COST``, ``MIN_DELAY``, ``PROTECT_VIP``, and ``MIN_CARBON``.

Uses Google OR-Tools ``pywraplp`` (``GLOP`` for fast LP feasibility screening
and ``CBC`` for exact MILP solves) so flow/inventory variables stay continuous,
EUR and tCO2e coefficients remain exact, and downstream dual/IIS sensitivity
extraction in ``domain/sensitivity.py`` reuses the same pure contracts.
"""

from __future__ import annotations

import math
import time
from collections import defaultdict
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from ortools.linear_solver import pywraplp

from .models import (
    CustomerBacklogPoint,
    DomainEdge,
    DomainNode,
    EdgeFlowPoint,
    InventoryPoint,
    ObjectiveWeights,
    ParetoAnchor,
    ParetoFrontierResult,
    PlanMetrics,
    SolutionPlan,
    SolverProblem,
    SolverStatus,
)

SOLVER_BACKEND_NAME = "CBC"
_LP_BACKEND_NAME = "GLOP"
_FLOW_EPS = 1e-6
_DOMINANCE_EPS = 1e-4
_FINAL_BACKLOG_PENALTY_EUR_PER_T = 250_000.0
_MIN_DENOM_EPS = 1e-9
_DEFAULT_RELATIVE_MIP_GAP = 0.01
_SPOT_TIEBREAK_EUR = 0.05

# Four canonical Pareto anchors plus interior trade-off probes (5-7 points).
_ANCHOR_PROFILES: tuple[tuple[ParetoAnchor, ObjectiveWeights], ...] = (
    (
        "MIN_COST",
        ObjectiveWeights(
            cost=1.0,
            delay_eur_per_hour=0.0,
            vip_cliff_multiplier=1.0,
            vip_delay_eur_per_hour=0.0,
            carbon_eur_per_tco2=0.0,
            transit_eur_per_tonne_hour=0.0,
        ),
    ),
    (
        "PROTECT_VIP",
        ObjectiveWeights(
            cost=1.0,
            delay_eur_per_hour=2_000.0,
            vip_cliff_multiplier=20.0,
            vip_delay_eur_per_hour=25_000.0,
            carbon_eur_per_tco2=0.0,
            transit_eur_per_tonne_hour=5.0,
        ),
    ),
    (
        "MIN_DELAY",
        ObjectiveWeights(
            cost=0.05,
            delay_eur_per_hour=50_000.0,
            vip_cliff_multiplier=5.0,
            vip_delay_eur_per_hour=20_000.0,
            carbon_eur_per_tco2=0.0,
            transit_eur_per_tonne_hour=500.0,
        ),
    ),
    (
        "MIN_CARBON",
        ObjectiveWeights(
            cost=0.05,
            delay_eur_per_hour=0.0,
            vip_cliff_multiplier=0.5,
            vip_delay_eur_per_hour=0.0,
            carbon_eur_per_tco2=50_000.0,
            transit_eur_per_tonne_hour=0.0,
        ),
    ),
    (
        "BALANCED",
        ObjectiveWeights(
            cost=1.0,
            delay_eur_per_hour=1_500.0,
            vip_cliff_multiplier=3.0,
            vip_delay_eur_per_hour=3_000.0,
            carbon_eur_per_tco2=1_000.0,
            transit_eur_per_tonne_hour=15.0,
        ),
    ),
    (
        "BALANCED",
        ObjectiveWeights(
            cost=1.0,
            delay_eur_per_hour=500.0,
            vip_cliff_multiplier=2.0,
            vip_delay_eur_per_hour=1_500.0,
            carbon_eur_per_tco2=250.0,
            transit_eur_per_tonne_hour=40.0,
        ),
    ),
    (
        "BALANCED",
        ObjectiveWeights(
            cost=1.0,
            delay_eur_per_hour=500.0,
            vip_cliff_multiplier=2.0,
            vip_delay_eur_per_hour=1_000.0,
            carbon_eur_per_tco2=5_000.0,
            transit_eur_per_tonne_hour=5.0,
        ),
    ),
)


@dataclass(frozen=True)
class _ActiveWaiverState:
    fee_eur: float
    waive_all_rail_min_lots: bool
    waived_rail_edge_ids: frozenset[str]
    lifted_constraint_ids: frozenset[str]
    extra_terminal_supply_t: dict[tuple[str, str], float]
    extra_edge_capacity_pct: float
    sla_discount_factor: float
    cliff_waived_customer_ids: frozenset[str]


@dataclass(frozen=True)
class _ProblemContext:
    problem: SolverProblem
    waiver_state: _ActiveWaiverState
    banned_nodes: frozenset[str]
    banned_edges: frozenset[str]
    banned_modes: frozenset[str]
    node_by_id: dict[str, DomainNode]
    edge_by_id: dict[str, DomainEdge]
    all_sku_ids: tuple[str, ...]
    incompat_pairs: tuple[tuple[str, str], ...]
    stock: dict[tuple[str, str], float]
    sku_total_demand: dict[str, float]
    demand_map: dict[tuple[str, str, int], float]
    customer_demanded_skus: dict[str, tuple[str, ...]]
    customer_total_demand: dict[str, float]
    replen_map: dict[tuple[str, str, int], float]
    edge_cost: dict[str, float]
    edge_co2_t: dict[str, float]
    edge_lag: dict[str, int]
    edge_cap: dict[tuple[str, int], float]
    hub_direct_skus: dict[str, frozenset[str]]


def _aggregate_waivers(problem: SolverProblem) -> _ActiveWaiverState:
    fee = 0.0
    waive_all_rail = False
    waived_rail_edges: set[str] = set()
    lifted_constraints: set[str] = set()
    extra_supply: dict[tuple[str, str], float] = defaultdict(float)
    extra_cap_pct = 0.0
    sla_discount = 0.0
    cliff_waived: set[str] = set()
    for waiver in problem.waivers:
        fee += waiver.fee_eur
        if waiver.waive_rail_min_lots:
            waive_all_rail = True
        waived_rail_edges.update(waiver.waived_rail_edge_ids)
        lifted_constraints.update(waiver.lifted_constraint_ids)
        for node_id, sku_map in waiver.extra_terminal_supply_t.items():
            for sku_id, tonnes in sku_map.items():
                if tonnes > 0.0:
                    extra_supply[(node_id, sku_id)] += tonnes
        extra_cap_pct = max(extra_cap_pct, waiver.extra_edge_capacity_pct)
        sla_discount = max(sla_discount, waiver.sla_penalty_discount_pct)
        cliff_waived.update(waiver.cliff_waived_customer_ids)
    return _ActiveWaiverState(
        fee_eur=fee,
        waive_all_rail_min_lots=waive_all_rail,
        waived_rail_edge_ids=frozenset(waived_rail_edges),
        lifted_constraint_ids=frozenset(lifted_constraints),
        extra_terminal_supply_t=dict(extra_supply),
        extra_edge_capacity_pct=extra_cap_pct,
        sla_discount_factor=max(0.0, 1.0 - sla_discount / 100.0),
        cliff_waived_customer_ids=frozenset(cliff_waived),
    )


def _active_bans(
    problem: SolverProblem,
    waiver_state: _ActiveWaiverState,
) -> tuple[frozenset[str], frozenset[str], frozenset[str]]:
    banned_nodes: set[str] = set()
    banned_edges: set[str] = set()
    banned_modes: set[str] = set()
    for constraint in problem.operator_constraints:
        if constraint.constraint_id in waiver_state.lifted_constraint_ids:
            continue
        if constraint.kind == "ban_node":
            banned_nodes.add(constraint.target_id)
        elif constraint.kind == "ban_edge":
            banned_edges.add(constraint.target_id)
        elif constraint.kind == "ban_mode":
            banned_modes.add(constraint.target_id)
    return frozenset(banned_nodes), frozenset(banned_edges), frozenset(banned_modes)


def compute_edge_bucket_capacity(
    edge: DomainEdge,
    bucket: int,
    problem: SolverProblem,
    *,
    banned_nodes: frozenset[str] = frozenset(),
    banned_edges: frozenset[str] = frozenset(),
    banned_modes: frozenset[str] = frozenset(),
    extra_edge_capacity_pct: float = 0.0,
) -> float:
    """Return effective capacity (tonnes) for ``edge`` during ``bucket``."""
    if (
        edge.source_node_id in banned_nodes
        or edge.target_node_id in banned_nodes
        or edge.edge_id in banned_edges
        or edge.mode in banned_modes
        or edge.is_sea_closed_by_weather()
    ):
        return 0.0
    factor = 1.0
    for disruption in problem.disruptions:
        if not (disruption.start_bucket <= bucket < disruption.end_bucket):
            continue
        hit = (
            edge.source_node_id in disruption.disrupted_node_ids
            or edge.target_node_id in disruption.disrupted_node_ids
            or edge.edge_id in disruption.disrupted_edge_ids
            or edge.mode in disruption.disrupted_modes
        )
        if hit:
            remaining = max(0.0, 1.0 - disruption.capacity_loss_pct / 100.0)
            factor = min(factor, remaining)
    if factor <= 0.0:
        return 0.0
    base_cap = edge.bucket_capacity_tonnes(problem.bucket_hours) * factor
    return base_cap * (1.0 + extra_edge_capacity_pct / 100.0)


def _incompatible_pairs(problem: SolverProblem) -> tuple[tuple[str, str], ...]:
    pairs: set[tuple[str, str]] = set()
    sku_ids = {s.sku_id for s in problem.skus}
    for sku in problem.skus:
        for other in sku.incompatible_sku_ids:
            if other in sku_ids and other != sku.sku_id:
                pair = (
                    (sku.sku_id, other) if sku.sku_id < other else (other, sku.sku_id)
                )
                pairs.add(pair)
    return tuple(sorted(pairs))


def _effective_rail_min_lot(
    edge: DomainEdge,
    problem: SolverProblem,
    waiver_state: _ActiveWaiverState,
) -> float:
    if edge.mode != "RAIL" or not problem.enforce_rail_min_lots:
        return 0.0
    if waiver_state.waive_all_rail_min_lots:
        return 0.0
    if edge.edge_id in waiver_state.waived_rail_edge_ids:
        return 0.0
    return edge.min_lot_tonnes or 0.0


def _build_context(problem: SolverProblem) -> _ProblemContext:
    waiver_state = _aggregate_waivers(problem)
    banned_nodes, banned_edges, banned_modes = _active_bans(problem, waiver_state)
    node_by_id = {n.node_id: n for n in problem.nodes}
    edge_by_id = {e.edge_id: e for e in problem.edges}
    all_sku_ids = tuple(s.sku_id for s in problem.skus)
    incompat_pairs = _incompatible_pairs(problem)

    stock: dict[tuple[str, str], float] = defaultdict(float)
    for entry in problem.initial_inventory:
        stock[(entry.node_id, entry.sku_id)] += entry.quantity_t
    for key, extra in waiver_state.extra_terminal_supply_t.items():
        stock[key] += extra

    demand_map: dict[tuple[str, str, int], float] = defaultdict(float)
    sku_total_demand: dict[str, float] = defaultdict(float)
    cust_sku_sets: dict[str, set[str]] = defaultdict(set)
    cust_total_demand: dict[str, float] = defaultdict(float)
    for dem in problem.demands:
        demand_map[(dem.customer_id, dem.sku_id, dem.bucket_index)] += dem.quantity_t
        sku_total_demand[dem.sku_id] += dem.quantity_t
        cust_sku_sets[dem.customer_id].add(dem.sku_id)
        cust_total_demand[dem.customer_id] += dem.quantity_t
    customer_demanded_skus = {
        cid: tuple(sorted(skus)) for cid, skus in cust_sku_sets.items()
    }

    replen_map: dict[tuple[str, str, int], float] = defaultdict(float)
    for rep in problem.replenishments:
        replen_map[(rep.node_id, rep.sku_id, rep.bucket_index)] += rep.quantity_t

    edge_cost = {e.edge_id: e.effective_cost_eur_per_tonne() for e in problem.edges}
    edge_co2_t = {e.edge_id: e.effective_co2_t_per_tonne() for e in problem.edges}
    edge_lag = {
        e.edge_id: e.transit_buckets(problem.bucket_hours) for e in problem.edges
    }
    edge_cap = {
        (e.edge_id, t): compute_edge_bucket_capacity(
            e,
            t,
            problem,
            banned_nodes=banned_nodes,
            banned_edges=banned_edges,
            banned_modes=banned_modes,
            extra_edge_capacity_pct=waiver_state.extra_edge_capacity_pct,
        )
        for e in problem.edges
        for t in range(problem.bucket_count)
    }

    hub_direct_sets: dict[str, set[str]] = defaultdict(set)
    for edge in problem.edges:
        target = node_by_id[edge.target_node_id]
        if target.node_type == "customer":
            hub_direct_sets[edge.source_node_id].update(
                cust_sku_sets.get(target.node_id, ())
            )
    hub_direct_skus = {hid: frozenset(skus) for hid, skus in hub_direct_sets.items()}

    return _ProblemContext(
        problem=problem,
        waiver_state=waiver_state,
        banned_nodes=banned_nodes,
        banned_edges=banned_edges,
        banned_modes=banned_modes,
        node_by_id=node_by_id,
        edge_by_id=edge_by_id,
        all_sku_ids=all_sku_ids,
        incompat_pairs=incompat_pairs,
        stock=dict(stock),
        sku_total_demand=dict(sku_total_demand),
        demand_map=dict(demand_map),
        customer_demanded_skus=customer_demanded_skus,
        customer_total_demand=dict(cust_total_demand),
        replen_map=dict(replen_map),
        edge_cost=edge_cost,
        edge_co2_t=edge_co2_t,
        edge_lag=edge_lag,
        edge_cap=edge_cap,
        hub_direct_skus=hub_direct_skus,
    )


def _allowed_skus_for_edge(
    edge: DomainEdge,
    ctx: _ProblemContext,
    *,
    prune_hub_direct: bool,
) -> tuple[str, ...]:
    target = ctx.node_by_id[edge.target_node_id]
    if target.node_type == "customer":
        demanded = ctx.customer_demanded_skus.get(target.node_id, ())
        if demanded:
            return demanded
        if target.served_sku_ids:
            return tuple(s for s in target.served_sku_ids if s in ctx.all_sku_ids)
    elif prune_hub_direct and target.node_type == "hub":
        direct = ctx.hub_direct_skus.get(target.node_id, frozenset())
        return tuple(s for s in ctx.all_sku_ids if s in direct)
    return tuple(s for s in ctx.all_sku_ids if ctx.sku_total_demand.get(s, 0.0) > 0.0)


def _check_quick_supply_feasibility(ctx: _ProblemContext) -> str | None:
    """Fast necessary-condition check returning a crisp INFEASIBLE explanation."""
    problem = ctx.problem
    if problem.allow_final_backlog:
        return None
    bucket_count = problem.bucket_count
    active_term_ids = {
        edge.source_node_id
        for edge in problem.edges
        if ctx.node_by_id[edge.source_node_id].node_type == "terminal"
        and any(ctx.edge_cap[(edge.edge_id, t)] > 0.0 for t in range(bucket_count))
    }

    replen_by_sku: dict[str, float] = defaultdict(float)
    for rep in problem.replenishments:
        if rep.node_id in ctx.banned_nodes:
            continue
        node_type = ctx.node_by_id[rep.node_id].node_type
        if rep.node_id in active_term_ids or node_type == "hub":
            replen_by_sku[rep.sku_id] += rep.quantity_t

    shortfalls: list[str] = []
    for sku_id, required in sorted(ctx.sku_total_demand.items()):
        available = replen_by_sku.get(sku_id, 0.0)
        for node in problem.nodes:
            if (node.node_type == "hub" and node.node_id not in ctx.banned_nodes) or (
                node.node_type == "terminal" and node.node_id in active_term_ids
            ):
                available += ctx.stock.get((node.node_id, sku_id), 0.0)
        if available + _FLOW_EPS < required:
            shortfalls.append(f"{sku_id}: -{required - available:.2f}t")
    if shortfalls:
        return (
            "Insufficient reachable supply across planning horizon ("
            + ", ".join(shortfalls)
            + ")"
        )
    return None


@dataclass
class _BuiltModel:
    solver: pywraplp.Solver
    ctx: _ProblemContext
    zero_delay_mode: bool
    x_vars: dict[tuple[str, str, int], pywraplp.Variable]
    inv_vars: dict[tuple[str, str, int], pywraplp.Variable]
    backlog_vars: dict[tuple[str, str, int], pywraplp.Variable]
    u_late_vars: dict[tuple[str, int], pywraplp.Variable]
    cliff_vars: dict[str, pywraplp.Variable]
    y_rail_vars: dict[tuple[str, int], pywraplp.Variable]
    carbon_excess_var: pywraplp.Variable | None


def _build_model(
    ctx: _ProblemContext,
    *,
    backend: str,
    zero_delay_mode: bool,
    enforce_binaries: bool,
    prune_hub_direct: bool,
    time_limit_ms: int,
) -> _BuiltModel:
    solver = pywraplp.Solver.CreateSolver(backend)
    if solver is None:
        raise RuntimeError(f"OR-Tools solver backend {backend!r} unavailable")
    solver.SetTimeLimit(max(10, time_limit_ms))
    solver.SuppressOutput()

    problem = ctx.problem
    bucket_count = problem.bucket_count
    bucket_h = problem.bucket_hours

    x_vars: dict[tuple[str, str, int], pywraplp.Variable] = {}
    outgoing: dict[tuple[str, str, int], list[pywraplp.Variable]] = defaultdict(list)
    arriving: dict[tuple[str, str, int], list[pywraplp.Variable]] = defaultdict(list)
    edge_bucket_vars: dict[tuple[str, int], list[pywraplp.Variable]] = defaultdict(list)

    for edge in problem.edges:
        allowed_skus = _allowed_skus_for_edge(
            edge, ctx, prune_hub_direct=prune_hub_direct
        )
        if not allowed_skus:
            continue
        lag = ctx.edge_lag[edge.edge_id]
        for t in range(bucket_count):
            c = ctx.edge_cap[(edge.edge_id, t)]
            arrival = t + lag
            if c <= _FLOW_EPS or arrival >= bucket_count:
                continue
            for sku_id in allowed_skus:
                ub = min(c, ctx.sku_total_demand.get(sku_id, 0.0))
                if ub <= _FLOW_EPS:
                    continue
                var = solver.NumVar(0.0, ub, "")
                x_vars[(edge.edge_id, sku_id, t)] = var
                outgoing[(edge.source_node_id, sku_id, t)].append(var)
                arriving[(edge.target_node_id, sku_id, arrival)].append(var)
                edge_bucket_vars[(edge.edge_id, t)].append(var)

    y_rail_vars: dict[tuple[str, int], pywraplp.Variable] = {}
    for (eid, t), vars_et in edge_bucket_vars.items():
        edge = ctx.edge_by_id[eid]
        c = ctx.edge_cap[(eid, t)]
        total_et = solver.Sum(vars_et)
        min_lot = _effective_rail_min_lot(edge, problem, ctx.waiver_state)
        if enforce_binaries and edge.mode == "RAIL" and min_lot > _FLOW_EPS:
            if c + _FLOW_EPS < min_lot:
                solver.Add(total_et == 0.0)
            else:
                y_var = solver.BoolVar("")
                y_rail_vars[(eid, t)] = y_var
                solver.Add(total_et >= min_lot * y_var)
                solver.Add(total_et <= c * y_var)
        else:
            solver.Add(total_et <= c)

        if enforce_binaries and problem.enforce_adr_segregation:
            for sku_a, sku_b in ctx.incompat_pairs:
                va = x_vars.get((eid, sku_a, t))
                vb = x_vars.get((eid, sku_b, t))
                if va is None or vb is None:
                    continue
                z_adr = solver.BoolVar("")
                solver.Add(va <= va.ub() * z_adr)
                solver.Add(vb <= vb.ub() * (1 - z_adr))

    inv_vars: dict[tuple[str, str, int], pywraplp.Variable] = {}
    active_skus = tuple(
        s for s in ctx.all_sku_ids if ctx.sku_total_demand.get(s, 0.0) > 0.0
    )
    for node in problem.nodes:
        if node.node_type == "customer":
            continue
        for sku_id in active_skus:
            prev_expr: pywraplp.LinearExpr | float = ctx.stock.get(
                (node.node_id, sku_id), 0.0
            )
            for t in range(bucket_count):
                inv = solver.NumVar(0.0, solver.infinity(), "")
                inv_vars[(node.node_id, sku_id, t)] = inv
                inflows = arriving.get((node.node_id, sku_id, t), [])
                outflows = outgoing.get((node.node_id, sku_id, t), [])
                replen = ctx.replen_map.get((node.node_id, sku_id, t), 0.0)
                if node.node_id in ctx.banned_nodes and outflows:
                    solver.Add(solver.Sum(outflows) == 0.0)
                solver.Add(
                    inv
                    == prev_expr + replen + solver.Sum(inflows) - solver.Sum(outflows)
                )
                prev_expr = inv

    backlog_vars: dict[tuple[str, str, int], pywraplp.Variable] = {}
    u_late_vars: dict[tuple[str, int], pywraplp.Variable] = {}
    cliff_vars: dict[str, pywraplp.Variable] = {}

    if zero_delay_mode:
        for node in problem.nodes:
            if node.node_type != "customer":
                continue
            cid = node.node_id
            for sku_id in ctx.customer_demanded_skus.get(cid, ()):
                for t in range(bucket_count):
                    dem = ctx.demand_map.get((cid, sku_id, t), 0.0)
                    inflows = arriving.get((cid, sku_id, t), [])
                    if dem > _FLOW_EPS:
                        solver.Add(solver.Sum(inflows) == dem)
                    elif inflows:
                        solver.Add(solver.Sum(inflows) == 0.0)
    else:
        for node in problem.nodes:
            if node.node_type != "customer":
                continue
            cid = node.node_id
            skus = ctx.customer_demanded_skus.get(cid, ())
            if not skus:
                continue
            big_m = max(1.0, ctx.customer_total_demand[cid])
            for sku_id in skus:
                prev_bl: pywraplp.LinearExpr | float = 0.0
                for t in range(bucket_count):
                    bl = solver.NumVar(0.0, big_m, "")
                    backlog_vars[(cid, sku_id, t)] = bl
                    dem = ctx.demand_map.get((cid, sku_id, t), 0.0)
                    inflows = arriving.get((cid, sku_id, t), [])
                    solver.Add(bl == prev_bl + dem - solver.Sum(inflows))
                    prev_bl = bl
                if not problem.allow_final_backlog:
                    solver.Add(backlog_vars[(cid, sku_id, bucket_count - 1)] == 0.0)

            if enforce_binaries:
                for t in range(bucket_count):
                    bl_sum = solver.Sum(backlog_vars[(cid, s, t)] for s in skus)
                    u_late = solver.BoolVar("")
                    u_late_vars[(cid, t)] = u_late
                    solver.Add(bl_sum <= big_m * u_late)

                cliff_eur = (
                    0.0
                    if cid in ctx.waiver_state.cliff_waived_customer_ids
                    else node.stoppage_cliff_eur
                )
                if node.tier == "VIP" and cliff_eur > 0.0:
                    threshold_buckets = max(
                        1, math.ceil(node.stoppage_threshold_hours / bucket_h)
                    )
                    if threshold_buckets <= bucket_count:
                        cliff_var = solver.BoolVar("")
                        cliff_vars[cid] = cliff_var
                        for start in range(bucket_count - threshold_buckets + 1):
                            window_sum = solver.Sum(
                                u_late_vars[(cid, tau)]
                                for tau in range(start, start + threshold_buckets)
                            )
                            solver.Add(
                                cliff_var >= window_sum - (threshold_buckets - 1)
                            )

    carbon_excess_var: pywraplp.Variable | None = None
    if (
        problem.carbon_budget_tco2 is not None
        and problem.carbon_excess_penalty_eur_per_tco2 > 0.0
    ):
        carbon_excess_var = solver.NumVar(0.0, solver.infinity(), "")
        co2_total = solver.Sum(
            ctx.edge_co2_t[eid] * var
            for (eid, _sku, _t), var in x_vars.items()
            if ctx.edge_co2_t[eid] > 0.0
        )
        solver.Add(carbon_excess_var >= co2_total - problem.carbon_budget_tco2)

    return _BuiltModel(
        solver=solver,
        ctx=ctx,
        zero_delay_mode=zero_delay_mode,
        x_vars=x_vars,
        inv_vars=inv_vars,
        backlog_vars=backlog_vars,
        u_late_vars=u_late_vars,
        cliff_vars=cliff_vars,
        y_rail_vars=y_rail_vars,
        carbon_excess_var=carbon_excess_var,
    )


def _apply_objective(model: _BuiltModel, weights: ObjectiveWeights) -> None:
    ctx = model.ctx
    problem = ctx.problem
    bucket_h = problem.bucket_hours
    terms: list[pywraplp.LinearExpr] = []

    for (eid, _sku, _t), var in model.x_vars.items():
        edge = ctx.edge_by_id[eid]
        coeff = (
            weights.cost
            * (
                ctx.edge_cost[eid]
                + problem.carbon_price_eur_per_tco2 * ctx.edge_co2_t[eid]
            )
            + weights.carbon_eur_per_tco2 * ctx.edge_co2_t[eid]
            + weights.transit_eur_per_tonne_hour * edge.transit_hours
        )
        if coeff > 0.0:
            terms.append(coeff * var)

    if model.carbon_excess_var is not None:
        terms.append(
            weights.cost
            * problem.carbon_excess_penalty_eur_per_tco2
            * model.carbon_excess_var
        )

    if not model.zero_delay_mode:
        for (cid, _t), u_var in model.u_late_vars.items():
            node = ctx.node_by_id[cid]
            eff_sla = (
                node.sla_penalty_eur_per_hour * ctx.waiver_state.sla_discount_factor
            )
            coeff = (
                weights.cost * eff_sla * bucket_h
                + weights.delay_eur_per_hour * bucket_h
                + (
                    weights.vip_delay_eur_per_hour * bucket_h
                    if node.tier == "VIP"
                    else 0.0
                )
                + _SPOT_TIEBREAK_EUR
            )
            terms.append(coeff * u_var)

        for cid, c_var in model.cliff_vars.items():
            cliff_eur = ctx.node_by_id[cid].stoppage_cliff_eur
            terms.append(
                weights.cost * weights.vip_cliff_multiplier * cliff_eur * c_var
            )

        if problem.allow_final_backlog:
            last_bucket = problem.bucket_count - 1
            for cid, skus in ctx.customer_demanded_skus.items():
                for sku_id in skus:
                    terms.append(
                        _FINAL_BACKLOG_PENALTY_EUR_PER_T
                        * model.backlog_vars[(cid, sku_id, last_bucket)]
                    )

    model.solver.Minimize(model.solver.Sum(terms))


def _status_from_ortools(raw_status: int) -> SolverStatus:
    if raw_status == pywraplp.Solver.OPTIMAL:
        return "OPTIMAL"
    if raw_status == pywraplp.Solver.FEASIBLE:
        return "FEASIBLE"
    if raw_status == pywraplp.Solver.INFEASIBLE:
        return "INFEASIBLE"
    if raw_status == pywraplp.Solver.NOT_SOLVED:
        return "TIMEOUT"
    return "ERROR"


def _cbc_params() -> pywraplp.MPSolverParameters:
    params = pywraplp.MPSolverParameters()
    params.SetDoubleParam(
        pywraplp.MPSolverParameters.RELATIVE_MIP_GAP, _DEFAULT_RELATIVE_MIP_GAP
    )
    return params


def _extract_plan(
    model: _BuiltModel,
    *,
    plan_id: str,
    anchor: ParetoAnchor,
    status: SolverStatus,
    weights: ObjectiveWeights,
    solve_time_ms: float,
) -> SolutionPlan:
    ctx = model.ctx
    problem = ctx.problem
    bucket_count = problem.bucket_count
    bucket_h = problem.bucket_hours

    flows: list[EdgeFlowPoint] = []
    mode_tonnes: dict[str, float] = {"RAIL": 0.0, "TRUCK": 0.0, "SEA": 0.0}
    arrived_to_cust: dict[tuple[str, str, int], float] = defaultdict(float)
    transport_cost = 0.0
    scope3_tco2e = 0.0
    weighted_transit_num = 0.0
    total_flow_tonnes = 0.0

    for (eid, sku_id, t), var in sorted(model.x_vars.items()):
        qty = var.solution_value()
        if qty <= _FLOW_EPS:
            continue
        edge = ctx.edge_by_id[eid]
        cost_eur = qty * ctx.edge_cost[eid]
        co2_t = qty * ctx.edge_co2_t[eid]
        arrival = t + ctx.edge_lag[eid]
        flows.append(
            EdgeFlowPoint(
                edge_id=eid,
                source_node_id=edge.source_node_id,
                target_node_id=edge.target_node_id,
                mode=edge.mode,
                sku_id=sku_id,
                bucket_index=t,
                arrival_bucket=arrival,
                tonnes=round(qty, 4),
                cost_eur=round(cost_eur, 4),
                co2_t=round(co2_t, 6),
            )
        )
        transport_cost += cost_eur
        scope3_tco2e += co2_t
        mode_tonnes[edge.mode] += qty
        total_flow_tonnes += qty
        weighted_transit_num += qty * edge.transit_hours
        if ctx.node_by_id[edge.target_node_id].node_type == "customer":
            arrived_to_cust[(edge.target_node_id, sku_id, arrival)] += qty

    inventory_points = [
        InventoryPoint(
            node_id=node_id,
            sku_id=sku_id,
            bucket_index=t,
            ending_tonnes=round(max(0.0, var.solution_value()), 4),
        )
        for (node_id, sku_id, t), var in sorted(model.inv_vars.items())
    ]

    backlog_points: list[CustomerBacklogPoint] = []
    sla_penalty = 0.0
    total_delay_h = 0.0
    vip_late_h = 0.0
    unmet_final = 0.0
    total_delivered = 0.0
    triggered_cliffs: list[str] = []
    cliff_penalty = 0.0

    for cid, skus in sorted(ctx.customer_demanded_skus.items()):
        node = ctx.node_by_id[cid]
        eff_sla = node.sla_penalty_eur_per_hour * ctx.waiver_state.sla_discount_factor
        late_flags: list[bool] = []
        for t in range(bucket_count):
            bucket_backlog = 0.0
            for sku_id in skus:
                delivered = arrived_to_cust.get((cid, sku_id, t), 0.0)
                if model.zero_delay_mode:
                    bl = 0.0
                else:
                    bl = max(0.0, model.backlog_vars[(cid, sku_id, t)].solution_value())
                total_delivered += delivered
                bucket_backlog += bl
                if t == bucket_count - 1:
                    unmet_final += bl
                backlog_points.append(
                    CustomerBacklogPoint(
                        customer_id=cid,
                        sku_id=sku_id,
                        bucket_index=t,
                        delivered_tonnes=round(delivered, 4),
                        backlog_tonnes=round(bl, 4),
                        late=bl > _FLOW_EPS,
                    )
                )
            # Measure lateness from actual backlog, never an unconstrained binary.
            is_late = bucket_backlog > _FLOW_EPS
            late_flags.append(is_late)
            if is_late:
                total_delay_h += bucket_h
                sla_penalty += eff_sla * bucket_h
                if node.tier == "VIP":
                    vip_late_h += bucket_h

        cliff_eur = (
            0.0
            if cid in ctx.waiver_state.cliff_waived_customer_ids
            else node.stoppage_cliff_eur
        )
        if node.tier == "VIP" and cliff_eur > 0.0:
            threshold_buckets = max(
                1, math.ceil(node.stoppage_threshold_hours / bucket_h)
            )
            streak = 0
            hit = False
            for flag in late_flags:
                streak = streak + 1 if flag else 0
                if streak >= threshold_buckets:
                    hit = True
                    break
            if hit:
                triggered_cliffs.append(cid)
                cliff_penalty += cliff_eur

    carbon_penalty = problem.carbon_price_eur_per_tco2 * scope3_tco2e
    if (
        problem.carbon_budget_tco2 is not None
        and problem.carbon_excess_penalty_eur_per_tco2 > 0.0
    ):
        carbon_penalty += (
            max(0.0, scope3_tco2e - problem.carbon_budget_tco2)
            * problem.carbon_excess_penalty_eur_per_tco2
        )

    waiver_fee = ctx.waiver_state.fee_eur
    total_cost = (
        transport_cost + waiver_fee + sla_penalty + cliff_penalty + carbon_penalty
    )
    denom = max(total_flow_tonnes, _MIN_DENOM_EPS)
    active_rail_lots = tuple(
        key
        for key, yvar in sorted(model.y_rail_vars.items())
        if yvar.solution_value() > 0.5
    )

    metrics = PlanMetrics(
        total_cost_eur=round(total_cost, 2),
        transport_cost_eur=round(transport_cost, 2),
        waiver_fee_eur=round(waiver_fee, 2),
        sla_penalty_eur=round(sla_penalty, 2),
        cliff_penalty_eur=round(cliff_penalty, 2),
        carbon_penalty_eur=round(carbon_penalty, 2),
        total_delay_hours=round(total_delay_h, 2),
        weighted_transit_hours=round(weighted_transit_num / denom, 3),
        scope3_tco2e=round(scope3_tco2e, 4),
        vip_cliffs_triggered=tuple(triggered_cliffs),
        vip_late_hours=round(vip_late_h, 2),
        unmet_final_tonnes=round(unmet_final, 4),
        total_delivered_tonnes=round(total_delivered, 4),
        rail_share_pct=round(100.0 * mode_tonnes["RAIL"] / denom, 2),
        truck_share_pct=round(100.0 * mode_tonnes["TRUCK"] / denom, 2),
        sea_share_pct=round(100.0 * mode_tonnes["SEA"] / denom, 2),
    )
    return SolutionPlan(
        plan_id=plan_id,
        anchor=anchor,
        status=status,
        metrics=metrics,
        flows=tuple(flows),
        inventory_trajectory=tuple(inventory_points),
        customer_backlog=tuple(backlog_points),
        active_rail_lots=active_rail_lots,
        solve_time_ms=round(solve_time_ms, 2),
        weights=weights,
    )


def _zero_delay_lp_feasible(ctx: _ProblemContext, *, prune_hub_direct: bool) -> bool:
    model = _build_model(
        ctx,
        backend=_LP_BACKEND_NAME,
        zero_delay_mode=True,
        enforce_binaries=False,
        prune_hub_direct=prune_hub_direct,
        time_limit_ms=50,
    )
    model.solver.Minimize(0.0)
    return bool(model.solver.Solve() == pywraplp.Solver.OPTIMAL)


def _solve_profile(
    ctx: _ProblemContext,
    *,
    anchor: ParetoAnchor,
    weights: ObjectiveWeights,
    plan_id: str,
    zero_delay_mode: bool,
    prune_hub_direct: bool,
    time_limit_ms: int,
) -> tuple[SolutionPlan | None, SolverStatus, int, int]:
    t0 = time.perf_counter()
    model = _build_model(
        ctx,
        backend=SOLVER_BACKEND_NAME,
        zero_delay_mode=zero_delay_mode,
        enforce_binaries=True,
        prune_hub_direct=prune_hub_direct,
        time_limit_ms=time_limit_ms,
    )
    var_count = model.solver.NumVariables()
    con_count = model.solver.NumConstraints()
    _apply_objective(model, weights)
    status = _status_from_ortools(model.solver.Solve(_cbc_params()))
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    if status not in {"OPTIMAL", "FEASIBLE"}:
        return None, status, var_count, con_count
    plan = _extract_plan(
        model,
        plan_id=plan_id,
        anchor=anchor,
        status=status,
        weights=weights,
        solve_time_ms=elapsed_ms,
    )
    return plan, status, var_count, con_count


def _delay_axis(plan: SolutionPlan) -> float:
    return plan.metrics.total_delay_hours + plan.metrics.weighted_transit_hours


def _dominates(a: SolutionPlan, b: SolutionPlan) -> bool:
    """Return True iff ``a`` Pareto-dominates ``b`` on (cost, delay, CO2)."""
    ac, ad, ae = a.metrics.total_cost_eur, _delay_axis(a), a.metrics.scope3_tco2e
    bc, bd, be = b.metrics.total_cost_eur, _delay_axis(b), b.metrics.scope3_tco2e
    no_worse = (
        ac <= bc + _DOMINANCE_EPS
        and ad <= bd + _DOMINANCE_EPS
        and ae <= be + _DOMINANCE_EPS
    )
    strictly_better = (
        ac < bc - _DOMINANCE_EPS or ad < bd - _DOMINANCE_EPS or ae < be - _DOMINANCE_EPS
    )
    return no_worse and strictly_better


def _plan_signature(plan: SolutionPlan) -> tuple[float, float, float]:
    m = plan.metrics
    return (
        round(m.total_cost_eur, 1),
        round(_delay_axis(plan), 2),
        round(m.scope3_tco2e, 3),
    )


def _filter_non_dominated(plans: Sequence[SolutionPlan]) -> list[SolutionPlan]:
    unique: list[SolutionPlan] = []
    seen: set[tuple[float, float, float]] = set()
    for plan in plans:
        sig = _plan_signature(plan)
        if sig in seen:
            continue
        seen.add(sig)
        unique.append(plan)
    kept = [
        candidate
        for candidate in unique
        if not any(
            other is not candidate and _dominates(other, candidate) for other in unique
        )
    ]
    kept.sort(
        key=lambda p: (
            p.metrics.total_cost_eur,
            _delay_axis(p),
            p.metrics.scope3_tco2e,
        )
    )
    return kept


def _best_for_anchor(
    plans: Sequence[SolutionPlan],
    anchor: ParetoAnchor,
) -> SolutionPlan:
    if anchor == "MIN_COST":
        return min(
            plans,
            key=lambda p: (
                p.metrics.total_cost_eur,
                _delay_axis(p),
                p.metrics.scope3_tco2e,
            ),
        )
    if anchor == "MIN_DELAY":
        return min(
            plans,
            key=lambda p: (
                p.metrics.total_delay_hours,
                p.metrics.weighted_transit_hours,
                p.metrics.total_cost_eur,
            ),
        )
    if anchor == "PROTECT_VIP":
        return min(
            plans,
            key=lambda p: (
                len(p.metrics.vip_cliffs_triggered),
                p.metrics.vip_late_hours,
                p.metrics.total_cost_eur,
            ),
        )
    if anchor == "MIN_CARBON":
        return min(
            plans,
            key=lambda p: (p.metrics.scope3_tco2e, p.metrics.total_cost_eur),
        )
    return plans[0]


def solve_single(
    problem: SolverProblem,
    *,
    anchor: ParetoAnchor = "MIN_COST",
    weights: ObjectiveWeights | None = None,
    plan_id: str | None = None,
) -> SolutionPlan | None:
    """Solve one scalarized instance of the multi-period MILP.

    Returns ``None`` if the problem is infeasible or times out without a
    feasible incumbent.
    """
    profile_weights = weights or dict(_ANCHOR_PROFILES)[anchor]
    ctx = _build_context(problem)
    if _check_quick_supply_feasibility(ctx) is not None:
        return None
    resolved_plan_id = plan_id or f"{problem.incident_id}-{anchor.lower()}"
    modes: list[tuple[bool, bool]] = []
    if not problem.allow_final_backlog and _zero_delay_lp_feasible(
        ctx, prune_hub_direct=True
    ):
        modes.append((True, True))
    modes.append((False, False))
    for zero_delay_mode, prune_hub in modes:
        plan, _status, _vc, _cc = _solve_profile(
            ctx,
            anchor=anchor,
            weights=profile_weights,
            plan_id=resolved_plan_id,
            zero_delay_mode=zero_delay_mode,
            prune_hub_direct=prune_hub,
            time_limit_ms=problem.max_solve_time_ms,
        )
        if plan is not None:
            return plan
    return None


def solve_pareto_frontier(
    problem: SolverProblem,
    *,
    max_points: int = 7,
) -> ParetoFrontierResult:
    """Compute the 3-axis Pareto frontier (Cost EUR x Delay h x Scope 3 tCO2e).

    Runs a fast supply-feasibility screen, detects whether zero-delay schedules
    are LP-feasible (eliminating unnecessary backlog/cliff binaries), and
    evaluates the canonical anchor and balanced scalarizations concurrently
    using isolated per-thread ``CBC`` MILP instances.
    """
    start = time.perf_counter()
    ctx = _build_context(problem)
    waiver_ids = tuple(w.waiver_id for w in problem.waivers)
    active_constraint_ids = tuple(
        c.constraint_id
        for c in problem.operator_constraints
        if c.constraint_id not in ctx.waiver_state.lifted_constraint_ids
    )

    quick_reason = _check_quick_supply_feasibility(ctx)
    if quick_reason is not None:
        return ParetoFrontierResult(
            incident_id=problem.incident_id,
            status="INFEASIBLE",
            infeasible_reason=quick_reason,
            total_solve_time_ms=round((time.perf_counter() - start) * 1000.0, 2),
            solver_backend=SOLVER_BACKEND_NAME,
            applied_waiver_ids=waiver_ids,
            applied_constraint_ids=active_constraint_ids,
        )

    use_zero_delay = not problem.allow_final_backlog and _zero_delay_lp_feasible(
        ctx, prune_hub_direct=True
    )
    profiles = _ANCHOR_PROFILES[: max(4, min(max_points, len(_ANCHOR_PROFILES)))]
    per_solve_ms = max(80, problem.max_solve_time_ms)

    def _run(
        item: tuple[int, tuple[ParetoAnchor, ObjectiveWeights]],
        *,
        zero_delay_mode: bool,
        prune_hub_direct: bool,
    ) -> tuple[SolutionPlan | None, SolverStatus, int, int]:
        idx, (anchor, weights) = item
        return _solve_profile(
            ctx,
            anchor=anchor,
            weights=weights,
            plan_id=f"{problem.incident_id}-p{idx}-{anchor.lower()}",
            zero_delay_mode=zero_delay_mode,
            prune_hub_direct=prune_hub_direct,
            time_limit_ms=per_solve_ms,
        )

    mode_attempts: list[tuple[bool, bool]] = (
        [(True, True), (False, False)] if use_zero_delay else [(False, False)]
    )
    last_statuses: list[SolverStatus] = []
    var_count = 0
    con_count = 0
    candidates: list[SolutionPlan] = []

    for zero_delay_mode, prune_hub_direct in mode_attempts:
        workers = min(len(profiles), 7)
        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(
                pool.map(
                    lambda item, zd=zero_delay_mode, ph=prune_hub_direct: _run(
                        item,
                        zero_delay_mode=zd,
                        prune_hub_direct=ph,
                    ),
                    enumerate(profiles),
                )
            )
        last_statuses = [status for _plan, status, _vc, _cc in results]
        var_count = max((vc for _p, _s, vc, _cc in results), default=0)
        con_count = max((cc for _p, _s, _vc, cc in results), default=0)
        candidates = [plan for plan, _status, _vc, _cc in results if plan is not None]
        if candidates:
            break

    if not candidates:
        if any(status == "INFEASIBLE" for status in last_statuses):
            final_status: SolverStatus = "INFEASIBLE"
            reason = (
                "No feasible multi-period schedule satisfies flow, capacity, "
                "ADR segregation, rail min-lot, and operator constraints."
            )
        else:
            final_status = "TIMEOUT"
            reason = "Solver did not find a feasible plan within time limit."
        return ParetoFrontierResult(
            incident_id=problem.incident_id,
            status=final_status,
            infeasible_reason=reason,
            total_solve_time_ms=round((time.perf_counter() - start) * 1000.0, 2),
            solver_backend=SOLVER_BACKEND_NAME,
            variable_count=var_count,
            constraint_count=con_count,
            applied_waiver_ids=waiver_ids,
            applied_constraint_ids=active_constraint_ids,
        )

    front = _filter_non_dominated(candidates)[:max_points]
    anchors: dict[ParetoAnchor, str] = {
        name: _best_for_anchor(front, name).plan_id
        for name in ("MIN_COST", "MIN_DELAY", "PROTECT_VIP", "MIN_CARBON")
    }
    overall_status: SolverStatus = (
        "OPTIMAL" if all(p.status == "OPTIMAL" for p in front) else "FEASIBLE"
    )
    return ParetoFrontierResult(
        incident_id=problem.incident_id,
        status=overall_status,
        plans=tuple(front),
        anchors=anchors,
        total_solve_time_ms=round((time.perf_counter() - start) * 1000.0, 2),
        solver_backend=SOLVER_BACKEND_NAME,
        variable_count=var_count,
        constraint_count=con_count,
        applied_waiver_ids=waiver_ids,
        applied_constraint_ids=active_constraint_ids,
    )
