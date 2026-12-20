"""Pure Dual Shadow Prices and IIS sensitivity extractor (D17, D19).

Extracts mathematically grounded bottlenecks from feasible MILP schedules
and irreducible conflicting constraint sets (IIS) from ``INFEASIBLE``
problems using pure Python and ``OR-Tools`` (``GLOP`` simplex LP with exact
MILP fallback for purely combinatorial ADR/rail-lot conflicts).

* **Feasible plans (``extract_shadow_prices``):** Fixes active rail lots and
  late/cliff backlog structure from ``SolutionPlan``, locks ADR segregation
  on occupied ``(edge, bucket)`` slots (unused lanes remain relaxed in the ADR
  dimension, so duals remain valid lower bounds), solves the restricted LP with
  ``GLOP``, records raw simplex dual multipliers (EUR/unit), and checks
  directional right-hand-side savings on top candidates so dual degeneracy
  never inflates bottleneck rankings.
* **Infeasible problems (``extract_iis``):** Short-circuits the elastic LP when
  ``allow_final_backlog=True`` (backlog absorbs unmet demand by construction),
  otherwise solves a time-expanded elastic relaxation LP to compute minimum
  ``SKU`` shortfall totals (with a small monotone penalty concentrating
  depletion into later ``T+NNh`` buckets), then runs a deterministic deletion
  filter over disruptions, operator bans, weather closures (grouped under
  ``WEATHER-SEA-CLOSURE``), and — using status-aware MILP checks so timeouts
  never drop necessary constraints — ADR/rail-lot rules for LP-feasible
  combinatorial conflicts.
"""

from __future__ import annotations

import time
from collections import defaultdict
from dataclasses import dataclass
from typing import Literal

from ortools.linear_solver import pywraplp
from pydantic import BaseModel, ConfigDict, Field

from .models import (
    DomainEdge,
    DomainNode,
    SolutionPlan,
    SolverProblem,
    TransportMode,
)
from .solver import (
    compute_edge_bucket_capacity,
    solve_pareto_frontier,
    solve_single,
)

_FROZEN = ConfigDict(frozen=True, extra="forbid")
_LP_BACKEND = "GLOP"
_EPS = 1e-6
_DUAL_EPS = 1e-4
_SHORTFALL_PENALTY_BASE = 1_000_000.0
_FINAL_BACKLOG_PENALTY_EUR_PER_T = 250_000.0
_COST_TIEBREAK_SCALE = 1e-4
_MAX_FD_VERIFY = 20
_WEATHER_CLOSURE_ID = "WEATHER-SEA-CLOSURE"
_ADR_CONSTRAINT_ID = "ADR-SEGREGATION"
_RAIL_MIN_LOT_ID = "RAIL-MIN-LOTS"

ConstraintCategory = Literal[
    "edge_capacity",
    "rail_min_lot",
    "terminal_supply",
    "hub_supply",
    "customer_demand",
    "disruption",
    "operator_constraint",
    "weather_closure",
    "adr_segregation",
]
SensitivityStatus = Literal["FEASIBLE", "INFEASIBLE", "ERROR"]
ShortfallUnit = Literal["tonne", "lot"]


class BindingBottleneck(BaseModel):
    """Ranked binding constraint with marginal shadow price in EUR/unit."""

    model_config = _FROZEN

    constraint_id: str = Field(min_length=1)
    category: ConstraintCategory
    shadow_price_eur_per_unit: float = Field(ge=0.0)
    raw_dual_value: float
    unit: ShortfallUnit = "tonne"
    edge_id: str | None = None
    node_id: str | None = None
    sku_id: str | None = None
    mode: TransportMode | None = None
    bucket_index: int | None = Field(default=None, ge=0)
    bucket_label: str | None = None
    source_constraint_id: str | None = None
    current_rhs: float
    slack: float = 0.0
    is_binding: bool = True
    description: str = ""


class ElasticShortfall(BaseModel):
    """Unmet customer demand cell produced by elastic LP relaxation."""

    model_config = _FROZEN

    customer_id: str = Field(min_length=1)
    sku_id: str = Field(min_length=1)
    bucket_index: int = Field(ge=0)
    bucket_label: str = Field(min_length=1)
    deficit_tonnes: float = Field(gt=0.0)


class IISConflict(BaseModel):
    """Minimal Irreducible Inconsistent Subsystem (IIS) and elastic deficits."""

    model_config = _FROZEN

    constraint_ids: tuple[str, ...]
    constraint_kinds: dict[str, str]
    total_shortfall_tonnes: float = Field(ge=0.0)
    shortfall_by_sku_t: dict[str, float]
    shortfall_by_sku_bucket: dict[str, dict[str, float]]
    shortfall_entries: tuple[ElasticShortfall, ...]
    relaxation_candidates: tuple[str, ...]
    explanation: str


class SensitivityReport(BaseModel):
    """Complete sensitivity analysis emitted for feasible or infeasible runs."""

    model_config = _FROZEN

    incident_id: str = Field(min_length=1)
    plan_id: str | None = None
    status: SensitivityStatus
    lp_objective_eur: float | None = None
    binding_bottlenecks: tuple[BindingBottleneck, ...] = ()
    top_by_category: dict[ConstraintCategory, tuple[BindingBottleneck, ...]] = Field(
        default_factory=dict
    )
    iis: IISConflict | None = None
    analysis_time_ms: float = Field(ge=0.0)


