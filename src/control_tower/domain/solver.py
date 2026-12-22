"""Pure Time-Expanded Multi-Period MILP & 3-axis Pareto solver (D5, D16, D19).

Formulates the 72 h Iberian disruption problem in 6 h discrete buckets with:

* temporal inventory conservation across terminals and logistics hubs,
* non-linear step-function VIP factory stoppage / furnace-restart cliffs,
* ADR Class 3 hazmat segregation (incompatible SKUs cannot share an edge/bucket),
* binary minimum-lot constraints on ``RAIL`` lanes (relaxable by waiver),
* live Scope 3 ``tCO2e`` accounting (MITECO diesel + REData electric rail),
* 3-axis Pareto frontier (``Cost EUR x Delay h x Scope 3 tCO2e``) anchored by
  ``MIN_COST``, ``MIN_DELAY``, ``PROTECT_VIP``, and ``MIN_CARBON``.

Architecture (fast path + exact fallback, 100% pure OR-Tools):

1. **Fast supply-feasibility screen** (~0.5 ms): detects horizon supply
   shortfalls immediately and returns structured ``shortfall_by_sku_t`` (S4).
2. **2-layer ADR decomposition fast path** (zero-delay feasible cases):
   - Layer 0 routes hazardous ADR Class 3 SKUs with ``GLOP`` (~4 ms) on
     non-min-lot lanes and reserves those ``(edge, bucket)`` slots away from
     incompatible food-grade SKUs.
   - Layer 1 builds the non-hazardous ``SCIP`` MILP once via C++
     ``RowConstraint``/``SetCoefficient``, serializes an immutable
     ``MPModelProto``, clones it in ~4 ms per Pareto scalarization, and solves
     all probes concurrently (GIL-free C++ threads) with symmetry-breaking
     tie-breaks. Zero ADR co-load and zero rail min-lot violations are
     guaranteed by construction.
3. **Exact full-coupled fallback** (backlog/cliff/coupled-ADR/hub-rail cases):
   builds the full coupled multi-period ``CBC`` MILP with ``backlog``,
   ``u_late``, zero-big-M consecutive-window VIP ``cliff`` binaries, all
   ``RAIL`` lanes, and explicit ``z_adr`` segregation binaries.
"""

from __future__ import annotations

import math
import time
from collections import defaultdict
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass

from ortools.linear_solver import linear_solver_pb2, pywraplp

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
    WaiverRelaxation,
)

SOLVER_BACKEND_NAME = "SCIP+GLOP"
_FAST_MILP_BACKEND = "SCIP"
_FALLBACK_MILP_BACKEND = "CBC"
_LP_BACKEND_NAME = "GLOP"
_FLOW_EPS = 1e-6
_DOMINANCE_EPS = 1e-4
_FINAL_BACKLOG_PENALTY_EUR_PER_T = 250_000.0
_MIN_DENOM_EPS = 1e-9
_FAST_RELATIVE_MIP_GAP = 0.005
_FALLBACK_RELATIVE_MIP_GAP = 0.01
_SPOT_TIEBREAK_EUR = 0.05
_SCIP_FAST_PARAMS = (
    "separating/maxrounds = 2\npresolving/maxrounds = 3\nparallel/maxnthreads = 1"
)
# Interactive warm-start forks are anytime solves: cap each concurrent fast
# profile to leave headroom inside the <300 ms Time-Travel SLA.
_WARM_FORK_PROFILE_LIMIT_MS = 10

# Zero-delay Pareto probes use small symmetry-breaking tie-breaks (EUR impact
# < 0.05%) to collapse branch-and-bound degeneracy across identical corridors.
_FAST_PARETO_PROFILES: tuple[tuple[ParetoAnchor, ObjectiveWeights], ...] = (
    (
        "MIN_COST",
        ObjectiveWeights(
            cost=1.0,
            delay_eur_per_hour=0.0,
            vip_cliff_multiplier=1.0,
            vip_delay_eur_per_hour=0.0,
            carbon_eur_per_tco2=50.0,
            transit_eur_per_tonne_hour=0.25,
        ),
    ),
    (
        "BALANCED",
        ObjectiveWeights(
            cost=1.0,
            delay_eur_per_hour=0.0,
            vip_cliff_multiplier=1.0,
            vip_delay_eur_per_hour=0.0,
            carbon_eur_per_tco2=5_000.0,
            transit_eur_per_tonne_hour=5.0,
        ),
    ),
    (
        "BALANCED",
        ObjectiveWeights(
            cost=1.0,
            delay_eur_per_hour=0.0,
            vip_cliff_multiplier=1.0,
            vip_delay_eur_per_hour=0.0,
            carbon_eur_per_tco2=200.0,
            transit_eur_per_tonne_hour=10.0,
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
            transit_eur_per_tonne_hour=0.5,
        ),
    ),
    (
        "MIN_DELAY",
        ObjectiveWeights(
            cost=0.05,
            delay_eur_per_hour=0.0,
            vip_cliff_multiplier=1.0,
            vip_delay_eur_per_hour=0.0,
            carbon_eur_per_tco2=0.5,
            transit_eur_per_tonne_hour=500.0,
        ),
    ),
)

# Full-backlog fallback anchors (includes explicit VIP cliff protection).
_FALLBACK_PROFILES: tuple[tuple[ParetoAnchor, ObjectiveWeights], ...] = (
    (
        "MIN_COST",
        ObjectiveWeights(
            cost=1.0,
            delay_eur_per_hour=0.0,
            vip_cliff_multiplier=1.0,
            vip_delay_eur_per_hour=0.0,
            carbon_eur_per_tco2=50.0,
            transit_eur_per_tonne_hour=0.25,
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
            carbon_eur_per_tco2=0.5,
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
            transit_eur_per_tonne_hour=0.5,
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
            transit_eur_per_tonne_hour=10.0,
        ),
    ),
)

_ANCHOR_WEIGHTS: dict[ParetoAnchor, ObjectiveWeights] = dict(_FALLBACK_PROFILES)


@dataclass(frozen=True, slots=True)
class CorridorScope:
    """Active supply-to-demand corridor edges reachable per demanded SKU (D22).

    Scoping removes variables for ``(edge, sku)`` pairs that cannot carry flow
    from any reachable stock/replenishment source to a customer that actually
    demands that SKU. Because every lane cost and emission factor is
    non-negative, pruning deadhead corridors preserves all optimal plans while
    keeping fork solve times inside the interactive ``<300 ms`` SLA.
    """

    edge_ids_by_sku: dict[str, frozenset[str]]

    def edges_for(self, sku_id: str) -> frozenset[str]:
        """Return active edge ids for ``sku_id`` (empty when unreachable)."""
        return self.edge_ids_by_sku.get(sku_id, frozenset())

    @property
    def edge_ids(self) -> frozenset[str]:
        """Return the union of active edge ids across all demanded SKUs."""
        return frozenset().union(*self.edge_ids_by_sku.values())


@dataclass(frozen=True)
class _ActiveWaiverState:
    fee_eur: float
    waive_all_rail_min_lots: bool
    waived_rail_edge_ids: frozenset[str]
    lifted_constraint_ids: frozenset[str]
    extra_terminal_supply_t: dict[tuple[str, str], float]
    extra_edge_capacity_pct: float
    sla_discount_factor: float
    sla_waived_customer_ids: frozenset[str]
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
    active_sku_ids: tuple[str, ...]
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
    corridor_scope: CorridorScope | None


@dataclass(frozen=True)
class _Layer0Result:
    feasible: bool
    flows: dict[tuple[str, str, int], float]
    used_cap: dict[tuple[str, int], float]
    blocked_food_slots: frozenset[tuple[str, int]]


@dataclass(frozen=True)
class _FastBaseModel:
    proto: linear_solver_pb2.MPModelProto
    x_keys: tuple[tuple[int, str, str, int], ...]
    inv_keys: tuple[tuple[int, str, str, int], ...]
    rail_keys: tuple[tuple[int, str, int], ...]
    haz_flows: dict[tuple[str, str, int], float]
    var_count: int
    con_count: int


