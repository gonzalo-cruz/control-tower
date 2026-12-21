"""Determinism and P50/P90/VaR invariants for pure ``domain/risk.py`` (D22)."""

from __future__ import annotations

import re

import pytest
from pydantic import ValidationError

from control_tower.domain.events import EventType
from control_tower.domain.models import SolutionPlan, SolverProblem
from control_tower.domain.risk import (
    DEFAULT_MONTE_CARLO_SCENARIOS,
    MAX_MONTE_CARLO_SCENARIOS,
    MIN_MONTE_CARLO_SCENARIOS,
    RiskDistribution,
    derive_scenario_seed,
    run_risk_monte_carlo,
)
from control_tower.domain.solver import solve_single
from control_tower.evals.runner import build_incident_problem
from control_tower.synthetic.generator import generate_dataset


def _s1_problem_and_plan() -> tuple[SolverProblem, SolutionPlan]:
    dataset = generate_dataset(seed=202701)
    incident = next(item for item in dataset.incidents if item.scenario_code == "S1")
    problem = build_incident_problem(dataset, incident)
    plan = solve_single(problem, anchor="MIN_COST")
    assert plan is not None
    return problem, plan


def test_monte_carlo_is_deterministic_and_bounds_are_ordered() -> None:
    problem, plan = _s1_problem_and_plan()
    first = run_risk_monte_carlo(
        problem,
        plan,
        seed=202701,
        scenario="risk-dev",
        event_rate=1.0,
        n_scenarios=24,
    )
    second = run_risk_monte_carlo(
        problem,
        plan,
        seed=202701,
        scenario="risk-dev",
        event_rate=1.0,
        n_scenarios=24,
    )
    assert first.model_dump_json() == second.model_dump_json()
    assert first.n_scenarios == 24 == len(first.scenarios)
    assert first.incident_id == problem.incident_id
    assert first.baseline_cost_eur == round(plan.metrics.total_cost_eur, 2)
    assert first.baseline_delay_hours == round(plan.metrics.total_delay_hours, 2)
    assert first.baseline_scope3_tco2e == round(plan.metrics.scope3_tco2e, 4)

    for name in ("cost_eur", "delay_hours", "scope3_tco2e"):
        dist = getattr(first, name)
        assert dist.min <= dist.p50 <= dist.p90 <= dist.max
        assert dist.mean >= 0.0
    assert first.var_95_eur >= first.cost_eur.p90 >= first.cost_eur.p50
    assert first.var_95_loss_eur >= 0.0
    assert first.var_eur == first.var_95_eur
    assert re.fullmatch(r"[0-9a-f]{64}", first.events_sha256)

    types = {event_type for item in first.scenarios for event_type in item.event_types}
    assert types <= set(EventType)
    assert len({item.scenario_seed for item in first.scenarios}) == first.n_scenarios
    for index, scenario in enumerate(first.scenarios):
        assert scenario.scenario_index == index
        assert scenario.cost_eur >= first.baseline_cost_eur
        assert scenario.delay_hours >= first.baseline_delay_hours
        assert scenario.scope3_tco2e >= first.baseline_scope3_tco2e
        assert re.fullmatch(r"[0-9a-f]{64}", scenario.events_sha256)
        assert scenario.event_count >= 1
        assert scenario.event_types


def test_seed_sensitivity_scenario_bounds_and_validation() -> None:
    problem, plan = _s1_problem_and_plan()
    base = run_risk_monte_carlo(
        problem,
        plan,
        seed=202701,
        scenario="risk-dev",
        n_scenarios=MIN_MONTE_CARLO_SCENARIOS,
    )
    assert base.n_scenarios == MIN_MONTE_CARLO_SCENARIOS
    other_seed = run_risk_monte_carlo(
        problem,
        plan,
        seed=202702,
        scenario="risk-dev",
        n_scenarios=MIN_MONTE_CARLO_SCENARIOS,
    )
    assert other_seed.events_sha256 != base.events_sha256
    assert other_seed.scenarios[0].events_sha256 != base.scenarios[0].events_sha256

    max_env = run_risk_monte_carlo(
        problem,
        plan,
        n_scenarios=MAX_MONTE_CARLO_SCENARIOS,
    )
    assert max_env.n_scenarios == MAX_MONTE_CARLO_SCENARIOS
    assert DEFAULT_MONTE_CARLO_SCENARIOS == 24

    with pytest.raises(ValueError):
        run_risk_monte_carlo(problem, plan, n_scenarios=MIN_MONTE_CARLO_SCENARIOS - 1)
    with pytest.raises(ValueError):
        run_risk_monte_carlo(problem, plan, n_scenarios=MAX_MONTE_CARLO_SCENARIOS + 1)
    with pytest.raises(ValueError):
        run_risk_monte_carlo(problem, plan, scenario="   ")
    with pytest.raises(ValueError):
        run_risk_monte_carlo(problem, plan, event_rate=0.0)
    assert derive_scenario_seed(202701, "risk-dev", 0) != derive_scenario_seed(
        202701, "risk-dev", 1
    )

    with pytest.raises(ValidationError):
        RiskDistribution(p50=10.0, p90=5.0, mean=7.0, min=1.0, max=12.0)