@dataclass(frozen=True)
class _SensContext:
    problem: SolverProblem
    node_by_id: dict[str, DomainNode]
    edge_by_id: dict[str, DomainEdge]
    active_sku_ids: tuple[str, ...]
    incompat_pairs: tuple[tuple[str, str], ...]
    banned_nodes: frozenset[str]
    banned_edges: frozenset[str]
    banned_modes: frozenset[str]
    lifted_constraint_ids: frozenset[str]
    waive_all_rail_min_lots: bool
    waived_rail_edge_ids: frozenset[str]
    extra_edge_capacity_pct: float
    sla_discount_factor: float
    cliff_waived_customer_ids: frozenset[str]
    stock: dict[tuple[str, str], float]
    replen_map: dict[tuple[str, str, int], float]
    demand_map: dict[tuple[str, str, int], float]
    customer_demanded_skus: dict[str, tuple[str, ...]]
    edge_cost: dict[str, float]
    edge_co2_t: dict[str, float]
    edge_lag: dict[str, int]
    edge_cap: dict[tuple[str, int], float]


@dataclass(frozen=True)
class _ConstraintMeta:
    constraint: pywraplp.RowConstraint
    constraint_id: str
    category: ConstraintCategory
    direction: Literal["ub", "lb", "eq_supply", "demand"]
    raw_dual: float
    raw_shadow: float
    edge_id: str | None = None
    node_id: str | None = None
    sku_id: str | None = None
    mode: TransportMode | None = None
    bucket_index: int | None = None
    source_constraint_id: str | None = None
    current_rhs: float = 0.0
    slack: float = 0.0
    description: str = ""


def _bucket_label(bucket_index: int, bucket_hours: int) -> str:
    return f"T+{bucket_index * bucket_hours:02d}h"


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


def _build_sens_context(problem: SolverProblem) -> _SensContext:
    node_by_id = {n.node_id: n for n in problem.nodes}
    edge_by_id = {e.edge_id: e for e in problem.edges}

    waive_all_rail = False
    waived_rail_edges: set[str] = set()
    lifted_constraints: set[str] = set()
    extra_cap_pct = 0.0
    sla_discount = 0.0
    cliff_waived: set[str] = set()
    stock: dict[tuple[str, str], float] = defaultdict(float)

    for entry in problem.initial_inventory:
        stock[(entry.node_id, entry.sku_id)] += entry.quantity_t
    for waiver in problem.waivers:
        if waiver.waive_rail_min_lots:
            waive_all_rail = True
        waived_rail_edges.update(waiver.waived_rail_edge_ids)
        lifted_constraints.update(waiver.lifted_constraint_ids)
        extra_cap_pct = max(extra_cap_pct, waiver.extra_edge_capacity_pct)
        sla_discount = max(sla_discount, waiver.sla_penalty_discount_pct)
        cliff_waived.update(waiver.cliff_waived_customer_ids)
        for nid, sku_map in waiver.extra_terminal_supply_t.items():
            for sid, tonnes in sku_map.items():
                if tonnes > 0.0:
                    stock[(nid, sid)] += tonnes

    banned_nodes: set[str] = set()
    banned_edges: set[str] = set()
    banned_modes: set[str] = set()
    for constraint in problem.operator_constraints:
        if constraint.constraint_id in lifted_constraints:
            continue
        if constraint.kind == "ban_node":
            banned_nodes.add(constraint.target_id)
        elif constraint.kind == "ban_edge":
            banned_edges.add(constraint.target_id)
        elif constraint.kind == "ban_mode":
            banned_modes.add(constraint.target_id)

    demand_map: dict[tuple[str, str, int], float] = defaultdict(float)
    sku_demand: dict[str, float] = defaultdict(float)
    cust_skus: dict[str, set[str]] = defaultdict(set)
    for dem in problem.demands:
        demand_map[(dem.customer_id, dem.sku_id, dem.bucket_index)] += dem.quantity_t
        sku_demand[dem.sku_id] += dem.quantity_t
        cust_skus[dem.customer_id].add(dem.sku_id)
    active_sku_ids = tuple(
        s.sku_id for s in problem.skus if sku_demand.get(s.sku_id, 0.0) > 0.0
    )
    customer_demanded_skus = {
        cid: tuple(sorted(skus)) for cid, skus in cust_skus.items()
    }

    replen_map: dict[tuple[str, str, int], float] = defaultdict(float)
    for rep in problem.replenishments:
        replen_map[(rep.node_id, rep.sku_id, rep.bucket_index)] += rep.quantity_t

    frozen_bn = frozenset(banned_nodes)
    frozen_be = frozenset(banned_edges)
    frozen_bm = frozenset(banned_modes)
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
            banned_nodes=frozen_bn,
            banned_edges=frozen_be,
            banned_modes=frozen_bm,
            extra_edge_capacity_pct=extra_cap_pct,
        )
        for e in problem.edges
        for t in range(problem.bucket_count)
    }

    return _SensContext(
        problem=problem,
        node_by_id=node_by_id,
        edge_by_id=edge_by_id,
        active_sku_ids=active_sku_ids,
        incompat_pairs=_incompatible_pairs(problem),
        banned_nodes=frozen_bn,
        banned_edges=frozen_be,
        banned_modes=frozen_bm,
        lifted_constraint_ids=frozenset(lifted_constraints),
        waive_all_rail_min_lots=waive_all_rail,
        waived_rail_edge_ids=frozenset(waived_rail_edges),
        extra_edge_capacity_pct=extra_cap_pct,
        sla_discount_factor=max(0.0, 1.0 - sla_discount / 100.0),
        cliff_waived_customer_ids=frozenset(cliff_waived),
        stock=dict(stock),
        replen_map=dict(replen_map),
        demand_map=dict(demand_map),
        customer_demanded_skus=customer_demanded_skus,
        edge_cost=edge_cost,
        edge_co2_t=edge_co2_t,
        edge_lag=edge_lag,
        edge_cap=edge_cap,
    )