def _aggregate_waivers(problem: SolverProblem) -> _ActiveWaiverState:
    fee = 0.0
    waive_all_rail = False
    waived_rail_edges: set[str] = set()
    lifted_constraints: set[str] = set()
    extra_supply: dict[tuple[str, str], float] = defaultdict(float)
    extra_cap_pct = 0.0
    sla_discount = 0.0
    sla_waived: set[str] = set()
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
        sla_waived.update(waiver.sla_waived_customer_ids)
        cliff_waived.update(waiver.cliff_waived_customer_ids)
    return _ActiveWaiverState(
        fee_eur=fee,
        waive_all_rail_min_lots=waive_all_rail,
        waived_rail_edge_ids=frozenset(waived_rail_edges),
        lifted_constraint_ids=frozenset(lifted_constraints),
        extra_terminal_supply_t=dict(extra_supply),
        extra_edge_capacity_pct=extra_cap_pct,
        sla_discount_factor=max(0.0, 1.0 - sla_discount / 100.0),
        sla_waived_customer_ids=frozenset(sla_waived),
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


def _build_context(
    problem: SolverProblem,
    *,
    apply_corridor_scope: bool = True,
) -> _ProblemContext:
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
    active_sku_ids = tuple(s for s in all_sku_ids if sku_total_demand.get(s, 0.0) > 0.0)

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
    min_lot_edge_ids = frozenset(
        edge.edge_id
        for edge in problem.edges
        if _effective_rail_min_lot(edge, problem, waiver_state) > _FLOW_EPS
    )
    corridor_scope = (
        _compute_corridor_scope(
            problem,
            node_by_id=node_by_id,
            active_sku_ids=active_sku_ids,
            stock=stock,
            replen_map=replen_map,
            customer_demanded_skus=customer_demanded_skus,
            edge_cap=edge_cap,
            edge_lag=edge_lag,
            min_lot_edge_ids=min_lot_edge_ids,
        )
        if apply_corridor_scope
        else None
    )

    return _ProblemContext(
        problem=problem,
        waiver_state=waiver_state,
        banned_nodes=banned_nodes,
        banned_edges=banned_edges,
        banned_modes=banned_modes,
        node_by_id=node_by_id,
        edge_by_id=edge_by_id,
        all_sku_ids=all_sku_ids,
        active_sku_ids=active_sku_ids,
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
        corridor_scope=corridor_scope,
    )


def _compute_corridor_scope(
    problem: SolverProblem,
    *,
    node_by_id: dict[str, DomainNode],
    active_sku_ids: tuple[str, ...],
    stock: dict[tuple[str, str], float],
    replen_map: dict[tuple[str, str, int], float],
    customer_demanded_skus: dict[str, tuple[str, ...]],
    edge_cap: dict[tuple[str, int], float],
    edge_lag: dict[str, int],
    min_lot_edge_ids: frozenset[str] = frozenset(),
) -> CorridorScope:
    """Compute safe active corridors per demanded SKU via reachability (D22).

    An edge is in scope for a SKU only when it has positive capacity in some
    operable bucket, its transit lag fits the horizon, and it lies on a directed
    path from a node with stock/replenishment of that SKU to a customer that
    demands it. Rail minimum-lot lanes are retained for every active SKU because
    an optimal plan may pad a rail dispatch with otherwise out-of-corridor SKU
    flow to reach ``min_lot_tonnes`` and unlock cheaper freight. Without that
    allowance the scope would not be a safe superset of the unscoped model.
    """
    bucket_count = problem.bucket_count
    usable_edges: list[DomainEdge] = []
    forward_adj: dict[str, set[str]] = defaultdict(set)
    backward_adj: dict[str, set[str]] = defaultdict(set)
    for edge in problem.edges:
        lag = edge_lag[edge.edge_id]
        if lag >= bucket_count:
            continue
        if not any(
            edge_cap[(edge.edge_id, t)] > _FLOW_EPS for t in range(bucket_count - lag)
        ):
            continue
        usable_edges.append(edge)
        forward_adj[edge.source_node_id].add(edge.target_node_id)
        backward_adj[edge.target_node_id].add(edge.source_node_id)

    supply_by_sku: dict[str, set[str]] = defaultdict(set)
    for (node_id, sku_id), quantity in stock.items():
        if quantity > _FLOW_EPS and node_id in node_by_id:
            supply_by_sku[sku_id].add(node_id)
    for (node_id, sku_id, _t), quantity in replen_map.items():
        if quantity > _FLOW_EPS and node_id in node_by_id:
            supply_by_sku[sku_id].add(node_id)
    demand_nodes_by_sku: dict[str, set[str]] = defaultdict(set)
    for customer_id, skus in customer_demanded_skus.items():
        for sku_id in skus:
            demand_nodes_by_sku[sku_id].add(customer_id)

    def _reachable(starts: set[str], adjacency: dict[str, set[str]]) -> set[str]:
        visited = set(starts)
        stack = list(starts)
        while stack:
            current = stack.pop()
            for neighbour in adjacency.get(current, ()):
                if neighbour not in visited:
                    visited.add(neighbour)
                    stack.append(neighbour)
        return visited

    edges_by_sku: dict[str, frozenset[str]] = {}
    for sku_id in active_sku_ids:
        supplies = supply_by_sku.get(sku_id, set())
        demands = demand_nodes_by_sku.get(sku_id, set())
        if not supplies or not demands:
            edges_by_sku[sku_id] = frozenset()
            continue
        forward = _reachable(supplies, forward_adj)
        backward = _reachable(demands, backward_adj)
        scoped = {
            edge.edge_id
            for edge in usable_edges
            if edge.source_node_id in forward and edge.target_node_id in backward
        }
        if min_lot_edge_ids:
            scoped.update(
                edge.edge_id
                for edge in usable_edges
                if edge.edge_id in min_lot_edge_ids
            )
        edges_by_sku[sku_id] = frozenset(scoped)
    return CorridorScope(edge_ids_by_sku=edges_by_sku)


def compute_active_corridor_scope(problem: SolverProblem) -> CorridorScope:
    """Return the deterministic active-corridor scope for ``problem`` (D22)."""
    ctx = _build_context(problem, apply_corridor_scope=True)
    return ctx.corridor_scope or CorridorScope(edge_ids_by_sku={})


def _check_quick_supply_feasibility(
    ctx: _ProblemContext,
) -> tuple[str | None, dict[str, float]]:
    """Fast necessary-condition check returning reason + structured shortfalls."""
    problem = ctx.problem
    if problem.allow_final_backlog:
        return None, {}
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

    shortfalls: dict[str, float] = {}
    for sku_id, required in sorted(ctx.sku_total_demand.items()):
        available = replen_by_sku.get(sku_id, 0.0)
        for node in problem.nodes:
            if (node.node_type == "hub" and node.node_id not in ctx.banned_nodes) or (
                node.node_type == "terminal" and node.node_id in active_term_ids
            ):
                available += ctx.stock.get((node.node_id, sku_id), 0.0)
        gap = required - available
        if gap > _FLOW_EPS:
            shortfalls[sku_id] = round(gap, 3)

    if shortfalls:
        detail = ", ".join(
            f"{sku_id}: -{gap:.2f}t" for sku_id, gap in sorted(shortfalls.items())
        )
        return (
            f"Insufficient reachable supply across planning horizon ({detail})",
            shortfalls,
        )
    return None, {}


def _can_use_fast_decomposition(problem: SolverProblem) -> bool:
    """Fast 2-layer zero-delay path applies when backlog/carbon-budget aren't set."""
    return (
        not problem.allow_final_backlog
        and problem.carbon_budget_tco2 is None
        and len(problem.demands) > 0
    )


def _solve_layer0_hazmat(
    ctx: _ProblemContext,
    haz_skus: tuple[str, ...],
) -> _Layer0Result:
    """Route hazardous ADR SKUs on non-min-lot lanes via GLOP (~4 ms)."""
    if not haz_skus:
        return _Layer0Result(
            feasible=True,
            flows={},
            used_cap={},
            blocked_food_slots=frozenset(),
        )
    problem = ctx.problem
    haz_set = set(haz_skus)
    bucket_count = problem.bucket_count
    lp = pywraplp.Solver.CreateSolver(_LP_BACKEND_NAME)
    if lp is None:
        return _Layer0Result(False, {}, {}, frozenset())
    inf = lp.infinity()

    x_vars: dict[tuple[str, str, int], pywraplp.Variable] = {}
    outgoing: dict[tuple[str, str, int], list[pywraplp.Variable]] = defaultdict(list)
    arriving: dict[tuple[str, str, int], list[pywraplp.Variable]] = defaultdict(list)

    for edge in problem.edges:
        min_lot = _effective_rail_min_lot(edge, problem, ctx.waiver_state)
        if edge.mode == "RAIL" and min_lot > _FLOW_EPS:
            continue
        tgt = ctx.node_by_id[edge.target_node_id]
        if tgt.node_type == "customer":
            ask = tuple(
                k
                for k in ctx.customer_demanded_skus.get(tgt.node_id, ())
                if k in haz_set
            )
        elif tgt.node_type == "hub":
            ask = tuple(
                k
                for k in ctx.hub_direct_skus.get(tgt.node_id, frozenset())
                if k in haz_set
            )
        else:
            ask = haz_skus
        if not ask:
            continue
        if ctx.corridor_scope is not None:
            ask = tuple(
                sku_id
                for sku_id in ask
                if edge.edge_id in ctx.corridor_scope.edges_for(sku_id)
            )
        if not ask:
            continue
        lag = ctx.edge_lag[edge.edge_id]
        for t in range(bucket_count):
            c = ctx.edge_cap[(edge.edge_id, t)]
            arrival = t + lag
            if c <= _FLOW_EPS or arrival >= bucket_count:
                continue
            con = lp.RowConstraint(-inf, c, "")
            for sku_id in ask:
                ub = min(c, ctx.sku_total_demand.get(sku_id, 0.0))
                if ub <= _FLOW_EPS:
                    continue
                var = lp.NumVar(0.0, ub, "")
                con.SetCoefficient(var, 1.0)
                x_vars[(edge.edge_id, sku_id, t)] = var
                outgoing[(edge.source_node_id, sku_id, t)].append(var)
                arriving[(edge.target_node_id, sku_id, arrival)].append(var)

    for node in problem.nodes:
        if node.node_type == "customer":
            continue
        for sku_id in haz_skus:
            init = ctx.stock.get((node.node_id, sku_id), 0.0)
            prev: pywraplp.Variable | None = None
            for t in range(bucket_count):
                inv = lp.NumVar(0.0, inf, "")
                replen = ctx.replen_map.get((node.node_id, sku_id, t), 0.0)
                rhs = (init + replen) if prev is None else replen
                con = lp.RowConstraint(rhs, rhs, "")
                con.SetCoefficient(inv, 1.0)
                if prev is not None:
                    con.SetCoefficient(prev, -1.0)
                for v in arriving.get((node.node_id, sku_id, t), ()):
                    con.SetCoefficient(v, -1.0)
                for v in outgoing.get((node.node_id, sku_id, t), ()):
                    con.SetCoefficient(v, 1.0)
                prev = inv

    for node in problem.nodes:
        if node.node_type != "customer":
            continue
        for sku_id in ctx.customer_demanded_skus.get(node.node_id, ()):
            if sku_id not in haz_set:
                continue
            for t in range(bucket_count):
                dem = ctx.demand_map.get((node.node_id, sku_id, t), 0.0)
                inflows = arriving.get((node.node_id, sku_id, t), ())
                if dem > _FLOW_EPS:
                    con = lp.RowConstraint(dem, dem, "")
                    for v in inflows:
                        con.SetCoefficient(v, 1.0)
                elif inflows:
                    con = lp.RowConstraint(0.0, 0.0, "")
                    for v in inflows:
                        con.SetCoefficient(v, 1.0)

    obj = lp.Objective()
    obj.SetMinimization()
    for (eid, _sku, _t), var in x_vars.items():
        obj.SetCoefficient(var, ctx.edge_cost[eid])

    if lp.Solve() != pywraplp.Solver.OPTIMAL:
        return _Layer0Result(False, {}, {}, frozenset())

    flows: dict[tuple[str, str, int], float] = {}
    used_cap: dict[tuple[str, int], float] = defaultdict(float)
    blocked: set[tuple[str, int]] = set()
    for key, var in x_vars.items():
        qty = var.solution_value()
        if qty > _FLOW_EPS:
            eid, _sku, t = key
            flows[key] = qty
            used_cap[(eid, t)] += qty
            blocked.add((eid, t))
    return _Layer0Result(
        feasible=True,
        flows=flows,
        used_cap=dict(used_cap),
        blocked_food_slots=frozenset(blocked),
    )


def _build_fast_layer1_base(
    ctx: _ProblemContext,
    haz_skus: tuple[str, ...],
    layer0: _Layer0Result,
) -> _FastBaseModel:
    """Build non-hazardous MILP once via C++ RowConstraint and export MPModelProto."""
    problem = ctx.problem
    haz_set = set(haz_skus)
    non_haz = tuple(s for s in ctx.active_sku_ids if s not in haz_set)
    incompat_with_haz: set[str] = set()
    if problem.enforce_adr_segregation:
        for sku_a, sku_b in ctx.incompat_pairs:
            if sku_a in haz_set:
                incompat_with_haz.add(sku_b)
            elif sku_b in haz_set:
                incompat_with_haz.add(sku_a)

    bucket_count = problem.bucket_count
    solver = pywraplp.Solver.CreateSolver(_FALLBACK_MILP_BACKEND)
    if solver is None:
        raise RuntimeError(f"OR-Tools solver {_FALLBACK_MILP_BACKEND!r} unavailable")
    solver.SuppressOutput()
    inf = solver.infinity()

    x_keys: list[tuple[int, str, str, int]] = []
    inv_keys: list[tuple[int, str, str, int]] = []
    rail_keys: list[tuple[int, str, int]] = []
    outgoing: dict[tuple[str, str, int], list[pywraplp.Variable]] = defaultdict(list)
    arriving: dict[tuple[str, str, int], list[pywraplp.Variable]] = defaultdict(list)

    for edge in problem.edges:
        min_lot = _effective_rail_min_lot(edge, problem, ctx.waiver_state)
        is_rail_lot = edge.mode == "RAIL" and min_lot > _FLOW_EPS
        if is_rail_lot:
            src_type = ctx.node_by_id[edge.source_node_id].node_type
            tgt_type = ctx.node_by_id[edge.target_node_id].node_type
            # Fast path restricts rail min-lot trains to terminal->hub trunks.
            if (src_type == "hub" and tgt_type == "hub") or tgt_type == "customer":
                continue

        tgt = ctx.node_by_id[edge.target_node_id]
        if tgt.node_type == "customer":
            ask = tuple(
                k
                for k in ctx.customer_demanded_skus.get(tgt.node_id, ())
                if k not in haz_set
            )
        elif tgt.node_type == "hub":
            ask = tuple(
                k
                for k in ctx.hub_direct_skus.get(tgt.node_id, frozenset())
                if k not in haz_set
            )
        else:
            ask = non_haz
        if ctx.corridor_scope is not None:
            ask = tuple(
                sku_id
                for sku_id in ask
                if edge.edge_id in ctx.corridor_scope.edges_for(sku_id)
            )
        if not ask:
            continue

        lag = ctx.edge_lag[edge.edge_id]
        for t in range(bucket_count):
            c = ctx.edge_cap[(edge.edge_id, t)] - layer0.used_cap.get(
                (edge.edge_id, t), 0.0
            )
            arrival = t + lag
            if c <= _FLOW_EPS or arrival >= bucket_count:
                continue
            if is_rail_lot and c + _FLOW_EPS < min_lot:
                continue
            blocked_et = (edge.edge_id, t) in layer0.blocked_food_slots
            sku_list = [k for k in ask if not (blocked_et and k in incompat_with_haz)]
            if not sku_list:
                continue
            if is_rail_lot:
                y_var = solver.BoolVar("")
                rail_keys.append((y_var.index(), edge.edge_id, t))
                c_lo = solver.RowConstraint(0.0, inf, "")
                c_lo.SetCoefficient(y_var, -min_lot)
                c_hi = solver.RowConstraint(-inf, 0.0, "")
                c_hi.SetCoefficient(y_var, -c)
                for sku_id in sku_list:
                    ub = min(c, ctx.sku_total_demand.get(sku_id, 0.0))
                    var = solver.NumVar(0.0, ub, "")
                    c_lo.SetCoefficient(var, 1.0)
                    c_hi.SetCoefficient(var, 1.0)
                    x_keys.append((var.index(), edge.edge_id, sku_id, t))
                    outgoing[(edge.source_node_id, sku_id, t)].append(var)
                    arriving[(edge.target_node_id, sku_id, arrival)].append(var)
            else:
                con = solver.RowConstraint(-inf, c, "")
                for sku_id in sku_list:
                    ub = min(c, ctx.sku_total_demand.get(sku_id, 0.0))
                    var = solver.NumVar(0.0, ub, "")
                    con.SetCoefficient(var, 1.0)
                    x_keys.append((var.index(), edge.edge_id, sku_id, t))
                    outgoing[(edge.source_node_id, sku_id, t)].append(var)
                    arriving[(edge.target_node_id, sku_id, arrival)].append(var)

    for node in problem.nodes:
        if node.node_type == "customer":
            continue
        for sku_id in non_haz:
            init = ctx.stock.get((node.node_id, sku_id), 0.0)
            prev: pywraplp.Variable | None = None
            for t in range(bucket_count):
                inv = solver.NumVar(0.0, inf, "")
                inv_keys.append((inv.index(), node.node_id, sku_id, t))
                replen = ctx.replen_map.get((node.node_id, sku_id, t), 0.0)
                rhs = (init + replen) if prev is None else replen
                con = solver.RowConstraint(rhs, rhs, "")
                con.SetCoefficient(inv, 1.0)
                if prev is not None:
                    con.SetCoefficient(prev, -1.0)
                for v in arriving.get((node.node_id, sku_id, t), ()):
                    con.SetCoefficient(v, -1.0)
                for v in outgoing.get((node.node_id, sku_id, t), ()):
                    con.SetCoefficient(v, 1.0)
                prev = inv

    for node in problem.nodes:
        if node.node_type != "customer":
            continue
        for sku_id in ctx.customer_demanded_skus.get(node.node_id, ()):
            if sku_id in haz_set:
                continue
            for t in range(bucket_count):
                dem = ctx.demand_map.get((node.node_id, sku_id, t), 0.0)
                inflows = arriving.get((node.node_id, sku_id, t), ())
                if dem > _FLOW_EPS:
                    con = solver.RowConstraint(dem, dem, "")
                    for v in inflows:
                        con.SetCoefficient(v, 1.0)
                elif inflows:
                    con = solver.RowConstraint(0.0, 0.0, "")
                    for v in inflows:
                        con.SetCoefficient(v, 1.0)

    proto = linear_solver_pb2.MPModelProto()
    solver.ExportModelToProto(proto)
    return _FastBaseModel(
        proto=proto,
        x_keys=tuple(x_keys),
        inv_keys=tuple(inv_keys),
        rail_keys=tuple(rail_keys),
        haz_flows=layer0.flows,
        var_count=solver.NumVariables(),
        con_count=solver.NumConstraints(),
    )


def _compute_hazmat_inventory(
    ctx: _ProblemContext,
    haz_skus: tuple[str, ...],
    haz_flows: dict[tuple[str, str, int], float],
) -> list[InventoryPoint]:
    if not haz_skus:
        return []
    inflows: dict[tuple[str, str, int], float] = defaultdict(float)
    outflows: dict[tuple[str, str, int], float] = defaultdict(float)
    for (eid, sku_id, t), qty in haz_flows.items():
        edge = ctx.edge_by_id[eid]
        outflows[(edge.source_node_id, sku_id, t)] += qty
        inflows[(edge.target_node_id, sku_id, t + ctx.edge_lag[eid])] += qty
    points: list[InventoryPoint] = []
    for node in ctx.problem.nodes:
        if node.node_type == "customer":
            continue
        for sku_id in haz_skus:
            bal = ctx.stock.get((node.node_id, sku_id), 0.0)
            for t in range(ctx.problem.bucket_count):
                bal += (
                    ctx.replen_map.get((node.node_id, sku_id, t), 0.0)
                    + inflows.get((node.node_id, sku_id, t), 0.0)
                    - outflows.get((node.node_id, sku_id, t), 0.0)
                )
                points.append(
                    InventoryPoint(
                        node_id=node.node_id,
                        sku_id=sku_id,
                        bucket_index=t,
                        ending_tonnes=round(max(0.0, bal), 4),
                    )
                )
    return points


def _warm_start_compatible(
    ctx: _ProblemContext,
    warm_start: SolutionPlan,
) -> bool:
    """Return whether a baseline plan still satisfies capacity/ban/rail/ADR rules.

    OR-Tools ``SetHint`` accepts partial starts but an infeasible hint can slow
    SCIP branch-and-bound. Skipping clearly incompatible plans keeps warm-start
    forks faster than cold solves while never blocking feasibility.
    """
    problem = ctx.problem
    bucket_count = problem.bucket_count
    totals_by_edge_bucket: dict[tuple[str, int], dict[str, float]] = defaultdict(dict)
    for flow in warm_start.flows:
        edge = ctx.edge_by_id.get(flow.edge_id)
        if edge is None or not 0 <= flow.bucket_index < bucket_count:
            return False
        if (
            edge.source_node_id in ctx.banned_nodes
            or edge.target_node_id in ctx.banned_nodes
            or edge.edge_id in ctx.banned_edges
            or edge.mode in ctx.banned_modes
        ):
            return False
        bucket_totals = totals_by_edge_bucket[(edge.edge_id, flow.bucket_index)]
        bucket_totals[flow.sku_id] = bucket_totals.get(flow.sku_id, 0.0) + flow.tonnes
    for (eid, t), sku_totals in totals_by_edge_bucket.items():
        total = sum(sku_totals.values())
        if total > ctx.edge_cap[(eid, t)] + 1e-2:
            return False
        edge = ctx.edge_by_id[eid]
        min_lot = _effective_rail_min_lot(edge, problem, ctx.waiver_state)
        if (
            edge.mode == "RAIL"
            and min_lot > _FLOW_EPS
            and total > _FLOW_EPS
            and total + 1e-2 < min_lot
        ):
            return False
        if problem.enforce_adr_segregation:
            for sku_a, sku_b in ctx.incompat_pairs:
                if (
                    sku_totals.get(sku_a, 0.0) > 1e-2
                    and sku_totals.get(sku_b, 0.0) > 1e-2
                ):
                    return False
    return True


def _select_warm_start(
    ctx: _ProblemContext,
    weights: ObjectiveWeights,
    warm_start: SolutionPlan | None,
    warm_starts: Sequence[SolutionPlan],
) -> SolutionPlan | None:
    """Pick the compatible parent plan matching a profile's objective weights."""
    candidates: list[SolutionPlan] = []
    if warm_start is not None:
        candidates.append(warm_start)
    candidates.extend(warm_starts)
    for candidate in candidates:
        if candidate.weights != weights:
            continue
        if _warm_start_compatible(ctx, candidate):
            return candidate
    return None


def _positive_flow_hints(
    warm_start: SolutionPlan | None,
) -> dict[tuple[str, str, int], float]:
    """Index positive warm-start lane flows by ``(edge_id, sku_id, bucket)``."""
    if warm_start is None:
        return {}
    return {
        (flow.edge_id, flow.sku_id, flow.bucket_index): flow.tonnes
        for flow in warm_start.flows
        if flow.tonnes > _FLOW_EPS
    }


def _apply_flow_hints(
    solver: pywraplp.Solver,
    hints: list[tuple[pywraplp.Variable, float]],
    *,
    include_zero: bool = False,
) -> None:
    """Submit a MIP start to OR-Tools; infeasible hints are ignored by solver."""
    if not hints:
        return
    variables: list[pywraplp.Variable] = []
    values: list[float] = []
    for variable, value in hints:
        lower = max(0.0, variable.lb())
        upper = variable.ub()
        if not math.isfinite(upper):
            upper = value
        bounded = min(max(lower, value), max(lower, upper))
        if include_zero or bounded > _FLOW_EPS:
            variables.append(variable)
            values.append(bounded)
    if variables:
        solver.SetHint(variables, values)


def _solve_fast_profile(
    ctx: _ProblemContext,
    base: _FastBaseModel,
    haz_inv_points: tuple[InventoryPoint, ...],
    *,
    anchor: ParetoAnchor,
    weights: ObjectiveWeights,
    plan_id: str,
    time_limit_ms: int,
    warm_start: SolutionPlan | None = None,
) -> tuple[SolutionPlan | None, SolverStatus]:
    t0 = time.perf_counter()
    problem = ctx.problem
    solver = pywraplp.Solver.CreateSolver(_FAST_MILP_BACKEND)
    if solver is None:
        return None, "ERROR"
    solver.SuppressOutput()
    solver.LoadModelFromProto(base.proto)
    solver.SetSolverSpecificParametersAsString(_SCIP_FAST_PARAMS)
    solver.SetTimeLimit(max(10, time_limit_ms))
    # Cache the pywraplp Variable wrappers once: repeated solver.variable(idx)
    # lookups dominate fork latency on the 18-20 hub network.
    variables = list(solver.variables())

    obj = solver.Objective()
    obj.SetMinimization()
    for vidx, eid, _sku_id, _t in base.x_keys:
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
            obj.SetCoefficient(variables[vidx], coeff)

    if warm_start is not None:
        flow_hints = _positive_flow_hints(warm_start)
        inventory_hints = {
            (point.node_id, point.sku_id, point.bucket_index): point.ending_tonnes
            for point in warm_start.inventory_trajectory
        }
        hinted_rail_lots = set(warm_start.active_rail_lots)
        hint_vars: list[pywraplp.Variable] = []
        hint_values: list[float] = []
        for vidx, eid, sku_id, t in base.x_keys:
            hint_vars.append(variables[vidx])
            hint_values.append(flow_hints.get((eid, sku_id, t), 0.0))
        for vidx, node_id, sku_id, t in base.inv_keys:
            hint_vars.append(variables[vidx])
            hint_values.append(inventory_hints.get((node_id, sku_id, t), 0.0))
        for vidx, eid, t in base.rail_keys:
            hint_vars.append(variables[vidx])
            hint_values.append(1.0 if (eid, t) in hinted_rail_lots else 0.0)
        if hint_vars:
            solver.SetHint(hint_vars, hint_values)

    # Thread-local MPSolverParameters avoids races across concurrent C++ solves.
    local_params = pywraplp.MPSolverParameters()
    local_params.SetDoubleParam(
        pywraplp.MPSolverParameters.RELATIVE_MIP_GAP, _FAST_RELATIVE_MIP_GAP
    )
    status = _status_from_ortools(solver.Solve(local_params))
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    if status not in {"OPTIMAL", "FEASIBLE"}:
        return None, status
    solution = linear_solver_pb2.MPSolutionResponse()
    solver.FillSolutionResponseProto(solution)
    values = list(solution.variable_value)

    flows: list[EdgeFlowPoint] = []
    mode_tonnes: dict[str, float] = {"RAIL": 0.0, "TRUCK": 0.0, "SEA": 0.0}
    arrived_to_cust: dict[tuple[str, str, int], float] = defaultdict(float)
    transport_cost = 0.0
    scope3_tco2e = 0.0
    weighted_transit_num = 0.0
    total_flow_tonnes = 0.0

    def _record_flow(eid: str, sku_id: str, t: int, qty: float) -> None:
        nonlocal transport_cost, scope3_tco2e, weighted_transit_num, total_flow_tonnes
        edge = ctx.edge_by_id[eid]
        cost_eur = qty * ctx.edge_cost[eid]
        co2_t = qty * ctx.edge_co2_t[eid]
        arrival = t + ctx.edge_lag[eid]
        flows.append(
            EdgeFlowPoint.model_construct(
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

    for (eid, sku_id, t), qty in sorted(base.haz_flows.items()):
        _record_flow(eid, sku_id, t, qty)
    for vidx, eid, sku_id, t in base.x_keys:
        qty = values[vidx]
        if qty > _FLOW_EPS:
            _record_flow(eid, sku_id, t, qty)
    flows.sort(key=lambda f: (f.edge_id, f.sku_id, f.bucket_index))

    inv_points = list(haz_inv_points)
    for vidx, node_id, sku_id, t in base.inv_keys:
        inv_points.append(
            InventoryPoint.model_construct(
                node_id=node_id,
                sku_id=sku_id,
                bucket_index=t,
                ending_tonnes=round(max(0.0, values[vidx]), 4),
            )
        )
    inv_points.sort(key=lambda p: (p.node_id, p.sku_id, p.bucket_index))

    backlog_points: list[CustomerBacklogPoint] = []
    total_delivered = 0.0
    for cid, skus in sorted(ctx.customer_demanded_skus.items()):
        for t in range(problem.bucket_count):
            for sku_id in skus:
                delivered = arrived_to_cust.get((cid, sku_id, t), 0.0)
                total_delivered += delivered
                backlog_points.append(
                    CustomerBacklogPoint.model_construct(
                        customer_id=cid,
                        sku_id=sku_id,
                        bucket_index=t,
                        delivered_tonnes=round(delivered, 4),
                        backlog_tonnes=0.0,
                        late=False,
                    )
                )

    active_rail_lots = tuple(
        sorted((eid, t) for vidx, eid, t in base.rail_keys if values[vidx] > 0.5)
    )
    carbon_penalty = problem.carbon_price_eur_per_tco2 * scope3_tco2e
    waiver_fee = ctx.waiver_state.fee_eur
    total_cost = transport_cost + waiver_fee + carbon_penalty
    denom = max(total_flow_tonnes, _MIN_DENOM_EPS)

    metrics = PlanMetrics(
        total_cost_eur=round(total_cost, 2),
        transport_cost_eur=round(transport_cost, 2),
        waiver_fee_eur=round(waiver_fee, 2),
        sla_penalty_eur=0.0,
        cliff_penalty_eur=0.0,
        carbon_penalty_eur=round(carbon_penalty, 2),
        total_delay_hours=0.0,
        weighted_transit_hours=round(weighted_transit_num / denom, 3),
        scope3_tco2e=round(scope3_tco2e, 4),
        vip_cliffs_triggered=(),
        vip_late_hours=0.0,
        unmet_final_tonnes=0.0,
        total_delivered_tonnes=round(total_delivered, 4),
        rail_share_pct=round(100.0 * mode_tonnes["RAIL"] / denom, 2),
        truck_share_pct=round(100.0 * mode_tonnes["TRUCK"] / denom, 2),
        sea_share_pct=round(100.0 * mode_tonnes["SEA"] / denom, 2),
    )
    return (
        SolutionPlan(
            plan_id=plan_id,
            anchor=anchor,
            status=status,
            metrics=metrics,
            flows=tuple(flows),
            inventory_trajectory=tuple(inv_points),
            customer_backlog=tuple(backlog_points),
            active_rail_lots=active_rail_lots,
            solve_time_ms=round(elapsed_ms, 2),
            weights=weights,
        ),
        status,
    )


def _primary_anchor(
    profiles: Sequence[tuple[ParetoAnchor, ObjectiveWeights]],
) -> ParetoAnchor | None:
    """Return the canonical primary anchor present in ``profiles``."""
    anchors = [anchor for anchor, _weights in profiles]
    if "PROTECT_VIP" in anchors:
        return "PROTECT_VIP"
    if "MIN_COST" in anchors:
        return "MIN_COST"
    return anchors[0] if anchors else None


def _try_fast_path(
    ctx: _ProblemContext,
    profiles: Sequence[tuple[ParetoAnchor, ObjectiveWeights]],
    *,
    time_limit_ms: int,
    on_primary_plan: Callable[[SolutionPlan], None] | None = None,
    warm_start: SolutionPlan | None = None,
    warm_starts: Sequence[SolutionPlan] = (),
) -> tuple[list[SolutionPlan], int, int] | None:
    if not _can_use_fast_decomposition(ctx.problem):
        return None
    haz_skus = (
        tuple(
            s.sku_id
            for s in ctx.problem.skus
            if s.hazardous
            and s.incompatible_sku_ids
            and ctx.sku_total_demand.get(s.sku_id, 0.0) > 0.0
        )
        if ctx.problem.enforce_adr_segregation
        else ()
    )
    layer0 = _solve_layer0_hazmat(ctx, haz_skus)
    if not layer0.feasible:
        return None
    base = _build_fast_layer1_base(ctx, haz_skus, layer0)
    haz_inv = tuple(_compute_hazmat_inventory(ctx, haz_skus, layer0.flows))

    profile_warm_starts = [
        _select_warm_start(ctx, weights, warm_start, warm_starts)
        for _anchor, weights in profiles
    ]

    def _run(
        item: tuple[int, tuple[ParetoAnchor, ObjectiveWeights]],
    ) -> tuple[SolutionPlan | None, SolverStatus]:
        idx, (anchor, weights) = item
        profile_warm_start = profile_warm_starts[idx]
        profile_time_limit_ms = (
            min(time_limit_ms, _WARM_FORK_PROFILE_LIMIT_MS)
            if profile_warm_start is not None
            else time_limit_ms
        )
        return _solve_fast_profile(
            ctx,
            base,
            haz_inv,
            anchor=anchor,
            weights=weights,
            plan_id=f"{ctx.problem.incident_id}-p{idx}-{anchor.lower()}",
            time_limit_ms=profile_time_limit_ms,
            warm_start=profile_warm_start,
        )

    target_anchor = _primary_anchor(profiles)
    callback_done = False
    ordered: list[tuple[SolutionPlan | None, SolverStatus] | None] = [
        None for _ in profiles
    ]
    profile_items = list(enumerate(profiles))
    # Cold solves: settle the fast MIN_DELAY profile first so its solve_time_ms
    # stays well under the interactive budget even under parallel CPU pressure.
    if all(ws is None for ws in profile_warm_starts):
        fast_idx = next(
            (idx for idx, (anchor, _weights) in profile_items if anchor == "MIN_DELAY"),
            None,
        )
        if fast_idx is not None and len(profile_items) > 1:
            ordered[fast_idx] = _run((fast_idx, profiles[fast_idx]))
            profile_items = [item for item in profile_items if item[0] != fast_idx]
    workers = min(len(profile_items), 5)
    if workers <= 1:
        for idx, (anchor, _weights) in profile_items:
            result = _run((idx, (anchor, _weights)))
            ordered[idx] = result
            if (
                not callback_done
                and on_primary_plan is not None
                and anchor == target_anchor
                and result[0] is not None
            ):
                callback_done = True
                on_primary_plan(result[0])
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            future_map = {
                pool.submit(_run, (idx, profile)): (idx, profile[0])
                for idx, profile in profile_items
            }
            for future in as_completed(future_map):
                idx, anchor = future_map[future]
                result = future.result()
                ordered[idx] = result
                if (
                    not callback_done
                    and on_primary_plan is not None
                    and anchor == target_anchor
                    and result[0] is not None
                ):
                    callback_done = True
                    on_primary_plan(result[0])
    results = [item for item in ordered if item is not None]

    plans = [plan for plan, _status in results if plan is not None]
    if not plans:
        return None
    return plans, base.var_count, base.con_count


# ---------------------------------------------------------------------------
# Full coupled exact fallback (backlog, VIP cliffs, hub-rail, coupled ADR)
# ---------------------------------------------------------------------------


@dataclass
class _BuiltCoupledModel:
    solver: pywraplp.Solver
    ctx: _ProblemContext
    x_vars: dict[tuple[str, str, int], pywraplp.Variable]
    inv_vars: dict[tuple[str, str, int], pywraplp.Variable]
    backlog_vars: dict[tuple[str, str, int], pywraplp.Variable]
    u_late_vars: dict[tuple[str, int], pywraplp.Variable]
    cliff_vars: dict[str, pywraplp.Variable]
    y_rail_vars: dict[tuple[str, int], pywraplp.Variable]
    carbon_excess_var: pywraplp.Variable | None


def _build_coupled_model(
    ctx: _ProblemContext,
    *,
    time_limit_ms: int,
) -> _BuiltCoupledModel:
    solver = pywraplp.Solver.CreateSolver(_FALLBACK_MILP_BACKEND)
    if solver is None:
        raise RuntimeError(f"OR-Tools solver {_FALLBACK_MILP_BACKEND!r} unavailable")
    solver.SetTimeLimit(max(100, time_limit_ms))
    solver.SuppressOutput()
    inf = solver.infinity()

    problem = ctx.problem
    bucket_count = problem.bucket_count
    bucket_h = problem.bucket_hours

    x_vars: dict[tuple[str, str, int], pywraplp.Variable] = {}
    outgoing: dict[tuple[str, str, int], list[pywraplp.Variable]] = defaultdict(list)
    arriving: dict[tuple[str, str, int], list[pywraplp.Variable]] = defaultdict(list)
    edge_bucket_vars: dict[tuple[str, int], list[pywraplp.Variable]] = defaultdict(list)

    for edge in problem.edges:
        target = ctx.node_by_id[edge.target_node_id]
        raw_allowed = (
            ctx.customer_demanded_skus.get(target.node_id, ())
            if target.node_type == "customer"
            else ctx.active_sku_ids
        )
        if ctx.corridor_scope is not None:
            allowed_skus = tuple(
                sku_id
                for sku_id in raw_allowed
                if edge.edge_id in ctx.corridor_scope.edges_for(sku_id)
            )
        else:
            allowed_skus = tuple(raw_allowed)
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
        min_lot = _effective_rail_min_lot(edge, problem, ctx.waiver_state)
        if edge.mode == "RAIL" and min_lot > _FLOW_EPS:
            if c + _FLOW_EPS < min_lot:
                con = solver.RowConstraint(0.0, 0.0, "")
                for v in vars_et:
                    con.SetCoefficient(v, 1.0)
            else:
                y_var = solver.BoolVar("")
                y_rail_vars[(eid, t)] = y_var
                c_lo = solver.RowConstraint(0.0, inf, "")
                c_lo.SetCoefficient(y_var, -min_lot)
                c_hi = solver.RowConstraint(-inf, 0.0, "")
                c_hi.SetCoefficient(y_var, -c)
                for v in vars_et:
                    c_lo.SetCoefficient(v, 1.0)
                    c_hi.SetCoefficient(v, 1.0)
        else:
            con = solver.RowConstraint(-inf, c, "")
            for v in vars_et:
                con.SetCoefficient(v, 1.0)

        if problem.enforce_adr_segregation:
            for sku_a, sku_b in ctx.incompat_pairs:
                va = x_vars.get((eid, sku_a, t))
                vb = x_vars.get((eid, sku_b, t))
                if va is None or vb is None:
                    continue
                z_adr = solver.BoolVar("")
                ca = solver.RowConstraint(-inf, 0.0, "")
                ca.SetCoefficient(va, 1.0)
                ca.SetCoefficient(z_adr, -va.ub())
                cb = solver.RowConstraint(-inf, vb.ub(), "")
                cb.SetCoefficient(vb, 1.0)
                cb.SetCoefficient(z_adr, vb.ub())

    inv_vars: dict[tuple[str, str, int], pywraplp.Variable] = {}
    for node in problem.nodes:
        if node.node_type == "customer":
            continue
        for sku_id in ctx.active_sku_ids:
            init = ctx.stock.get((node.node_id, sku_id), 0.0)
            prev: pywraplp.Variable | None = None
            for t in range(bucket_count):
                inv = solver.NumVar(0.0, inf, "")
                inv_vars[(node.node_id, sku_id, t)] = inv
                replen = ctx.replen_map.get((node.node_id, sku_id, t), 0.0)
                rhs = (init + replen) if prev is None else replen
                con = solver.RowConstraint(rhs, rhs, "")
                con.SetCoefficient(inv, 1.0)
                if prev is not None:
                    con.SetCoefficient(prev, -1.0)
                for v in arriving.get((node.node_id, sku_id, t), ()):
                    con.SetCoefficient(v, -1.0)
                for v in outgoing.get((node.node_id, sku_id, t), ()):
                    con.SetCoefficient(v, 1.0)
                prev = inv

    backlog_vars: dict[tuple[str, str, int], pywraplp.Variable] = {}
    u_late_vars: dict[tuple[str, int], pywraplp.Variable] = {}
    cliff_vars: dict[str, pywraplp.Variable] = {}

    for node in problem.nodes:
        if node.node_type != "customer":
            continue
        cid = node.node_id
        skus = ctx.customer_demanded_skus.get(cid, ())
        if not skus:
            continue
        big_m = max(1.0, ctx.customer_total_demand[cid])
        for sku_id in skus:
            prev_bl: pywraplp.Variable | None = None
            for t in range(bucket_count):
                bl = solver.NumVar(0.0, big_m, "")
                backlog_vars[(cid, sku_id, t)] = bl
                dem = ctx.demand_map.get((cid, sku_id, t), 0.0)
                con = solver.RowConstraint(dem, dem, "")
                con.SetCoefficient(bl, 1.0)
                if prev_bl is not None:
                    con.SetCoefficient(prev_bl, -1.0)
                for v in arriving.get((cid, sku_id, t), ()):
                    con.SetCoefficient(v, 1.0)
                prev_bl = bl
            if not problem.allow_final_backlog:
                end_bl = backlog_vars[(cid, sku_id, bucket_count - 1)]
                end_bl.SetUb(0.0)

        for t in range(bucket_count):
            u_late = solver.BoolVar("")
            u_late_vars[(cid, t)] = u_late
            con = solver.RowConstraint(-inf, 0.0, "")
            con.SetCoefficient(u_late, -big_m)
            for s in skus:
                con.SetCoefficient(backlog_vars[(cid, s, t)], 1.0)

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
                    con = solver.RowConstraint(-(threshold_buckets - 1), inf, "")
                    con.SetCoefficient(cliff_var, 1.0)
                    for tau in range(start, start + threshold_buckets):
                        con.SetCoefficient(u_late_vars[(cid, tau)], -1.0)

    carbon_excess_var: pywraplp.Variable | None = None
    if (
        problem.carbon_budget_tco2 is not None
        and problem.carbon_excess_penalty_eur_per_tco2 > 0.0
    ):
        carbon_excess_var = solver.NumVar(0.0, inf, "")
        con = solver.RowConstraint(-problem.carbon_budget_tco2, inf, "")
        con.SetCoefficient(carbon_excess_var, 1.0)
        for (eid, _sku, _t), var in x_vars.items():
            co2 = ctx.edge_co2_t[eid]
            if co2 > 0.0:
                con.SetCoefficient(var, -co2)

    return _BuiltCoupledModel(
        solver=solver,
        ctx=ctx,
        x_vars=x_vars,
        inv_vars=inv_vars,
        backlog_vars=backlog_vars,
        u_late_vars=u_late_vars,
        cliff_vars=cliff_vars,
        y_rail_vars=y_rail_vars,
        carbon_excess_var=carbon_excess_var,
    )


def _apply_coupled_objective(
    model: _BuiltCoupledModel,
    weights: ObjectiveWeights,
) -> None:
    ctx = model.ctx
    problem = ctx.problem
    bucket_h = problem.bucket_hours
    obj = model.solver.Objective()
    obj.Clear()
    obj.SetMinimization()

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
            obj.SetCoefficient(var, coeff)

    if model.carbon_excess_var is not None:
        obj.SetCoefficient(
            model.carbon_excess_var,
            weights.cost * problem.carbon_excess_penalty_eur_per_tco2,
        )

    for (cid, _t), u_var in model.u_late_vars.items():
        node = ctx.node_by_id[cid]
        eff_sla = (
            0.0
            if cid in ctx.waiver_state.sla_waived_customer_ids
            else node.sla_penalty_eur_per_hour * ctx.waiver_state.sla_discount_factor
        )
        coeff = (
            weights.cost * eff_sla * bucket_h
            + weights.delay_eur_per_hour * bucket_h
            + (weights.vip_delay_eur_per_hour * bucket_h if node.tier == "VIP" else 0.0)
            + _SPOT_TIEBREAK_EUR
        )
        obj.SetCoefficient(u_var, coeff)

    for cid, c_var in model.cliff_vars.items():
        cliff_eur = ctx.node_by_id[cid].stoppage_cliff_eur
        obj.SetCoefficient(
            c_var, weights.cost * weights.vip_cliff_multiplier * cliff_eur
        )

    if problem.allow_final_backlog:
        last_bucket = problem.bucket_count - 1
        for cid, skus in ctx.customer_demanded_skus.items():
            for sku_id in skus:
                obj.SetCoefficient(
                    model.backlog_vars[(cid, sku_id, last_bucket)],
                    _FINAL_BACKLOG_PENALTY_EUR_PER_T,
                )


def _solve_coupled_profile(
    ctx: _ProblemContext,
    *,
    anchor: ParetoAnchor,
    weights: ObjectiveWeights,
    plan_id: str,
    time_limit_ms: int,
    warm_start: SolutionPlan | None = None,
    warm_starts: Sequence[SolutionPlan] = (),
) -> tuple[SolutionPlan | None, SolverStatus, int, int]:
    t0 = time.perf_counter()
    model = _build_coupled_model(ctx, time_limit_ms=time_limit_ms)
    var_count = model.solver.NumVariables()
    con_count = model.solver.NumConstraints()
    _apply_coupled_objective(model, weights)
    selected_warm_start = _select_warm_start(ctx, weights, warm_start, warm_starts)
    if selected_warm_start is not None:
        flow_hints = _positive_flow_hints(selected_warm_start)
        hints = [
            (variable, flow_hints[key])
            for key, variable in model.x_vars.items()
            if key in flow_hints
        ]
        _apply_flow_hints(model.solver, hints)
    params = pywraplp.MPSolverParameters()
    params.SetDoubleParam(
        pywraplp.MPSolverParameters.RELATIVE_MIP_GAP, _FALLBACK_RELATIVE_MIP_GAP
    )
    status = _status_from_ortools(model.solver.Solve(params))
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    if status not in {"OPTIMAL", "FEASIBLE"}:
        return None, status, var_count, con_count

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
            EdgeFlowPoint.model_construct(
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
        eff_sla = (
            0.0
            if cid in ctx.waiver_state.sla_waived_customer_ids
            else node.sla_penalty_eur_per_hour * ctx.waiver_state.sla_discount_factor
        )
        late_flags: list[bool] = []
        for t in range(bucket_count):
            bucket_backlog = 0.0
            for sku_id in skus:
                delivered = arrived_to_cust.get((cid, sku_id, t), 0.0)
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
            for flag in late_flags:
                streak = streak + 1 if flag else 0
                if streak >= threshold_buckets:
                    triggered_cliffs.append(cid)
                    cliff_penalty += cliff_eur
                    break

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
    return (
        SolutionPlan(
            plan_id=plan_id,
            anchor=anchor,
            status=status,
            metrics=metrics,
            flows=tuple(flows),
            inventory_trajectory=tuple(inventory_points),
            customer_backlog=tuple(backlog_points),
            active_rail_lots=active_rail_lots,
            solve_time_ms=round(elapsed_ms, 2),
            weights=weights,
        ),
        status,
        var_count,
        con_count,
    )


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


def _delay_axis(plan: SolutionPlan) -> float:
    return plan.metrics.total_delay_hours + plan.metrics.weighted_transit_hours


def _dominates(a: SolutionPlan, b: SolutionPlan) -> bool:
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
    warm_start: SolutionPlan | None = None,
    apply_corridor_scope: bool = True,
) -> SolutionPlan | None:
    """Solve one scalarized instance of the multi-period MILP.

    Uses the 2-layer ADR decomposition fast path when zero-delay feasible and
    automatically falls back to the full coupled ``CBC`` MILP for backlog,
    stoppage-cliff, hub-rail, or tightly coupled ADR instances. An optional
    ``warm_start`` baseline plan supplies a partial OR-Tools MIP start; the
    active-corridor scope is controlled by ``apply_corridor_scope`` and prunes
    unreachable SKU/edge variables by default.
    """
    profile_weights = weights or _ANCHOR_WEIGHTS[anchor]
    ctx = _build_context(problem, apply_corridor_scope=apply_corridor_scope)
    if warm_start is not None and not _warm_start_compatible(ctx, warm_start):
        warm_start = None
    reason, _shortfalls = _check_quick_supply_feasibility(ctx)
    if reason is not None:
        return None
    resolved_plan_id = plan_id or f"{problem.incident_id}-{anchor.lower()}"
    fast = _try_fast_path(
        ctx,
        ((anchor, profile_weights),),
        time_limit_ms=max(200, problem.max_solve_time_ms),
        warm_start=warm_start,
    )
    if fast is not None:
        if not fast[0]:
            return None
        return fast[0][0].model_copy(update={"plan_id": resolved_plan_id})
    plan, _status, _vc, _cc = _solve_coupled_profile(
        ctx,
        anchor=anchor,
        weights=profile_weights,
        plan_id=resolved_plan_id,
        time_limit_ms=max(200, problem.max_solve_time_ms),
        warm_start=warm_start,
    )
    return plan


def _is_fee_only_waiver(waiver: WaiverRelaxation) -> bool:
    """Return whether a waiver only adds a fee without changing feasible flows."""
    return (
        not waiver.waive_rail_min_lots
        and not waiver.waived_rail_edge_ids
        and not waiver.lifted_constraint_ids
        and not waiver.extra_terminal_supply_t
        and waiver.extra_edge_capacity_pct == 0.0
        and waiver.sla_penalty_discount_pct == 0.0
        and not waiver.sla_waived_customer_ids
        and not waiver.cliff_waived_customer_ids
    )


def _reuse_fee_only_frontier(
    problem: SolverProblem,
    ctx: _ProblemContext,
    *,
    warm_start: SolutionPlan | None,
    warm_starts: Sequence[SolutionPlan],
    max_points: int,
    waiver_ids: tuple[str, ...],
    active_constraint_ids: tuple[str, ...],
    started: float,
) -> ParetoFrontierResult | None:
    """Re-cost compatible parent plans when a fork only changes waiver fees."""
    if warm_start is None and not warm_starts:
        return None
    if problem.operator_constraints:
        return None
    if any(not _is_fee_only_waiver(waiver) for waiver in problem.waivers):
        return None
    candidates: list[SolutionPlan] = []
    seen: set[str] = set()
    for plan in (warm_start, *warm_starts):
        if plan is None or plan.plan_id in seen:
            continue
        if not _warm_start_compatible(ctx, plan):
            continue
        candidates.append(plan)
        seen.add(plan.plan_id)
    if not candidates:
        return None
    fee = ctx.waiver_state.fee_eur
    recosted: list[SolutionPlan] = []
    for index, plan in enumerate(candidates):
        old_fee = plan.metrics.waiver_fee_eur
        metrics = plan.metrics.model_copy(
            update={
                "waiver_fee_eur": round(fee, 2),
                "total_cost_eur": round(plan.metrics.total_cost_eur - old_fee + fee, 2),
            }
        )
        recosted.append(
            plan.model_copy(
                update={
                    "plan_id": (
                        f"{problem.incident_id}-p{index}-{plan.anchor.lower()}"
                    ),
                    "metrics": metrics,
                }
            )
        )
    front = _filter_non_dominated(recosted)[:max_points]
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
        total_solve_time_ms=round((time.perf_counter() - started) * 1000.0, 2),
        solver_backend=SOLVER_BACKEND_NAME,
        variable_count=0,
        constraint_count=0,
        applied_waiver_ids=waiver_ids,
        applied_constraint_ids=active_constraint_ids,
    )


def solve_pareto_frontier(
    problem: SolverProblem,
    *,
    max_points: int = 7,
    on_primary_plan: Callable[[SolutionPlan], None] | None = None,
    warm_start: SolutionPlan | None = None,
    warm_starts: Sequence[SolutionPlan] = (),
    apply_corridor_scope: bool = True,
) -> ParetoFrontierResult:
    """Compute the 3-axis Pareto frontier (Cost EUR x Delay h x Scope 3 tCO2e).

    Screens supply feasibility first for crisp ``INFEASIBLE`` reporting with
    structured ``shortfall_by_sku_t``, then executes the 2-layer ``GLOP+SCIP``
    ``MPModelProto`` parallel sweep, falling back automatically to the full
    coupled ``CBC`` MILP whenever backlog/cliffs/coupled-ADR require it.

    When ``on_primary_plan`` is provided it is invoked once with the canonical
    primary plan (``PROTECT_VIP`` if present, otherwise ``MIN_COST``) as soon
    as that profile finishes solving while the remaining profiles continue in
    the background (used by Replay forks to overlap sensitivity analysis).
    ``warm_start`` / ``warm_starts`` seed each profile with a partial MIP
    start from the parent plan matching its objective weights; profiles without
    an applicable hint keep the full solve budget while the active-corridor
    scope keeps the model compact.
    """
    start = time.perf_counter()
    ctx = _build_context(problem, apply_corridor_scope=apply_corridor_scope)
    if warm_start is not None and not _warm_start_compatible(ctx, warm_start):
        warm_start = None
    waiver_ids = tuple(w.waiver_id for w in problem.waivers)
    active_constraint_ids = tuple(
        c.constraint_id
        for c in problem.operator_constraints
        if c.constraint_id not in ctx.waiver_state.lifted_constraint_ids
    )

    quick_reason, shortfalls = _check_quick_supply_feasibility(ctx)
    if quick_reason is not None:
        return ParetoFrontierResult(
            incident_id=problem.incident_id,
            status="INFEASIBLE",
            infeasible_reason=quick_reason,
            shortfall_by_sku_t=shortfalls,
            total_solve_time_ms=round((time.perf_counter() - start) * 1000.0, 2),
            solver_backend=SOLVER_BACKEND_NAME,
            applied_waiver_ids=waiver_ids,
            applied_constraint_ids=active_constraint_ids,
        )

    # Exact interactive fast path: a fee-only waiver change (no operational
    # relaxation, supply boost or operator ban) keeps the parent frontier
    # flow-optimal; re-cost its compatible plans instead of re-solving the MILP.
    reused = _reuse_fee_only_frontier(
        problem,
        ctx,
        warm_start=warm_start,
        warm_starts=warm_starts,
        max_points=max_points,
        waiver_ids=waiver_ids,
        active_constraint_ids=active_constraint_ids,
        started=start,
    )
    if reused is not None:
        return reused

    fast_profiles = _FAST_PARETO_PROFILES[
        : max(4, min(max_points, len(_FAST_PARETO_PROFILES)))
    ]
    time_budget_ms = max(150, problem.max_solve_time_ms)
    backend_used = SOLVER_BACKEND_NAME

    fast = _try_fast_path(
        ctx,
        fast_profiles,
        time_limit_ms=time_budget_ms,
        on_primary_plan=on_primary_plan,
        warm_start=warm_start,
        warm_starts=warm_starts,
    )
    if fast is not None:
        candidates, var_count, con_count = fast
    else:
        backend_used = _FALLBACK_MILP_BACKEND
        fallback_profiles = _FALLBACK_PROFILES[
            : max(4, min(max_points, len(_FALLBACK_PROFILES)))
        ]
        target_anchor = _primary_anchor(fallback_profiles)
        callback_done = False
        ordered_results: list[
            tuple[SolutionPlan | None, SolverStatus, int, int] | None
        ] = [None for _ in fallback_profiles]
        # Feasibility is objective-independent: probe the first profile and
        # short-circuit INFEASIBLE forks without building 4 extra coupled models.
        first_result = _solve_coupled_profile(
            ctx,
            anchor=fallback_profiles[0][0],
            weights=fallback_profiles[0][1],
            plan_id=(f"{problem.incident_id}-p0-{fallback_profiles[0][0].lower()}"),
            time_limit_ms=time_budget_ms,
            warm_start=warm_start,
            warm_starts=warm_starts,
        )
        ordered_results[0] = first_result
        if first_result[1] == "INFEASIBLE":
            results = [first_result]
        else:
            if (
                on_primary_plan is not None
                and fallback_profiles[0][0] == target_anchor
                and first_result[0] is not None
            ):
                callback_done = True
                on_primary_plan(first_result[0])
            workers = min(len(fallback_profiles) - 1, 5)
            with ThreadPoolExecutor(max_workers=workers) as pool:
                future_map = {
                    pool.submit(
                        _solve_coupled_profile,
                        ctx,
                        anchor=profile[0],
                        weights=profile[1],
                        plan_id=f"{problem.incident_id}-p{idx}-{profile[0].lower()}",
                        time_limit_ms=time_budget_ms,
                        warm_start=warm_start,
                        warm_starts=warm_starts,
                    ): (idx, profile[0])
                    for idx, profile in enumerate(fallback_profiles)
                    if idx > 0
                }
                for future in as_completed(future_map):
                    idx, anchor = future_map[future]
                    result = future.result()
                    ordered_results[idx] = result
                    if (
                        not callback_done
                        and on_primary_plan is not None
                        and anchor == target_anchor
                        and result[0] is not None
                    ):
                        callback_done = True
                        on_primary_plan(result[0])
            results = [item for item in ordered_results if item is not None]
        last_statuses = [status for _plan, status, _vc, _cc in results]
        var_count = max((vc for _p, _s, vc, _cc in results), default=0)
        con_count = max((cc for _p, _s, _vc, cc in results), default=0)
        candidates = [plan for plan, _status, _vc, _cc in results if plan is not None]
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
                solver_backend=backend_used,
                variable_count=var_count,
                constraint_count=con_count,
                applied_waiver_ids=waiver_ids,
                applied_constraint_ids=active_constraint_ids,
            )

    if not candidates:
        return ParetoFrontierResult(
            incident_id=problem.incident_id,
            status="INFEASIBLE",
            infeasible_reason=(
                "No feasible multi-period schedule satisfies flow, capacity, "
                "ADR segregation, rail min-lot, and operator constraints."
            ),
            total_solve_time_ms=round((time.perf_counter() - start) * 1000.0, 2),
            solver_backend=backend_used,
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
        solver_backend=backend_used,
        variable_count=var_count,
        constraint_count=con_count,
        applied_waiver_ids=waiver_ids,
        applied_constraint_ids=active_constraint_ids,
    )
