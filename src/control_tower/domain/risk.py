"""Pure deterministic Monte Carlo risk envelope (D22, velocity 2).

This module is the asynchronous second speed of the two-speed architecture:
it samples ``N = 20..30`` seeded disruption scenarios from the deterministic
:mod:`control_tower.domain.events` engine and evaluates the baseline solution
under each event batch without invoking OR-Tools. Running the Monte Carlo
outside the interactive MILP path keeps the synchronous Time-Travel fork inside
the ``<300 ms`` p95 SLA while still emitting P50/P90 Cost EUR, Delay hours,
Scope 3 tCO2e and 95% VaR over SSE.

The module is 100% pure Python (no LLM, DB, HTTP or filesystem imports): every
number is a deterministic function of ``(problem, baseline_plan, seed,
scenario, event_rate, n_scenarios)``. Event shocks are conservative additive
stress factors over the baseline plan metrics, scaled by each event's severity
curve, duration relative to the horizon, telemetry measurements and cascade
impacts.
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .events import (
    DEFAULT_EVENT_RATE,
    DEFAULT_SCENARIO,
    DEFAULT_SEED,
    EventType,
    StochasticEvent,
    compute_events_sha256,
    generate_events,
)
from .models import SolutionPlan, SolverProblem

DEFAULT_MONTE_CARLO_SCENARIOS = 24
MIN_MONTE_CARLO_SCENARIOS = 20
MAX_MONTE_CARLO_SCENARIOS = 30
DEFAULT_VAR_CONFIDENCE_PCT = 95.0
_EPS = 1e-9
_FROZEN = ConfigDict(frozen=True, extra="forbid")


class RiskDistribution(BaseModel):
    """P50/P90 plus summary moments of one Monte Carlo metric."""

    model_config = _FROZEN

    p50: float = Field(ge=0.0)
    p90: float = Field(ge=0.0)
    mean: float = Field(ge=0.0)
    min: float = Field(ge=0.0)
    max: float = Field(ge=0.0)

    @model_validator(mode="after")
    def _validate_order(self) -> Self:
        if self.min > self.p50 + _EPS:
            raise ValueError("RiskDistribution min must be <= p50")
        if self.p50 > self.p90 + _EPS:
            raise ValueError("RiskDistribution requires p50 <= p90")
        if self.p90 > self.max + _EPS:
            raise ValueError("RiskDistribution p90 must be <= max")
        return self


class RiskScenarioMetrics(BaseModel):
    """One Monte Carlo scenario evaluated against the baseline plan."""

    model_config = _FROZEN

    scenario_index: int = Field(ge=0)
    scenario_seed: int = Field(ge=0)
    event_count: int = Field(ge=1)
    event_types: tuple[EventType, ...]
    events_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    cost_eur: float = Field(ge=0.0)
    delay_hours: float = Field(ge=0.0)
    scope3_tco2e: float = Field(ge=0.0)
    cost_delta_eur: float = Field(ge=0.0)
    delay_delta_hours: float = Field(ge=0.0)
    scope3_delta_tco2e: float = Field(ge=0.0)


class RiskEnvelope(BaseModel):
    """Aggregated P50/P90/VaR risk envelope over seeded Event Engine scenarios."""

    model_config = _FROZEN

    incident_id: str = Field(min_length=1)
    seed: int = Field(ge=0, le=9_223_372_036_854_775_807)
    scenario: str = Field(min_length=1)
    event_rate: float = Field(gt=0.0, le=10.0)
    n_scenarios: int = Field(
        ge=MIN_MONTE_CARLO_SCENARIOS,
        le=MAX_MONTE_CARLO_SCENARIOS,
    )
    horizon_hours: int = Field(gt=0)
    baseline_cost_eur: float = Field(ge=0.0)
    baseline_delay_hours: float = Field(ge=0.0)
    baseline_scope3_tco2e: float = Field(ge=0.0)
    cost_eur: RiskDistribution
    delay_hours: RiskDistribution
    scope3_tco2e: RiskDistribution
    var_95_eur: float = Field(ge=0.0)
    var_95_loss_eur: float = Field(ge=0.0)
    events_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    scenarios: tuple[RiskScenarioMetrics, ...]

    @model_validator(mode="after")
    def _validate_envelope(self) -> Self:
        if len(self.scenarios) != self.n_scenarios:
            raise ValueError("RiskEnvelope must carry one record per scenario")
        if self.var_95_eur + _EPS < self.cost_eur.p90:
            raise ValueError("VaR 95 must be >= cost p90")
        return self

    @property
    def var_eur(self) -> float:
        """Alias for the 95% worst-case cost VaR in EUR."""
        return self.var_95_eur


@dataclass(frozen=True, slots=True)
class _EventShock:
    cost_frac: float = 0.0
    absolute_cost_eur: float = 0.0
    delay_hours: float = 0.0
    scope_frac: float = 0.0


def _clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


def _measurement(event: StochasticEvent, key: str, default: float = 0.0) -> float:
    value = event.telemetry_measurements.get(key, default)
    return float(value) if math.isfinite(value) else default


def _percentile(values: list[float], q: float) -> float:
    """Linearly interpolated percentile matching ``evals.metrics.percentile``."""
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return round(ordered[0], 4)
    position = (len(ordered) - 1) * (q / 100.0)
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return round(ordered[lower], 4)
    weight = position - lower
    return round(ordered[lower] * (1.0 - weight) + ordered[upper] * weight, 4)


def _distribution(values: list[float]) -> RiskDistribution:
    return RiskDistribution(
        p50=_percentile(values, 50.0),
        p90=_percentile(values, 90.0),
        mean=round(sum(values) / len(values), 4),
        min=round(min(values), 4),
        max=round(max(values), 4),
    )


def derive_scenario_seed(seed: int, scenario: str, scenario_index: int) -> int:
    """Derive a stable 63-bit seed for one Monte Carlo scenario."""
    normalized = scenario.strip() or DEFAULT_SCENARIO
    digest = hashlib.sha256(f"{seed}:{normalized}:{scenario_index}".encode()).digest()
    return int.from_bytes(digest[:8], "big") & ((1 << 63) - 1)


def _event_shock(event: StochasticEvent, horizon_hours: int) -> _EventShock:
    """Map one typed stochastic event to additive stress on baseline metrics."""
    severity = _clamp(event.severity_score / 100.0)
    duration = max(0.0, event.duration_hours)
    duration_frac = _clamp(duration / max(1, horizon_hours))

    cost_frac = 0.0
    absolute_cost = 0.0
    delay_hours = 0.0
    scope_frac = 0.0

    kind = event.event_type
    if kind == EventType.PORT_STRIKE:
        queue = _measurement(event, "dock_queue_hours", 12.0)
        cost_frac = 0.055 * severity * duration_frac * (1.0 + queue / 72.0)
        delay_hours = duration * severity * 0.32
        scope_frac = 0.020 * severity * duration_frac
    elif kind == EventType.CORRIDOR_CLOSURE_DGT:
        detour = _measurement(event, "detour_km", 30.0)
        cost_frac = (0.035 + detour / 2400.0) * severity * duration_frac
        delay_hours = min(duration, detour / 45.0) * (0.35 + 0.65 * severity)
        scope_frac = (0.018 + detour / 1800.0) * severity
    elif kind == EventType.MARINE_STORM:
        wave = _measurement(event, "wave_height_m", 3.8)
        cost_frac = 0.06 * severity * duration_frac * (1.0 + wave / 12.0)
        delay_hours = duration * severity * (0.22 + 0.04 * wave)
        scope_frac = 0.028 * severity * duration_frac
    elif kind == EventType.REFINERY_OUTAGE:
        loss = _clamp(_measurement(event, "capacity_loss_pct", 45.0) / 100.0)
        cost_frac = 0.14 * loss * duration_frac * (0.4 + 0.6 * severity)
        delay_hours = duration * loss * (0.25 + 0.35 * severity)
        scope_frac = 0.045 * loss * duration_frac
    elif kind == EventType.CARRIER_CAPACITY_DROP:
        premium = _clamp(
            _measurement(event, "spot_rate_premium_pct", 18.0) / 100.0, 0.0, 1.5
        )
        cost_frac = premium * 0.22 * (0.5 + 0.5 * severity) * duration_frac
        delay_hours = duration * 0.12 * severity
        scope_frac = 0.015 * severity * duration_frac
    elif kind == EventType.DEMAND_SPIKE:
        spike = _clamp(_measurement(event, "demand_spike_pct", 30.0) / 100.0, 0.0, 1.5)
        cost_frac = 0.08 * spike * duration_frac
        delay_hours = duration * 0.18 * severity * (0.5 + spike)
        scope_frac = 0.04 * spike * duration_frac
    elif kind == EventType.FUEL_PRICE_SHOCK:
        price_delta = _clamp(
            _measurement(event, "price_delta_pct", 15.0) / 100.0, 0.0, 2.0
        )
        cost_frac = 0.32 * price_delta * duration_frac
        scope_frac = 0.025 * price_delta * duration_frac
        delay_hours = duration * 0.04 * severity
    elif kind == EventType.CONTRACT_ADDENDUM:
        fee_delta = max(0.0, _measurement(event, "fee_delta_eur", 0.0))
        absolute_cost = fee_delta * 0.15
        cost_frac = 0.02 * severity * duration_frac
        delay_hours = duration * 0.03 * severity
        scope_frac = 0.005 * severity
    elif kind == EventType.WAREHOUSE_FAULT:
        buffer_loss = _measurement(event, "buffer_loss_hours", 18.0)
        cost_frac = 0.045 * severity * duration_frac
        delay_hours = min(duration, buffer_loss) * (0.25 + 0.35 * severity)
        scope_frac = 0.012 * severity * duration_frac
    else:  # EventType.CUSTOMS_INSPECTION
        inspection = _measurement(event, "inspection_delay_hours", 8.0)
        cost_frac = 0.03 * severity * duration_frac
        delay_hours = min(duration, inspection) * (0.4 + 0.4 * severity)
        scope_frac = 0.01 * severity * duration_frac

    cascade_factor = 1.0 + min(
        0.75,
        sum(
            (cascade.impact_pct / 100.0) * (cascade.severity_pct / 100.0)
            for cascade in event.cascades
        )
        * 0.35,
    )
    cascade_delay = sum(
        cascade.delay_hours
        * (cascade.impact_pct / 100.0)
        * (cascade.severity_pct / 100.0)
        * 0.18
        for cascade in event.cascades
    )
    return _EventShock(
        cost_frac=cost_frac * cascade_factor,
        absolute_cost_eur=absolute_cost * cascade_factor,
        delay_hours=(delay_hours * cascade_factor) + cascade_delay,
        scope_frac=scope_frac * cascade_factor,
    )


def _evaluate_scenario(
    problem: SolverProblem,
    baseline_plan: SolutionPlan,
    *,
    scenario_index: int,
    scenario_seed: int,
    events: tuple[StochasticEvent, ...],
) -> RiskScenarioMetrics:
    base = baseline_plan.metrics
    base_cost = max(0.0, base.total_cost_eur)
    base_delay = max(0.0, base.total_delay_hours)
    base_scope = max(0.0, base.scope3_tco2e)

    cost_multiplier = 1.0
    absolute_cost = 0.0
    delay_add = 0.0
    scope_multiplier = 1.0
    for event in events:
        shock = _event_shock(event, problem.horizon_hours)
        cost_multiplier += shock.cost_frac
        absolute_cost += shock.absolute_cost_eur
        delay_add += shock.delay_hours
        scope_multiplier += shock.scope_frac

    # Cap compounding so a batch of events cannot explode beyond useful bands.
    cost_multiplier = min(cost_multiplier, 2.5)
    scope_multiplier = min(scope_multiplier, 2.0)
    cost_delta = base_cost * (cost_multiplier - 1.0) + absolute_cost
    scope_delta = base_scope * (scope_multiplier - 1.0)
    return RiskScenarioMetrics(
        scenario_index=scenario_index,
        scenario_seed=scenario_seed,
        event_count=len(events),
        event_types=tuple(event.event_type for event in events),
        events_sha256=compute_events_sha256(events),
        cost_eur=round(base_cost + cost_delta, 2),
        delay_hours=round(base_delay + delay_add, 2),
        scope3_tco2e=round(base_scope + scope_delta, 4),
        cost_delta_eur=round(cost_delta, 2),
        delay_delta_hours=round(delay_add, 2),
        scope3_delta_tco2e=round(scope_delta, 4),
    )


def iter_risk_scenarios(
    problem: SolverProblem,
    baseline_plan: SolutionPlan,
    *,
    seed: int = DEFAULT_SEED,
    scenario: str = DEFAULT_SCENARIO,
    event_rate: float = DEFAULT_EVENT_RATE,
    n_scenarios: int = DEFAULT_MONTE_CARLO_SCENARIOS,
) -> Iterator[RiskScenarioMetrics]:
    """Yield deterministic Monte Carlo scenario results one at a time.

    Args:
        problem: Base multi-period problem defining horizon and incident id.
        baseline_plan: Baseline feasible plan whose metrics are stressed.
        seed: Root seed for scenario stream derivation.
        scenario: Human-readable scenario namespace.
        event_rate: Event Engine batch rate (events per 72 h at 1.0).
        n_scenarios: Number of scenarios, bounded to ``20..30``.

    Yields:
        One :class:`RiskScenarioMetrics` per seeded event batch.
    """
    normalized_scenario = scenario.strip()
    if not normalized_scenario:
        raise ValueError("scenario must not be blank")
    if seed < 0:
        raise ValueError("seed must be non-negative")
    if not math.isfinite(event_rate) or event_rate <= 0.0:
        raise ValueError("event_rate must be > 0")
    if not MIN_MONTE_CARLO_SCENARIOS <= n_scenarios <= MAX_MONTE_CARLO_SCENARIOS:
        raise ValueError(
            f"n_scenarios must be within "
            f"[{MIN_MONTE_CARLO_SCENARIOS}, {MAX_MONTE_CARLO_SCENARIOS}]"
        )
    for index in range(n_scenarios):
        scenario_seed = derive_scenario_seed(seed, normalized_scenario, index)
        events = generate_events(
            scenario_seed,
            f"{normalized_scenario}-mc-{index:02d}",
            event_rate,
            horizon_hours=problem.horizon_hours,
        )
        yield _evaluate_scenario(
            problem,
            baseline_plan,
            scenario_index=index,
            scenario_seed=scenario_seed,
            events=events,
        )


def aggregate_risk_envelope(
    problem: SolverProblem,
    baseline_plan: SolutionPlan,
    scenarios: list[RiskScenarioMetrics],
    *,
    seed: int,
    scenario: str,
    event_rate: float,
) -> RiskEnvelope:
    """Build the final P50/P90/VaR envelope from evaluated scenarios."""
    if not scenarios:
        raise ValueError("Cannot aggregate an empty risk scenario list")
    costs = [item.cost_eur for item in scenarios]
    delays = [item.delay_hours for item in scenarios]
    scope3 = [item.scope3_tco2e for item in scenarios]
    var_95 = _percentile(costs, DEFAULT_VAR_CONFIDENCE_PCT)
    baseline_cost = max(0.0, baseline_plan.metrics.total_cost_eur)
    digest = hashlib.sha256(
        "|".join(item.events_sha256 for item in scenarios).encode()
    ).hexdigest()
    return RiskEnvelope(
        incident_id=problem.incident_id,
        seed=seed,
        scenario=scenario.strip(),
        event_rate=event_rate,
        n_scenarios=len(scenarios),
        horizon_hours=problem.horizon_hours,
        baseline_cost_eur=round(baseline_cost, 2),
        baseline_delay_hours=round(
            max(0.0, baseline_plan.metrics.total_delay_hours), 2
        ),
        baseline_scope3_tco2e=round(max(0.0, baseline_plan.metrics.scope3_tco2e), 4),
        cost_eur=_distribution(costs),
        delay_hours=_distribution(delays),
        scope3_tco2e=_distribution(scope3),
        var_95_eur=var_95,
        var_95_loss_eur=round(max(0.0, var_95 - baseline_cost), 2),
        events_sha256=digest,
        scenarios=tuple(scenarios),
    )


def run_risk_monte_carlo(
    problem: SolverProblem,
    baseline_plan: SolutionPlan,
    *,
    seed: int = DEFAULT_SEED,
    scenario: str = DEFAULT_SCENARIO,
    event_rate: float = DEFAULT_EVENT_RATE,
    n_scenarios: int = DEFAULT_MONTE_CARLO_SCENARIOS,
) -> RiskEnvelope:
    """Run the deterministic Monte Carlo envelope over ``N`` Event Engine scenarios.

    Args:
        problem: Base multi-period problem defining horizon and incident id.
        baseline_plan: Baseline feasible plan whose metrics are stressed.
        seed: Root seed for scenario stream derivation.
        scenario: Human-readable scenario namespace.
        event_rate: Event Engine batch rate (events per 72 h at 1.0).
        n_scenarios: Number of scenarios, bounded to ``20..30``.

    Returns:
        A validated :class:`RiskEnvelope` carrying P50/P90 Cost, Delay,
        Scope 3, 95% VaR and per-scenario provenance digests.
    """
    scenarios = list(
        iter_risk_scenarios(
            problem,
            baseline_plan,
            seed=seed,
            scenario=scenario,
            event_rate=event_rate,
            n_scenarios=n_scenarios,
        )
    )
    return aggregate_risk_envelope(
        problem,
        baseline_plan,
        scenarios,
        seed=seed,
        scenario=scenario,
        event_rate=event_rate,
    )


__all__ = [
    "DEFAULT_MONTE_CARLO_SCENARIOS",
    "DEFAULT_VAR_CONFIDENCE_PCT",
    "MAX_MONTE_CARLO_SCENARIOS",
    "MIN_MONTE_CARLO_SCENARIOS",
    "RiskDistribution",
    "RiskEnvelope",
    "RiskScenarioMetrics",
    "aggregate_risk_envelope",
    "derive_scenario_seed",
    "iter_risk_scenarios",
    "run_risk_monte_carlo",
]