def _effective_rail_min_lot(ctx: _SensContext, edge: DomainEdge) -> float:
    if edge.mode != "RAIL" or not ctx.problem.enforce_rail_min_lots:
        return 0.0
    if ctx.waive_all_rail_min_lots or edge.edge_id in ctx.waived_rail_edge_ids:
        return 0.0
    return edge.min_lot_tonnes or 0.0


def _classify_edge_closure(
    ctx: _SensContext,
    edge: DomainEdge,
    bucket: int,
) -> tuple[ConstraintCategory, str | None, str]:
    """Identify the primary cause behind a zero-capacity or reduced lane."""
    problem = ctx.problem
    for constraint in problem.operator_constraints:
        if constraint.constraint_id in ctx.lifted_constraint_ids:
            continue
        hit = (
            (
                constraint.kind == "ban_node"
                and constraint.target_id in {edge.source_node_id, edge.target_node_id}
            )
            or (constraint.kind == "ban_edge" and constraint.target_id == edge.edge_id)
            or (constraint.kind == "ban_mode" and constraint.target_id == edge.mode)
        )
        if hit:
            return (
                "operator_constraint",
                constraint.constraint_id,
                f"Operator constraint {constraint.constraint_id} blocks {edge.edge_id}",
            )

    if edge.is_sea_closed_by_weather():
        return (
            "weather_closure",
            _WEATHER_CLOSURE_ID,
            f"Open-Meteo storm/wind closes SEA lane {edge.edge_id}",
        )

    for disruption in problem.disruptions:
        if not (disruption.start_bucket <= bucket < disruption.end_bucket):
            continue
        hit = (
            edge.source_node_id in disruption.disrupted_node_ids
            or edge.target_node_id in disruption.disrupted_node_ids
            or edge.edge_id in disruption.disrupted_edge_ids
            or edge.mode in disruption.disrupted_modes
        )
        if hit and disruption.capacity_loss_pct >= 100.0 - _EPS:
            return (
                "disruption",
                disruption.disruption_id,
                f"Disruption {disruption.disruption_id} closes {edge.edge_id}",
            )
        if hit:
            return (
                "edge_capacity",
                disruption.disruption_id,
                f"Disruption {disruption.disruption_id} reduces {edge.edge_id}",
            )

    return "edge_capacity", None, f"Lane capacity limit on {edge.edge_id}"


def _edge_unit_cost(ctx: _SensContext, edge_id: str) -> float:
    return (
        ctx.edge_cost[edge_id]
        + ctx.problem.carbon_price_eur_per_tco2 * ctx.edge_co2_t[edge_id]
    )


def _active_skus_by_edge_bucket(
    plan: SolutionPlan,
) -> dict[tuple[str, int], set[str]]:
    active: dict[tuple[str, int], set[str]] = defaultdict(set)
    for flow in plan.flows:
        if flow.tonnes > _EPS:
            active[(flow.edge_id, flow.bucket_index)].add(flow.sku_id)
    return active


def _verify_marginal_saving(
    lp: pywraplp.Solver,
    obj: pywraplp.Objective,
    base_obj: float,
    meta: _ConstraintMeta,
) -> float:
    """Measure exact directional objective saving for a 1-unit relaxation.

    In degenerate network-flow LPs, a zero-RHS constraint can carry a nonzero
    optimal simplex dual multiplier whose true right-hand-side derivative is
    zero. Checking the actual 1-unit perturbation keeps rankings honest.
    """
    con = meta.constraint
    old_lb = con.lb()
    old_ub = con.ub()
    try:
        if meta.direction == "ub":
            con.SetUb(old_ub + 1.0)
        elif meta.direction == "lb":
            con.SetLb(max(0.0, old_lb - 1.0))
        elif meta.direction == "eq_supply":
            con.SetBounds(old_lb + 1.0, old_ub + 1.0)
        else:
            return meta.raw_shadow
        status = lp.Solve()
        if status != pywraplp.Solver.OPTIMAL:
            return 0.0
        saving = max(0.0, base_obj - obj.Value())
        return saving
    finally:
        con.SetBounds(old_lb, old_ub)


def _group_by_category(
    bottlenecks: tuple[BindingBottleneck, ...],
    *,
    per_category: int = 5,
) -> dict[ConstraintCategory, tuple[BindingBottleneck, ...]]:
    grouped: dict[ConstraintCategory, list[BindingBottleneck]] = defaultdict(list)
    for item in bottlenecks:
        bucket = grouped[item.category]
        if len(bucket) < per_category:
            bucket.append(item)
    return {cat: tuple(items) for cat, items in sorted(grouped.items())}


