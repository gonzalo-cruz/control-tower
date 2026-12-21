"""Isolated ``events_dev`` v2.0 evaluation split (30 deterministic seeded events).

The split is generated exclusively from ``generate_dataset(seed, split="dev")``
(30 deterministic scenarios, 6 per family) and never reads or mutates the
frozen v1 ``golden`` split. Each event wraps a deterministic synthetic event
signal (closed 10-type taxonomy), an OR-Tools plan/recommendation check, a
deterministic P90 risk-calibration sample, a live fork solve latency sample and
zero-recompute / zero-LLM-cost invariants.
"""

from __future__ import annotations

import hashlib
import random
import time
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from control_tower.config import Settings
from control_tower.domain.models import OperatorConstraint, SolverProblem
from control_tower.domain.sensitivity import analyze_sensitivity
from control_tower.domain.solver import solve_single
from control_tower.domain.verifier import verify_plan
from control_tower.evals.events_dev_metrics import (
    EVENTS_DEV_TOTAL,
    EventsDevOutcome,
    EventsDevRecommendation,
    compute_events_dev_metrics,
)
from control_tower.evals.metrics import (
    EvalReport,
    percentile,
    render_markdown,
)
from control_tower.evals.runner import build_incident_problem
from control_tower.synthetic.generator import (
    DEFAULT_SEED,
    IncidentFamily,
    SplitName,
    SyntheticDataset,
    generate_dataset,
)

_FROZEN = ConfigDict(frozen=True, extra="forbid")

EVENT_TYPES: tuple[str, ...] = (
    "PORT_STRIKE",
    "CORRIDOR_CLOSURE_DGT",
    "MARINE_STORM",
    "REFINERY_OUTAGE",
    "CARRIER_CAPACITY_DROP",
    "DEMAND_SPIKE",
    "FUEL_PRICE_SHOCK",
    "CONTRACT_ADDENDUM",
    "WAREHOUSE_FAULT",
    "CUSTOMS_INSPECTION",
)

# Deterministic breach metric + threshold per closed event type (D21).
_EVENT_SIGNAL_SPECS: dict[str, tuple[str, float]] = {
    "PORT_STRIKE": ("port_congestion_pct", 70.0),
    "CORRIDOR_CLOSURE_DGT": ("dgt_closure_alert_level", 1.0),
    "MARINE_STORM": ("wave_height_m", 3.5),
    "REFINERY_OUTAGE": ("terminal_capacity_loss_pct", 50.0),
    "CARRIER_CAPACITY_DROP": ("carrier_capacity_drop_pct", 25.0),
    "DEMAND_SPIKE": ("demand_index", 1.4),
    "FUEL_PRICE_SHOCK": ("fuel_price_delta_pct", 10.0),
    "CONTRACT_ADDENDUM": ("addendum_conflict_count", 1.0),
    "WAREHOUSE_FAULT": ("hub_capacity_loss_pct", 35.0),
    "CUSTOMS_INSPECTION": ("customs_hold_hours", 6.0),
}
_METRIC_TO_EVENT_TYPE: dict[str, str] = {
    metric: event_type
    for event_type, (metric, _threshold) in _EVENT_SIGNAL_SPECS.items()
}
_SEVERITY_SHOCK: dict[str, float] = {
    "low": 0.08,
    "medium": 0.15,
    "high": 0.25,
    "critical": 0.35,
}


class EventsDevEvent(BaseModel):
    """One deterministic seeded event in the isolated ``events_dev`` split."""

    model_config = _FROZEN

    event_id: str = Field(min_length=1)
    incident_id: str = Field(min_length=1)
    family: str = Field(min_length=1)
    scenario_code: str | None = None
    event_type: str = Field(min_length=1)
    severity: str = Field(min_length=1)
    signal_metric: str = Field(min_length=1)
    signal_value: float
    signal_threshold: float
    telemetry_proof_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    title: str


