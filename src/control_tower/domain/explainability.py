"""Deterministic "Why this plan?" explainability for MILP plans (D22, D25).

Builds a pure, zero-EUR explanation report from a solved ``SolverProblem``:

* **Discarded alternatives:** every non-selected Pareto frontier plan with its
  3-axis deltas versus the selected plan and a deterministic reason label
  (higher cost/delay/carbon or Pareto trade-off).
* **Marginal constraint costs:** counterfactual re-solves relaxing each active
  operator restriction (and structural ADR/rail-min-lot/weather rules) to
  quantify the EUR/delay/Scope 3 cost each constraint imposes, or whether
  lifting it restores feasibility on an ``INFEASIBLE`` plan.

No LLM, database or network access is involved; identical inputs always yield
identical reports.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .models import (
    ParetoFrontierResult,
    PlanMetrics,
    SolutionPlan,
    SolverProblem,
)
from .sensitivity import IISConflict, SensitivityReport
from .solver import solve_single

_FROZEN = ConfigDict(frozen=True, extra="forbid")
_EPS = 1e-2

AlternativeReason = Literal[
    "higher_cost",
    "higher_delay",
    "higher_carbon",
    "pareto_tradeoff",
    "dominates_selected",
    "dominated_by_selected",
]


def _delay_axis(plan: SolutionPlan) -> float:
    return plan.metrics.total_delay_hours + plan.metrics.weighted_transit_hours


class DiscardedAlternative(BaseModel):
    """One Pareto frontier alternative not chosen as the active plan."""

    model_config = _FROZEN

    plan_id: str = Field(min_length=1)
    anchor: str = Field(min_length=1)
    status: str = Field(min_length=1)
    metrics: PlanMetrics
    delta_cost_eur: float
    delta_delay_hours: float
    delta_scope3_tco2e: float
    reason: AlternativeReason
    summary: str


class ConstraintMarginalCost(BaseModel):
    """Counterfactual cost of one active constraint versus relaxing it."""

    model_config = _FROZEN

    constraint_id: str = Field(min_length=1)
    kind: str = Field(min_length=1)
    target_id: str = Field(min_length=1)
    description: str
    binding: bool
    restores_feasibility: bool
    baseline_status: str
    relaxation_status: str
    baseline_cost_eur: float | None = None
    relaxed_cost_eur: float | None = None
    marginal_cost_eur: float | None = None
    marginal_delay_hours: float | None = None
    marginal_scope3_tco2e: float | None = None
    relaxed_plan_id: str | None = None
    explanation: str


class WhyThisPlanReport(BaseModel):
    """Complete deterministic explanation payload for one plan branch."""

    model_config = _FROZEN

    incident_id: str = Field(min_length=1)
    branch_id: str | None = None
    status: str = Field(min_length=1)
    selected_plan_id: str | None = None
    selected_anchor: str | None = None
    selected_metrics: PlanMetrics | None = None
    pareto_frontier_size: int = Field(default=0, ge=0)
    alternatives: tuple[DiscardedAlternative, ...] = ()
    marginal_constraints: tuple[ConstraintMarginalCost, ...] = ()
    sensitivity_status: str | None = None
    iis_constraint_ids: tuple[str, ...] = ()
    explanation: str
    deterministic: bool = True
    cost_eur: float = Field(default=0.0, ge=0.0)


@dataclass(frozen=True, slots=True)
class _ConstraintProbe:
    constraint_id: str
    kind: str
    target_id: str
    description: str
    relaxed_problem: SolverProblem


def _alternative_reason(
    *,
    delta_cost: float,
    delta_delay: float,
    delta_carbon: float,
) -> AlternativeReason:
    deltas = (delta_cost, delta_delay, delta_carbon)
    # Alternative is no worse than the selected plan on every axis.
    if all(delta <= _EPS for delta in deltas):
        if any(delta < -_EPS for delta in deltas):
            return "dominates_selected"
        return "pareto_tradeoff"
    # Alternative is no better than the selected plan on every axis.
    if all(delta >= -_EPS for delta in deltas):
        if any(delta > _EPS for delta in deltas):
            return "dominated_by_selected"
        return "pareto_tradeoff"
    if delta_cost > _EPS and abs(delta_delay) <= _EPS and abs(delta_carbon) <= _EPS:
        return "higher_cost"
    if delta_delay > _EPS and abs(delta_cost) <= _EPS and abs(delta_carbon) <= _EPS:
        return "higher_delay"
    if delta_carbon > _EPS and abs(delta_cost) <= _EPS and abs(delta_delay) <= _EPS:
        return "higher_carbon"
    return "pareto_tradeoff"


def _discarded_alternatives(
    frontier: ParetoFrontierResult,
    selected: SolutionPlan,
) -> tuple[DiscardedAlternative, ...]:
    alternatives: list[DiscardedAlternative] = []
    selected_delay = _delay_axis(selected)
    for plan in frontier.plans:
        if plan.plan_id == selected.plan_id:
            continue
        delta_cost = round(
            plan.metrics.total_cost_eur - selected.metrics.total_cost_eur, 2
        )
        delta_delay = round(_delay_axis(plan) - selected_delay, 3)
        delta_carbon = round(
            plan.metrics.scope3_tco2e - selected.metrics.scope3_tco2e, 4
        )
        reason = _alternative_reason(
            delta_cost=delta_cost,
            delta_delay=delta_delay,
            delta_carbon=delta_carbon,
        )
        summary = (
            f"{plan.anchor} alternative discarded vs {selected.plan_id}: "
            f"cost {delta_cost:+.2f} EUR, delay {delta_delay:+.2f} h, "
            f"Scope 3 {delta_carbon:+.4f} tCO2e ({reason})."
        )
        alternatives.append(
            DiscardedAlternative(
                plan_id=plan.plan_id,
                anchor=plan.anchor,
                status=plan.status,
                metrics=plan.metrics,
                delta_cost_eur=delta_cost,
                delta_delay_hours=delta_delay,
                delta_scope3_tco2e=delta_carbon,
                reason=reason,
                summary=summary,
            )
        )
    return tuple(alternatives)


def _constraint_probes(problem: SolverProblem) -> list[_ConstraintProbe]:
    lifted = {cid for waiver in problem.waivers for cid in waiver.lifted_constraint_ids}
    probes: list[_ConstraintProbe] = []
    for constraint in problem.operator_constraints:
        if constraint.constraint_id in lifted:
            continue
        remaining = tuple(
            item
            for item in problem.operator_constraints
            if item.constraint_id != constraint.constraint_id
        )
        probes.append(
            _ConstraintProbe(
                constraint_id=constraint.constraint_id,
                kind=constraint.kind,
                target_id=constraint.target_id,
                description=(
                    f"Operator restriction {constraint.kind} on {constraint.target_id}"
                ),
                relaxed_problem=problem.model_copy(
                    update={"operator_constraints": remaining}
                ),
            )
        )
    if problem.enforce_adr_segregation:
        probes.append(
            _ConstraintProbe(
                constraint_id="ADR-SEGREGATION",
                kind="adr_segregation",
                target_id="GLOBAL",
                description="ADR Class 3 incompatible-SKU segregation",
                relaxed_problem=problem.model_copy(
                    update={"enforce_adr_segregation": False}
                ),
            )
        )
    if problem.enforce_rail_min_lots:
        probes.append(
            _ConstraintProbe(
                constraint_id="RAIL-MIN-LOTS",
                kind="rail_min_lot",
                target_id="GLOBAL",
                description="RAIL lane minimum-lot binary commitment rule",
                relaxed_problem=problem.model_copy(
                    update={"enforce_rail_min_lots": False}
                ),
            )
        )
    closed_sea = [edge for edge in problem.edges if edge.is_sea_closed_by_weather()]
    if closed_sea:
        relaxed_edges = tuple(
            edge.model_copy(
                update={
                    "wave_height_m": None,
                    "wind_gusts_kmh": None,
                }
            )
            if edge.edge_id in {item.edge_id for item in closed_sea}
            else edge
            for edge in problem.edges
        )
        probes.append(
            _ConstraintProbe(
                constraint_id="WEATHER-SEA-CLOSURE",
                kind="weather_closure",
                target_id="GLOBAL",
                description="Open-Meteo marine/wind SEA lane closure",
                relaxed_problem=problem.model_copy(update={"edges": relaxed_edges}),
            )
        )
    return probes


def _marginal_constraint_cost(
    probe: _ConstraintProbe,
    selected: SolutionPlan | None,
    *,
    baseline_status: str,
) -> ConstraintMarginalCost:
    relaxed = solve_single(
        probe.relaxed_problem,
        anchor=selected.anchor if selected is not None else "MIN_COST",
    )
    if relaxed is None:
        explanation = (
            f"Relaxing {probe.constraint_id} did not yield a feasible plan; "
            "this constraint is not the sole blocker."
        )
        return ConstraintMarginalCost(
            constraint_id=probe.constraint_id,
            kind=probe.kind,
            target_id=probe.target_id,
            description=probe.description,
            binding=False,
            restores_feasibility=False,
            baseline_status=baseline_status,
            relaxation_status="INFEASIBLE",
            explanation=explanation,
        )
    if selected is None:
        explanation = (
            f"Lifting {probe.constraint_id} restores feasibility "
            f"(plan {relaxed.plan_id}, EUR {relaxed.metrics.total_cost_eur:.2f})."
        )
        return ConstraintMarginalCost(
            constraint_id=probe.constraint_id,
            kind=probe.kind,
            target_id=probe.target_id,
            description=probe.description,
            binding=True,
            restores_feasibility=True,
            baseline_status=baseline_status,
            relaxation_status=relaxed.status,
            relaxed_cost_eur=relaxed.metrics.total_cost_eur,
            relaxed_plan_id=relaxed.plan_id,
            explanation=explanation,
        )
    marginal_cost = round(
        selected.metrics.total_cost_eur - relaxed.metrics.total_cost_eur, 2
    )
    marginal_delay = round(_delay_axis(selected) - _delay_axis(relaxed), 3)
    marginal_carbon = round(
        selected.metrics.scope3_tco2e - relaxed.metrics.scope3_tco2e, 4
    )
    binding = marginal_cost > _EPS or marginal_delay > _EPS or marginal_carbon > _EPS
    explanation = (
        f"Constraint {probe.constraint_id} costs {marginal_cost:.2f} EUR, "
        f"{marginal_delay:.2f} h delay and {marginal_carbon:.4f} tCO2e "
        f"versus the relaxed plan {relaxed.plan_id}."
    )
    return ConstraintMarginalCost(
        constraint_id=probe.constraint_id,
        kind=probe.kind,
        target_id=probe.target_id,
        description=probe.description,
        binding=binding,
        restores_feasibility=False,
        baseline_status=baseline_status,
        relaxation_status=relaxed.status,
        baseline_cost_eur=selected.metrics.total_cost_eur,
        relaxed_cost_eur=relaxed.metrics.total_cost_eur,
        marginal_cost_eur=marginal_cost,
        marginal_delay_hours=marginal_delay,
        marginal_scope3_tco2e=marginal_carbon,
        relaxed_plan_id=relaxed.plan_id,
        explanation=explanation,
    )


def build_why_this_plan(
    problem: SolverProblem,
    frontier: ParetoFrontierResult,
    selected_plan: SolutionPlan | None,
    *,
    sensitivity: SensitivityReport | None = None,
    branch_id: str | None = None,
    max_relaxations: int = 8,
) -> WhyThisPlanReport:
    """Build the deterministic explanation report for one solved branch.

    Args:
        problem: Effective solver problem for the branch.
        frontier: Solved Pareto frontier.
        selected_plan: Canonical selected plan, or ``None`` when infeasible.
        sensitivity: Optional sensitivity report (shadow prices/IIS).
        branch_id: Optional branch identifier for traceability.
        max_relaxations: Maximum number of constraint counterfactual solves.

    Returns:
        A deterministic :class:`WhyThisPlanReport`.
    """
    baseline_status = frontier.status
    alternatives = (
        _discarded_alternatives(frontier, selected_plan)
        if selected_plan is not None
        else ()
    )
    probes = _constraint_probes(problem)
    marginal_constraints = tuple(
        _marginal_constraint_cost(
            probe,
            selected_plan,
            baseline_status=baseline_status,
        )
        for probe in probes[: max(0, max_relaxations)]
    )
    iis_ids: tuple[str, ...] = ()
    iis: IISConflict | None = sensitivity.iis if sensitivity is not None else None
    if iis is not None:
        iis_ids = iis.constraint_ids
    if selected_plan is not None:
        explanation = (
            f"Selected {selected_plan.anchor} plan {selected_plan.plan_id} at "
            f"EUR {selected_plan.metrics.total_cost_eur:.2f} / "
            f"{selected_plan.metrics.total_delay_hours:.2f} h delay / "
            f"{selected_plan.metrics.scope3_tco2e:.4f} tCO2e; "
            f"{len(alternatives)} alternative(s) discarded, "
            f"{sum(1 for item in marginal_constraints if item.binding)} binding "
            "constraint(s) priced."
        )
    elif iis is not None:
        explanation = (
            f"Plan is {baseline_status}: IIS {', '.join(iis_ids) or 'structural'} "
            f"with {iis.total_shortfall_tonnes:.2f} t unmet demand. "
            f"{sum(1 for item in marginal_constraints if item.restores_feasibility)} "
            "single-constraint relaxation(s) restore feasibility."
        )
    else:
        explanation = (
            f"Plan is {baseline_status}: "
            f"{frontier.infeasible_reason or 'no feasible schedule found'}."
        )
    return WhyThisPlanReport(
        incident_id=problem.incident_id,
        branch_id=branch_id,
        status=baseline_status,
        selected_plan_id=selected_plan.plan_id if selected_plan is not None else None,
        selected_anchor=selected_plan.anchor if selected_plan is not None else None,
        selected_metrics=selected_plan.metrics if selected_plan is not None else None,
        pareto_frontier_size=len(frontier.plans),
        alternatives=alternatives,
        marginal_constraints=marginal_constraints,
        sensitivity_status=sensitivity.status if sensitivity is not None else None,
        iis_constraint_ids=iis_ids,
        explanation=explanation,
        deterministic=True,
        cost_eur=0.0,
    )


__all__ = [
    "AlternativeReason",
    "ConstraintMarginalCost",
    "DiscardedAlternative",
    "WhyThisPlanReport",
    "build_why_this_plan",
]