def extract_shadow_prices(
    problem: SolverProblem,
    plan: SolutionPlan,
    *,
    top_k: int = 25,
    min_shadow_price: float = 1e-2,
    include_demand_duals: bool = False,
    deduplicate_by_resource: bool = True,
    verify_degeneracy: bool = True,
) -> SensitivityReport:
    """Extract marginal dual shadow prices (EUR/unit) for a feasible plan.

    Fixes active rail lots and customer late/cliff structure from ``plan`` and
    locks ADR segregation on ``(edge, bucket)`` slots occupied by the incumbent
    (unused lanes stay relaxed in the ADR dimension, so duals are valid lower
    bounds). Solves the restricted LP with ``GLOP``. Positive
    ``shadow_price_eur_per_unit`` on capacity, rail min-lot, supply, closure,
    or ADR rows equals the marginal EUR saved by relaxing that constraint by
    one unit.
    """
    t0 = time.perf_counter()
    ctx = _build_sens_context(problem)
    lp = pywraplp.Solver.CreateSolver(_LP_BACKEND)
    if lp is None:
        return SensitivityReport(
            incident_id=problem.incident_id,
            plan_id=plan.plan_id,
            status="ERROR",
            analysis_time_ms=round((time.perf_counter() - t0) * 1000.0, 2),
        )
    lp.SuppressOutput()
    inf = lp.infinity()
    bucket_count = problem.bucket_count
    bucket_h = problem.bucket_hours
    active_rail = set(plan.active_rail_lots)
    plan_skus_et = _active_skus_by_edge_bucket(plan)
    allow_backlog = problem.allow_final_backlog or plan.metrics.total_delay_hours > _EPS

    # Track incompatible SKU locks derived from the incumbent plan.
    adr_blocked: dict[tuple[str, int], set[str]] = defaultdict(set)
    if problem.enforce_adr_segregation:
        for (eid, t), skus_here in plan_skus_et.items():
            for sku_a, sku_b in ctx.incompat_pairs:
                if sku_a in skus_here and sku_b not in skus_here:
                    adr_blocked[(eid, t)].add(sku_b)
                elif sku_b in skus_here and sku_a not in skus_here:
                    adr_blocked[(eid, t)].add(sku_a)

    x_vars: dict[tuple[str, str, int], pywraplp.Variable] = {}
    outgoing: dict[tuple[str, str, int], list[pywraplp.Variable]] = defaultdict(list)
    arriving: dict[tuple[str, str, int], list[pywraplp.Variable]] = defaultdict(list)
    candidates: list[_ConstraintMeta] = []

    for edge in problem.edges:
        tgt = ctx.node_by_id[edge.target_node_id]
        allowed_skus = (
            ctx.customer_demanded_skus.get(tgt.node_id, ())
            if tgt.node_type == "customer"
            else ctx.active_sku_ids
        )
        if not allowed_skus:
            continue
        lag = ctx.edge_lag[edge.edge_id]
        min_lot = _effective_rail_min_lot(ctx, edge)
        for t in range(bucket_count):
            arrival = t + lag
            if arrival >= bucket_count:
                continue
            cap = ctx.edge_cap[(edge.edge_id, t)]
            is_rail_lot = edge.mode == "RAIL" and min_lot > _EPS
            is_rail_active = is_rail_lot and (edge.edge_id, t) in active_rail

            if cap <= _EPS:
                eff_ub = 0.0
                category, source_id, desc = _classify_edge_closure(ctx, edge, t)
                con_id = f"{category}:{source_id or edge.edge_id}:{edge.edge_id}:t{t}"
            elif is_rail_lot and not is_rail_active:
                eff_ub = 0.0
                category = "rail_min_lot"
                source_id = f"RAIL-MIN-LOT-{edge.edge_id}"
                desc = (
                    f"RAIL min-lot {min_lot:.0f}t locks out {edge.edge_id} "
                    f"at {_bucket_label(t, bucket_h)}"
                )
                con_id = f"rail_min_lot:{edge.edge_id}:t{t}"
            else:
                eff_ub = cap
                category, source_id, desc = _classify_edge_closure(ctx, edge, t)
                con_id = f"cap:{edge.edge_id}:t{t}"

            cap_con = lp.RowConstraint(-inf, eff_ub, "")
            candidates.append(
                _ConstraintMeta(
                    constraint=cap_con,
                    constraint_id=con_id,
                    category=category,
                    direction="ub",
                    raw_dual=0.0,
                    raw_shadow=0.0,
                    edge_id=edge.edge_id,
                    node_id=edge.source_node_id,
                    mode=edge.mode,
                    bucket_index=t,
                    source_constraint_id=source_id,
                    current_rhs=eff_ub,
                    description=desc,
                )
            )

            lo_con: pywraplp.RowConstraint | None = None
            if is_rail_active and cap >= min_lot - _EPS:
                lo_con = lp.RowConstraint(min_lot, inf, "")
                candidates.append(
                    _ConstraintMeta(
                        constraint=lo_con,
                        constraint_id=f"rail_min_lot_floor:{edge.edge_id}:t{t}",
                        category="rail_min_lot",
                        direction="lb",
                        raw_dual=0.0,
                        raw_shadow=0.0,
                        edge_id=edge.edge_id,
                        node_id=edge.source_node_id,
                        mode=edge.mode,
                        bucket_index=t,
                        source_constraint_id=f"RAIL-MIN-LOT-{edge.edge_id}",
                        current_rhs=min_lot,
                        description=(
                            f"Active RAIL min-lot floor {min_lot:.0f}t on "
                            f"{edge.edge_id} at {_bucket_label(t, bucket_h)}"
                        ),
                    )
                )

            blocked_skus = adr_blocked.get((edge.edge_id, t), set())
            for sku_id in allowed_skus:
                var = lp.NumVar(0.0, inf, "")
                cap_con.SetCoefficient(var, 1.0)
                if lo_con is not None:
                    lo_con.SetCoefficient(var, 1.0)
                if sku_id in blocked_skus:
                    adr_con = lp.RowConstraint(-inf, 0.0, "")
                    adr_con.SetCoefficient(var, 1.0)
                    candidates.append(
                        _ConstraintMeta(
                            constraint=adr_con,
                            constraint_id=f"adr:{edge.edge_id}:{sku_id}:t{t}",
                            category="adr_segregation",
                            direction="ub",
                            raw_dual=0.0,
                            raw_shadow=0.0,
                            edge_id=edge.edge_id,
                            node_id=edge.source_node_id,
                            sku_id=sku_id,
                            mode=edge.mode,
                            bucket_index=t,
                            source_constraint_id=_ADR_CONSTRAINT_ID,
                            current_rhs=0.0,
                            description=(
                                f"ADR Class 3 segregation blocks {sku_id} on "
                                f"{edge.edge_id} at {_bucket_label(t, bucket_h)}"
                            ),
                        )
                    )
                x_vars[(edge.edge_id, sku_id, t)] = var
                outgoing[(edge.source_node_id, sku_id, t)].append(var)
                arriving[(edge.target_node_id, sku_id, arrival)].append(var)

    # Inventory conservation constraints at terminals and hubs.
    for node in problem.nodes:
        if node.node_type == "customer":
            continue
        cat: ConstraintCategory = (
            "terminal_supply" if node.node_type == "terminal" else "hub_supply"
        )
        for sku_id in ctx.active_sku_ids:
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
                candidates.append(
                    _ConstraintMeta(
                        constraint=con,
                        constraint_id=f"supply:{node.node_id}:{sku_id}:t{t}",
                        category=cat,
                        direction="eq_supply",
                        raw_dual=0.0,
                        raw_shadow=0.0,
                        node_id=node.node_id,
                        sku_id=sku_id,
                        bucket_index=t,
                        current_rhs=rhs,
                        description=(
                            f"Available {sku_id} supply at {node.node_id} "
                            f"({_bucket_label(t, bucket_h)})"
                        ),
                    )
                )
                prev = inv

    # Customer demand constraints (optionally with fixed backlog structure).
    late_lookup: dict[tuple[str, str, int], bool] = {
        (pt.customer_id, pt.sku_id, pt.bucket_index): pt.late
        for pt in plan.customer_backlog
    }
    final_backlog_vars: list[pywraplp.Variable] = []
    for node in problem.nodes:
        if node.node_type != "customer":
            continue
        cid = node.node_id
        for sku_id in ctx.customer_demanded_skus.get(cid, ()):
            prev_bl: pywraplp.Variable | None = None
            for t in range(bucket_count):
                dem = ctx.demand_map.get((cid, sku_id, t), 0.0)
                if allow_backlog:
                    bl_ub = (
                        inf
                        if (
                            late_lookup.get((cid, sku_id, t), False)
                            or (problem.allow_final_backlog and t == bucket_count - 1)
                        )
                        else 0.0
                    )
                    bl = lp.NumVar(0.0, bl_ub, "")
                    if problem.allow_final_backlog and t == bucket_count - 1:
                        final_backlog_vars.append(bl)
                    con = lp.RowConstraint(dem, dem, "")
                    con.SetCoefficient(bl, 1.0)
                    if prev_bl is not None:
                        con.SetCoefficient(prev_bl, -1.0)
                    for v in arriving.get((cid, sku_id, t), ()):
                        con.SetCoefficient(v, 1.0)
                    prev_bl = bl
                else:
                    con = lp.RowConstraint(dem, dem, "")
                    for v in arriving.get((cid, sku_id, t), ()):
                        con.SetCoefficient(v, 1.0)
                if include_demand_duals and dem > _EPS:
                    candidates.append(
                        _ConstraintMeta(
                            constraint=con,
                            constraint_id=f"demand:{cid}:{sku_id}:t{t}",
                            category="customer_demand",
                            direction="demand",
                            raw_dual=0.0,
                            raw_shadow=0.0,
                            node_id=cid,
                            sku_id=sku_id,
                            bucket_index=t,
                            current_rhs=dem,
                            description=(
                                f"Demand of {dem:.1f}t {sku_id} at {cid} "
                                f"({_bucket_label(t, bucket_h)})"
                            ),
                        )
                    )

    obj = lp.Objective()
    obj.SetMinimization()
    for (eid, _sku, _t), var in x_vars.items():
        coeff = _edge_unit_cost(ctx, eid)
        if coeff > 0.0:
            obj.SetCoefficient(var, coeff)
    for bl_var in final_backlog_vars:
        obj.SetCoefficient(bl_var, _FINAL_BACKLOG_PENALTY_EUR_PER_T)

    raw_status = lp.Solve()
    if raw_status != pywraplp.Solver.OPTIMAL:
        return SensitivityReport(
            incident_id=problem.incident_id,
            plan_id=plan.plan_id,
            status="INFEASIBLE"
            if raw_status == pywraplp.Solver.INFEASIBLE
            else "ERROR",
            analysis_time_ms=round((time.perf_counter() - t0) * 1000.0, 2),
        )

    base_obj = obj.Value()

    # Harvest raw simplex duals BEFORE any bound perturbation.
    nonzero_meta: list[_ConstraintMeta] = []
    for meta in candidates:
        dual = float(meta.constraint.dual_value())
        if meta.direction == "ub":
            shadow = -dual
        elif meta.direction == "lb":
            shadow = dual
        elif meta.direction == "eq_supply":
            shadow = -dual
        else:
            shadow = dual
        if shadow <= max(min_shadow_price, _DUAL_EPS):
            continue
        nonzero_meta.append(
            _ConstraintMeta(
                constraint=meta.constraint,
                constraint_id=meta.constraint_id,
                category=meta.category,
                direction=meta.direction,
                raw_dual=dual,
                raw_shadow=shadow,
                edge_id=meta.edge_id,
                node_id=meta.node_id,
                sku_id=meta.sku_id,
                mode=meta.mode,
                bucket_index=meta.bucket_index,
                source_constraint_id=meta.source_constraint_id,
                current_rhs=meta.current_rhs,
                description=meta.description,
            )
        )

    nonzero_meta.sort(key=lambda m: (-m.raw_shadow, m.constraint_id))

    # Optional deduplication before finite-difference verification keeps both
    # runtime (<15 ms extra) and top-K diversity crisp.
    seen_resources: set[tuple[str, str | None, str | None, str | None, str | None]] = (
        set()
    )
    filtered_meta: list[_ConstraintMeta] = []
    for meta in nonzero_meta:
        if deduplicate_by_resource:
            key = (
                meta.category,
                meta.edge_id,
                meta.node_id,
                meta.sku_id,
                meta.source_constraint_id,
            )
            if key in seen_resources:
                continue
            seen_resources.add(key)
        filtered_meta.append(meta)
        if len(filtered_meta) >= max(top_k, _MAX_FD_VERIFY):
            break

    # Prioritise overall top candidates plus up to 2 leaders per category so
    # finite-difference verification stays fast (~45 ms) without losing coverage
    # of rail_min_lot / adr_segregation / disruption categories.
    fd_selected: set[str] = set()
    if verify_degeneracy:
        per_cat_count: dict[ConstraintCategory, int] = defaultdict(int)
        for meta in filtered_meta:
            if len(fd_selected) >= _MAX_FD_VERIFY:
                break
            if per_cat_count[meta.category] < 2:
                fd_selected.add(meta.constraint_id)
                per_cat_count[meta.category] += 1
        for meta in filtered_meta:
            if len(fd_selected) >= _MAX_FD_VERIFY:
                break
            fd_selected.add(meta.constraint_id)

    bottlenecks: list[BindingBottleneck] = []
    for meta in filtered_meta:
        if meta.constraint_id in fd_selected and meta.direction != "demand":
            shadow = _verify_marginal_saving(lp, obj, base_obj, meta)
        else:
            shadow = meta.raw_shadow
        if shadow < min_shadow_price:
            continue
        bl = (
            _bucket_label(meta.bucket_index, bucket_h)
            if meta.bucket_index is not None
            else None
        )
        bottlenecks.append(
            BindingBottleneck(
                constraint_id=meta.constraint_id,
                category=meta.category,
                shadow_price_eur_per_unit=round(shadow, 4),
                raw_dual_value=round(meta.raw_dual, 4),
                unit="tonne",
                edge_id=meta.edge_id,
                node_id=meta.node_id,
                sku_id=meta.sku_id,
                mode=meta.mode,
                bucket_index=meta.bucket_index,
                bucket_label=bl,
                source_constraint_id=meta.source_constraint_id,
                current_rhs=round(meta.current_rhs, 4),
                slack=0.0,
                is_binding=True,
                description=meta.description,
            )
        )

    bottlenecks.sort(key=lambda b: (-b.shadow_price_eur_per_unit, b.constraint_id))
    kept = tuple(bottlenecks[:top_k])
    return SensitivityReport(
        incident_id=problem.incident_id,
        plan_id=plan.plan_id,
        status="FEASIBLE",
        lp_objective_eur=round(base_obj, 2),
        binding_bottlenecks=kept,
        top_by_category=_group_by_category(kept),
        iis=None,
        analysis_time_ms=round((time.perf_counter() - t0) * 1000.0, 2),
    )