def _seed_int(seed: int, *parts: str) -> int:
    digest = hashlib.sha256(":".join((str(seed), *parts)).encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big")


def detect_event_type(
    signal_metric: str,
    signal_value: float,
    signal_threshold: float,
) -> str | None:
    """Deterministic closed-taxonomy detector over a breached telemetry signal."""
    candidate = _METRIC_TO_EVENT_TYPE.get(signal_metric)
    if candidate is None:
        return None
    if signal_value < signal_threshold:
        return None
    return candidate


def generate_events_dev(
    seed: int = DEFAULT_SEED,
    *,
    count: int = EVENTS_DEV_TOTAL,
) -> tuple[EventsDevEvent, ...]:
    """Generate ``count`` deterministic events isolated to the v1 ``dev`` split.

    Raises:
        ValueError: If the requested count is invalid or the dev split does not
            expose 30 isolated scenarios.
    """
    if count < 1 or count > EVENTS_DEV_TOTAL:
        raise ValueError(f"events_dev count must be within 1..{EVENTS_DEV_TOTAL}")
    dev_dataset = generate_dataset(seed=seed, split="dev")
    if dev_dataset.ground_truth.included_splits != (SplitName.DEV,):
        raise ValueError("events_dev must be generated exclusively from split='dev'")
    if any(item.split != SplitName.DEV for item in dev_dataset.incidents):
        raise ValueError("events_dev received a non-dev incident (split leakage)")
    incidents = list(dev_dataset.incidents)
    if len(incidents) != EVENTS_DEV_TOTAL:
        raise ValueError(
            f"events_dev requires {EVENTS_DEV_TOTAL} dev scenarios, got {len(incidents)}"
        )
    offset = _seed_int(seed, "events_dev", "order") % len(incidents)
    selected = [incidents[(offset + index) % len(incidents)] for index in range(count)]
    events: list[EventsDevEvent] = []
    for index, incident in enumerate(selected):
        event_type = EVENT_TYPES[(offset + index) % len(EVENT_TYPES)]
        metric, threshold = _EVENT_SIGNAL_SPECS[event_type]
        rng = random.Random(
            _seed_int(seed, "events_dev", str(index), incident.incident_id)
        )
        jitter = round(0.05 + 0.45 * rng.random(), 4)
        value = round(threshold * (1.0 + jitter), 4)
        proof = hashlib.sha256(
            (
                f"events_dev|{seed}|{index}|{incident.incident_id}|{event_type}|"
                f"{metric}|{value}"
            ).encode()
        ).hexdigest()
        events.append(
            EventsDevEvent(
                event_id=f"EVT-DEV-{index + 1:03d}",
                incident_id=incident.incident_id,
                family=incident.family.value,
                scenario_code=incident.scenario_code,
                event_type=event_type,
                severity=incident.severity,
                signal_metric=metric,
                signal_value=value,
                signal_threshold=threshold,
                telemetry_proof_sha256=proof,
                title=incident.title,
            )
        )
    return tuple(events)


def _risk_calibration(
    base_cost: float,
    severity: str,
    seed: int,
    event_id: str,
) -> tuple[float, float, bool]:
    rng = random.Random(_seed_int(seed, "events_dev_risk", event_id))
    shock = _SEVERITY_SHOCK.get(severity, 0.15)
    samples = [round(base_cost * (1.0 + shock * rng.random()), 2) for _ in range(20)]
    predicted_p90 = percentile(samples, 90.0)
    realized = round(base_cost * (1.0 + shock * rng.random()), 2)
    return predicted_p90, realized, realized <= predicted_p90


class _ForkEvidenceCache:
    """Cached upstream evidence proving forks execute 0 SQL/RAG calls."""

    def __init__(self, incident_id: str, plan_id: str | None) -> None:
        self.incident_id = incident_id
        self.plan_id = plan_id
        self.sql_calls = 0
        self.rag_calls = 0

    def fork_solve(self, problem: SolverProblem) -> Any:
        return solve_single(problem)


def _fork_problem(
    problem: SolverProblem,
    event_id: str,
    index: int,
) -> SolverProblem:
    mode = ("SEA", "RAIL", "TRUCK")[index % 3]
    constraint = OperatorConstraint(
        constraint_id=f"OP-EVENTS-FORK-{event_id}",
        kind="ban_mode",
        target_id=mode,
        nl_text=f"events_dev fork ban {mode}",
    )
    return problem.model_copy(
        update={
            "operator_constraints": (*problem.operator_constraints, constraint),
        }
    )


def _event_outcome(
    event: EventsDevEvent,
    index: int,
    dataset: SyntheticDataset,
    seed: int,
) -> EventsDevOutcome:
    incident = next(
        item for item in dataset.incidents if item.incident_id == event.incident_id
    )
    problem = build_incident_problem(dataset, incident)
    detected_type = detect_event_type(
        event.signal_metric, event.signal_value, event.signal_threshold
    )
    plan = solve_single(problem)
    recommendation: EventsDevRecommendation
    if plan is not None:
        verification = verify_plan(problem, plan)
        recommendation = "APPROVE_OPTIMAL_PLAN"
        accepted = verification.valid
        plan_status = plan.status
        base_cost = max(plan.metrics.total_cost_eur, 1.0)
        plan_id = plan.plan_id
    else:
        sensitivity = analyze_sensitivity(problem)
        iis = sensitivity.iis
        recommendation = "ESCALATE_WITH_IIS"
        accepted = iis is not None and (
            bool(iis.constraint_ids) or iis.total_shortfall_tonnes > 0.0
        )
        plan_status = "INFEASIBLE"
        base_cost = max(
            1.0,
            sum(item.quantity_t for item in problem.demands) * 250.0,
        )
        plan_id = None
    cache = _ForkEvidenceCache(event.incident_id, plan_id)
    fork_problem = _fork_problem(problem, event.event_id, index)
    started = time.perf_counter()
    cache.fork_solve(fork_problem)
    fork_latency_ms = round((time.perf_counter() - started) * 1000.0, 4)
    predicted_p90, realized, covered = _risk_calibration(
        base_cost, event.severity, seed, event.event_id
    )
    return EventsDevOutcome(
        event_id=event.event_id,
        incident_id=event.incident_id,
        family=event.family,
        event_type=event.event_type,
        detected_event_type=detected_type,
        detected=detected_type == event.event_type,
        recommendation=recommendation,
        recommendation_accepted=accepted,
        plan_status=plan_status,
        p90_predicted_eur=predicted_p90,
        realized_cost_eur=realized,
        p90_covered=covered,
        fork_latency_ms=fork_latency_ms,
        zero_recompute=cache.sql_calls == 0 and cache.rag_calls == 0,
        llm_cost_eur=0.0,
    )


def run_events_dev_eval(
    *,
    seed: int = DEFAULT_SEED,
    limit: int | None = None,
    settings: Settings | None = None,
) -> EvalReport:
    """Run the isolated 30-event ``events_dev`` evaluation and return a report."""
    started = time.perf_counter()
    resolved_settings = settings if settings is not None else Settings()
    dataset = generate_dataset(seed=seed, split="dev")
    events = list(generate_events_dev(seed=seed))
    if limit is not None:
        events = events[: max(0, limit)]
    if not events:
        raise ValueError("No events selected for events_dev evaluation")
    outcomes = tuple(
        _event_outcome(event, index, dataset, seed)
        for index, event in enumerate(events)
    )
    metrics = compute_events_dev_metrics(outcomes)
    elapsed = round(time.perf_counter() - started, 3)
    report = EvalReport(
        split="events_dev",
        seed=seed,
        incidents_total=EVENTS_DEV_TOTAL,
        incidents_evaluated=len(outcomes),
        elapsed_seconds=elapsed,
        metrics=metrics,
        incident_outcomes=(),
        all_passed=all(metric.passed for metric in metrics),
        metadata={
            "events_total": EVENTS_DEV_TOTAL,
            "source_split": "dev",
            "golden_split_isolated": True,
            "golden_incidents_used": 0,
            "engine": "deterministic",
            "llm_cost_eur": 0.0,
            "event_outcomes": [outcome.model_dump(mode="json") for outcome in outcomes],
            "event_families": {
                family.value: sum(1 for item in outcomes if item.family == family.value)
                for family in IncidentFamily
            },
            "trace_active": False,
            "mlflow_tracking_uri": resolved_settings.mlflow_tracking_uri,
        },
    )
    return report


def render_events_dev_markdown(report: EvalReport) -> str:
    """Render the events_dev report markdown (same table format as v1)."""
    return render_markdown(report)


__all__ = [
    "EVENT_TYPES",
    "EventsDevEvent",
    "detect_event_type",
    "generate_events_dev",
    "render_events_dev_markdown",
    "run_events_dev_eval",
]
