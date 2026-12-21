"""Pure scoring contracts for the isolated ``events_dev`` v2.0 evaluation split."""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from control_tower.evals.metrics import MetricResult, percentile

_FROZEN = ConfigDict(frozen=True, extra="forbid")

EventsDevSplit = Literal["events_dev"]
EventsDevRecommendation = Literal[
    "APPROVE_OPTIMAL_PLAN",
    "ESCALATE_WITH_IIS",
]

EVENTS_DEV_TOTAL = 30
EVENTS_DEV_METRIC_NAMES: tuple[str, ...] = (
    "event_detection_rate",
    "recommendation_acceptance_rate",
    "p90_calibration_coverage",
    "fork_p95_latency_ms",
    "zero_recompute_rate",
    "llm_cost_eur_per_event",
)
EVENTS_DEV_THRESHOLDS: dict[str, str] = {
    "event_detection_rate": ">= 95%",
    "recommendation_acceptance_rate": ">= 95%",
    "p90_calibration_coverage": ">= 80%",
    "fork_p95_latency_ms": "< 300 ms",
    "zero_recompute_rate": "== 100%",
    "llm_cost_eur_per_event": "== 0.0 EUR/event",
}


class EventsDevOutcome(BaseModel):
    """Per-event scored facts for the v2.0 ``events_dev`` evaluation split."""

    model_config = _FROZEN

    event_id: str = Field(min_length=1)
    incident_id: str = Field(min_length=1)
    family: str = Field(min_length=1)
    event_type: str = Field(min_length=1)
    detected_event_type: str | None = None
    detected: bool
    recommendation: EventsDevRecommendation
    recommendation_accepted: bool
    plan_status: str = Field(min_length=1)
    p90_predicted_eur: float = Field(ge=0.0)
    p90_holdout_total: int = Field(default=1, ge=1)
    p90_covered_count: int = Field(default=0, ge=0)
    zero_recompute: bool
    llm_cost_eur: float = Field(ge=0.0)
    decision_engine: str = "deterministic"

    @model_validator(mode="after")
    def _validate_holdout(self) -> Self:
        if self.p90_covered_count > self.p90_holdout_total:
            raise ValueError("p90_covered_count cannot exceed p90_holdout_total")
        return self


def compute_events_dev_metrics(
    outcomes: Sequence[EventsDevOutcome],
    *,
    fork_latencies_ms: Sequence[float] | None = None,
) -> tuple[MetricResult, ...]:
    """Compute the six thresholded ``events_dev`` metrics from event outcomes.

    Fork latency is supplied separately as a runtime benchmark sample so the
    deterministic per-event outcome contract stays free of wall-clock fields.
    """
    count = len(outcomes)
    if count == 0:
        return tuple(
            MetricResult(
                name=name,
                value=0.0,
                unit="%",
                threshold=EVENTS_DEV_THRESHOLDS[name],
                passed=False,
                details={"events": 0},
            )
            for name in EVENTS_DEV_METRIC_NAMES
        )
    detected = sum(1 for item in outcomes if item.detected)
    accepted = sum(1 for item in outcomes if item.recommendation_accepted)
    holdout_total = sum(item.p90_holdout_total for item in outcomes)
    covered = sum(item.p90_covered_count for item in outcomes)
    zero_recompute = sum(1 for item in outcomes if item.zero_recompute)
    detection_pct = round(100.0 * detected / count, 4)
    acceptance_pct = round(100.0 * accepted / count, 4)
    coverage_pct = round(100.0 * covered / holdout_total, 4) if holdout_total else 0.0
    zero_pct = round(100.0 * zero_recompute / count, 4)
    latency_values = (
        [float(value) for value in fork_latencies_ms]
        if fork_latencies_ms is not None
        else []
    )
    latency_valid = len(latency_values) == count and all(
        value >= 0.0 and math.isfinite(value) for value in latency_values
    )
    fork_p50 = percentile(latency_values, 50.0) if latency_valid else 0.0
    fork_p95 = percentile(latency_values, 95.0) if latency_valid else 0.0
    mean_llm_cost = round(sum(item.llm_cost_eur for item in outcomes) / count, 8)
    return (
        MetricResult(
            name="event_detection_rate",
            value=detection_pct,
            unit="%",
            threshold=EVENTS_DEV_THRESHOLDS["event_detection_rate"],
            passed=detection_pct >= 95.0,
            details={"detected": detected, "total": count},
        ),
        MetricResult(
            name="recommendation_acceptance_rate",
            value=acceptance_pct,
            unit="%",
            threshold=EVENTS_DEV_THRESHOLDS["recommendation_acceptance_rate"],
            passed=acceptance_pct >= 95.0,
            details={"accepted": accepted, "total": count},
        ),
        MetricResult(
            name="p90_calibration_coverage",
            value=coverage_pct,
            unit="%",
            threshold=EVENTS_DEV_THRESHOLDS["p90_calibration_coverage"],
            passed=coverage_pct >= 80.0,
            details={
                "covered": covered,
                "holdout_total": holdout_total,
                "events": count,
            },
        ),
        MetricResult(
            name="fork_p95_latency_ms",
            value=fork_p95,
            unit="ms",
            threshold=EVENTS_DEV_THRESHOLDS["fork_p95_latency_ms"],
            passed=latency_valid and fork_p95 < 300.0,
            details={
                "p50_ms": fork_p50,
                "p95_ms": fork_p95,
                "max_ms": round(max(latency_values), 4) if latency_values else 0.0,
                "samples": len(latency_values),
                "valid": latency_valid,
            },
        ),
        MetricResult(
            name="zero_recompute_rate",
            value=zero_pct,
            unit="%",
            threshold=EVENTS_DEV_THRESHOLDS["zero_recompute_rate"],
            passed=math.isclose(zero_pct, 100.0, abs_tol=1e-9),
            details={"zero_recompute": zero_recompute, "total": count},
        ),
        MetricResult(
            name="llm_cost_eur_per_event",
            value=mean_llm_cost,
            unit="EUR/event",
            threshold=EVENTS_DEV_THRESHOLDS["llm_cost_eur_per_event"],
            passed=math.isclose(mean_llm_cost, 0.0, abs_tol=1e-12),
            details={
                "total_llm_cost_eur": round(
                    sum(item.llm_cost_eur for item in outcomes), 8
                ),
                "events": count,
            },
        ),
    )


__all__ = [
    "EVENTS_DEV_METRIC_NAMES",
    "EVENTS_DEV_THRESHOLDS",
    "EVENTS_DEV_TOTAL",
    "EventsDevOutcome",
    "EventsDevRecommendation",
    "EventsDevSplit",
    "compute_events_dev_metrics",
]