def _solve_elastic_lp(
    problem: SolverProblem,
) -> tuple[
    bool, tuple[ElasticShortfall, ...], dict[str, float], dict[str, dict[str, float]]
]:
    """Solve time-expanded elastic relaxation LP with slack on customer demand."""
    ctx = _build_sens_context(problem)
    lp = pywraplp.Solver.CreateSolver(_LP_BACKEND)
    if lp is None:
        raise RuntimeError(f"OR-Tools solver {_LP_BACKEND!r} unavailable")
    lp.SuppressOutput()
    inf = lp.infinity()
    bucket_count = problem.bucket_count
    bucket_h = problem.bucket_hours

    x_vars: dict[tuple[str, str, int], pywraplp.Variable] = {}
    outgoing: dict[tuple[str, str, int], list[pywraplp.Variable]] = defaultdict(list)
    arriving: dict[tuple[str, str, int], list[pywraplp.Variable]] = defaultdict(list)

    for edge in problem.edges:
        tgt = ctx.node_by_id[edge.target_node_id]
        allowed_skus = (
            ctx.customer_demanded_skus.get(tgt.node_id, ())
            if tgt.node_type == "customer"
            else ctx.active_sku_ids
        )
        if not allowed_skus:
            continue
        lag = ctx.edge_lag[edge.edge_id]
        for t in range(bucket_count):
            cap = ctx.edge_cap[(edge.edge_id, t)]
            arrival = t + lag
            if cap <= _EPS or arrival >= bucket_count:
                continue
            cap_con = lp.RowConstraint(-inf, cap, "")
            for sku_id in allowed_skus:
                var = lp.NumVar(0.0, inf, "")
                cap_con.SetCoefficient(var, 1.0)
                x_vars[(edge.edge_id, sku_id, t)] = var
                outgoing[(edge.source_node_id, sku_id, t)].append(var)
                arriving[(edge.target_node_id, sku_id, arrival)].append(var)

    for node in problem.nodes:
        if node.node_type == "customer":
            continue
        for sku_id in ctx.active_sku_ids:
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

    slack_vars: dict[tuple[str, str, int], pywraplp.Variable] = {}
    for node in problem.nodes:
        if node.node_type != "customer":
            continue
        cid = node.node_id
        for sku_id in ctx.customer_demanded_skus.get(cid, ()):
            for t in range(bucket_count):
                dem = ctx.demand_map.get((cid, sku_id, t), 0.0)
                if dem <= _EPS:
                    continue
                s_var = lp.NumVar(0.0, dem, "")
                slack_vars[(cid, sku_id, t)] = s_var
                con = lp.RowConstraint(dem, inf, "")
                con.SetCoefficient(s_var, 1.0)
                for v in arriving.get((cid, sku_id, t), ()):
                    con.SetCoefficient(v, 1.0)

    obj = lp.Objective()
    obj.SetMinimization()
    for (eid, _sku, _t), var in x_vars.items():
        obj.SetCoefficient(var, _COST_TIEBREAK_SCALE * _edge_unit_cost(ctx, eid))
    # Slightly higher penalty on earlier buckets concentrates depletion deficits
    # into the later buckets where buffer stock actually runs dry.
    for (_cid, _sku, t), s_var in slack_vars.items():
        obj.SetCoefficient(s_var, _SHORTFALL_PENALTY_BASE + (bucket_count - t))

    status = lp.Solve()
    if status != pywraplp.Solver.OPTIMAL:
        return False, (), {}, {}

    entries: list[ElasticShortfall] = []
    by_sku: dict[str, float] = defaultdict(float)
    by_sku_bucket: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    total_deficit = 0.0

    for (cid, sku_id, t), s_var in sorted(slack_vars.items()):
        deficit = float(s_var.solution_value())
        if deficit <= _EPS:
            continue
        total_deficit += deficit
        label = _bucket_label(t, bucket_h)
        entries.append(
            ElasticShortfall(
                customer_id=cid,
                sku_id=sku_id,
                bucket_index=t,
                bucket_label=label,
                deficit_tonnes=round(deficit, 4),
            )
        )
        by_sku[sku_id] += deficit
        by_sku_bucket[sku_id][label] += deficit

    feasible = total_deficit <= _EPS
    flat_sku = {k: round(v, 3) for k, v in sorted(by_sku.items()) if v > _EPS}
    nested_sku = {
        sku: {lbl: round(val, 3) for lbl, val in sorted(buckets.items()) if val > _EPS}
        for sku, buckets in sorted(by_sku_bucket.items())
    }
    return feasible, tuple(entries), flat_sku, nested_sku


def _with_active_constraints(
    problem: SolverProblem,
    active_ids: frozenset[str],
) -> SolverProblem:
    """Build a copy of ``problem`` keeping only constraints in ``active_ids``."""
    disruptions = tuple(d for d in problem.disruptions if d.disruption_id in active_ids)
    op_constraints = tuple(
        c for c in problem.operator_constraints if c.constraint_id in active_ids
    )
    edges = problem.edges
    if _WEATHER_CLOSURE_ID not in active_ids:
        edges = tuple(
            e.model_copy(update={"wave_height_m": None, "wind_gusts_kmh": None})
            if e.is_sea_closed_by_weather()
            else e
            for e in problem.edges
        )
    enforce_adr = problem.enforce_adr_segregation and _ADR_CONSTRAINT_ID in active_ids
    enforce_rail = problem.enforce_rail_min_lots and _RAIL_MIN_LOT_ID in active_ids
    return problem.model_copy(
        update={
            "disruptions": disruptions,
            "operator_constraints": op_constraints,
            "edges": edges,
            "enforce_adr_segregation": enforce_adr,
            "enforce_rail_min_lots": enforce_rail,
        }
    )


def extract_iis(
    problem: SolverProblem,
    *,
    max_milp_time_ms: int = 1500,
) -> IISConflict | None:
    """Compute minimal IIS and elastic ``(SKU, bucket)`` shortfalls if infeasible.

    Returns ``None`` if ``problem`` is feasible (or if the MILP status oracle
    cannot prove infeasibility due to ``TIMEOUT``/``ERROR``).

    Universe semantics:
    * Candidate constraints are active disruptions, unlifted operator
      constraints, weather-closed SEA lanes (grouped into one synthetic
      ``WEATHER-SEA-CLOSURE`` id), and — for LP-feasible integer conflicts —
      ``ADR-SEGREGATION`` and ``RAIL-MIN-LOTS``.
    * When ``allow_final_backlog=True``, demand deficits are absorbed by final
      backlog by construction, so the elastic shortfall LP is skipped and only
      status-aware MILP infeasibility is checked.
    * In the elastic LP, SKU totals (``shortfall_by_sku_t``) are canonical
      minimums; per-bucket splits (``shortfall_by_sku_bucket``) concentrate
      depletion into later ``T+NNh`` buckets via a small monotone penalty.
    * If no relaxable disruption/operator/weather constraint exists (data-only
      shortfall), ``constraint_ids`` and ``relaxation_candidates`` are empty
      and ``explanation`` notes that added supply or capacity is required.
    """
    if problem.allow_final_backlog:
        lp_feasible = True
        entries: tuple[ElasticShortfall, ...] = ()
        by_sku: dict[str, float] = {}
        by_sku_bucket: dict[str, dict[str, float]] = {}
    else:
        lp_feasible, entries, by_sku, by_sku_bucket = _solve_elastic_lp(problem)

    waived_lifted = {
        cid for waiver in problem.waivers for cid in waiver.lifted_constraint_ids
    }
    kind_map: dict[str, str] = {}
    ordered_ids: list[str] = []

    for disr in problem.disruptions:
        kind_map[disr.disruption_id] = "disruption"
        ordered_ids.append(disr.disruption_id)
    for op in problem.operator_constraints:
        if op.constraint_id in waived_lifted:
            continue
        kind_map[op.constraint_id] = op.kind
        ordered_ids.append(op.constraint_id)
    if any(e.is_sea_closed_by_weather() for e in problem.edges):
        kind_map[_WEATHER_CLOSURE_ID] = "weather_closure"
        ordered_ids.append(_WEATHER_CLOSURE_ID)

    all_ids = tuple(ordered_ids)

    if not lp_feasible:
        # Fast deletion filter using GLOP elastic LP (~3-6 ms per probe).
        kept: list[str] = list(all_ids)
        for candidate in all_ids:
            trial = frozenset(cid for cid in kept if cid != candidate)
            trial_prob = _with_active_constraints(problem, trial)
            trial_feasible, _, _, _ = _solve_elastic_lp(trial_prob)
            if not trial_feasible:
                kept = [cid for cid in kept if cid != candidate]
        iis_ids = tuple(sorted(kept))
        total_shortfall = round(sum(e.deficit_tonnes for e in entries), 3)
        sku_summary = ", ".join(
            f"{sku}: -{gap:.2f}t" for sku, gap in sorted(by_sku.items())
        )
        if iis_ids:
            explanation = (
                f"Minimal conflicting set ({', '.join(iis_ids)}) causes "
                f"{total_shortfall:.2f}t unmet demand ({sku_summary}). "
                "Lifting any single constraint in the IIS restores LP feasibility."
            )
        else:
            explanation = (
                "Structural supply/capacity shortfall with no active disruption, "
                f"operator, or weather constraints: {total_shortfall:.2f}t unmet "
                f"demand ({sku_summary}). Adding supply or lane capacity is required."
            )
        return IISConflict(
            constraint_ids=iis_ids,
            constraint_kinds={cid: kind_map[cid] for cid in iis_ids},
            total_shortfall_tonnes=total_shortfall,
            shortfall_by_sku_t=by_sku,
            shortfall_by_sku_bucket=by_sku_bucket,
            shortfall_entries=entries,
            relaxation_candidates=iis_ids,
            explanation=explanation,
        )

    # Continuous LP is feasible (or backlog is allowed); use status-aware MILP
    # checks so TIMEOUT/ERROR is never conflated with proven INFEASIBLE.
    probe_prob = problem.model_copy(
        update={"max_solve_time_ms": max(1500, max_milp_time_ms)}
    )
    initial_status = solve_pareto_frontier(probe_prob, max_points=4).status
    if initial_status != "INFEASIBLE":
        return None

    comb_ids = list(all_ids)
    if problem.enforce_adr_segregation:
        kind_map[_ADR_CONSTRAINT_ID] = "adr_segregation"
        comb_ids.append(_ADR_CONSTRAINT_ID)
    if problem.enforce_rail_min_lots:
        kind_map[_RAIL_MIN_LOT_ID] = "rail_min_lot"
        comb_ids.append(_RAIL_MIN_LOT_ID)

    kept_comb = list(comb_ids)
    unverified_probe = False
    for candidate in comb_ids:
        trial = frozenset(cid for cid in kept_comb if cid != candidate)
        trial_prob = _with_active_constraints(probe_prob, trial)
        trial_status = solve_pareto_frontier(trial_prob, max_points=4).status
        if trial_status == "INFEASIBLE":
            kept_comb = [cid for cid in kept_comb if cid != candidate]
        elif trial_status not in {"OPTIMAL", "FEASIBLE"}:
            # Conservative soundness: keep candidate if probe did not prove status.
            unverified_probe = True
    iis_ids = tuple(sorted(kept_comb))
    if unverified_probe:
        explanation = (
            f"Continuous flow LP is feasible, but MILP conflict set "
            f"({', '.join(iis_ids)}) is infeasible. One or more relaxation "
            "probes timed out, so this set may be a superset of a minimal IIS."
        )
    else:
        explanation = (
            f"Continuous flow LP is feasible, but combinatorial rules in minimal IIS "
            f"({', '.join(iis_ids)}) make the MILP infeasible. Relaxing any single "
            "member restores feasibility."
        )
    return IISConflict(
        constraint_ids=iis_ids,
        constraint_kinds={cid: kind_map[cid] for cid in iis_ids},
        total_shortfall_tonnes=0.0,
        shortfall_by_sku_t={},
        shortfall_by_sku_bucket={},
        shortfall_entries=(),
        relaxation_candidates=iis_ids,
        explanation=explanation,
    )


def analyze_sensitivity(
    problem: SolverProblem,
    plan: SolutionPlan | None = None,
    *,
    top_k: int = 25,
    min_shadow_price: float = 1e-2,
    include_demand_duals: bool = False,
    deduplicate_by_resource: bool = True,
    verify_degeneracy: bool = True,
) -> SensitivityReport:
    """Run shadow-price extraction for feasible plans or IIS extraction otherwise."""
    t0 = time.perf_counter()
    if plan is not None:
        return extract_shadow_prices(
            problem,
            plan,
            top_k=top_k,
            min_shadow_price=min_shadow_price,
            include_demand_duals=include_demand_duals,
            deduplicate_by_resource=deduplicate_by_resource,
            verify_degeneracy=verify_degeneracy,
        )
    iis = extract_iis(problem)
    if iis is not None:
        return SensitivityReport(
            incident_id=problem.incident_id,
            plan_id=None,
            status="INFEASIBLE",
            iis=iis,
            analysis_time_ms=round((time.perf_counter() - t0) * 1000.0, 2),
        )
    solved = solve_single(problem, anchor="MIN_COST")
    if solved is None:
        return SensitivityReport(
            incident_id=problem.incident_id,
            plan_id=None,
            status="ERROR",
            analysis_time_ms=round((time.perf_counter() - t0) * 1000.0, 2),
        )
    return extract_shadow_prices(
        problem,
        solved,
        top_k=top_k,
        min_shadow_price=min_shadow_price,
        include_demand_duals=include_demand_duals,
        deduplicate_by_resource=deduplicate_by_resource,
        verify_degeneracy=verify_degeneracy,
    )
