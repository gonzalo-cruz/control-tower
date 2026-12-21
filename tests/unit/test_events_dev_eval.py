"""Unit tests for the isolated deterministic ``events_dev`` split and gate."""

from __future__ import annotations

from typing import Literal

import pytest

from control_tower.evals import gate as gate_module
from control_tower.evals.events_dev import (
    EVENT_TYPES,
    detect_event_type,
    generate_events_dev,
    run_events_dev_eval,
)
from control_tower.evals.events_dev_metrics import (
    EVENTS_DEV_METRIC_NAMES,
    EVENTS_DEV_TOTAL,
    EventsDevOutcome,
    compute_events_dev_metrics,
)
from control_tower.evals.metrics import EvalReport
from control_tower.synthetic.generator import (
    SplitName,
    SyntheticDataset,
    generate_dataset,
)


def test_events_dev_generation_is_seeded_isolated_and_covers_taxonomy() -> None:
    first = generate_events_dev(seed=202701)
    second = generate_events_dev(seed=202701)
    other = generate_events_dev(seed=202702)
    assert first == second
    assert first != other
    assert len(first) == EVENTS_DEV_TOTAL == 30
    assert {item.event_type for item in first} == set(EVENT_TYPES)
    assert {item.event_id for item in first} == {
        f"EVT-DEV-{index:03d}" for index in range(1, 31)
    }
    dev_ids = {
        item.incident_id
        for item in generate_dataset(seed=202701, split="dev").incidents
    }
    golden_ids = {
        item.incident_id
        for item in generate_dataset(seed=202701, split="golden").incidents
    }
    assert {item.incident_id for item in first} <= dev_ids
    assert {item.incident_id for item in first}.isdisjoint(golden_ids)
    for event in first:
        assert (
            detect_event_type(
                event.signal_metric,
                event.signal_value,
                event.signal_threshold,
            )
            == event.event_type
        )


def test_events_dev_eval_never_touches_golden_split(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = generate_dataset

    def guarded(
        seed: int = 202701,
        split: Literal["all", "dev", "golden"] = "all",
    ) -> SyntheticDataset:
        assert split != "golden", "events_dev must never request the golden split"
        return original(seed=seed, split=split)

    monkeypatch.setattr("control_tower.evals.events_dev.generate_dataset", guarded)
    report = run_events_dev_eval(seed=202701, limit=2)
    assert report.split == "events_dev"
    assert report.all_passed is True
    assert report.metadata["golden_split_isolated"] is True
    assert report.metadata["golden_incidents_used"] == 0
    assert report.metadata["source_split"] == SplitName.DEV.value
    assert len(report.metadata["event_outcomes"]) == 2


def _outcome(index: int, *, detected: bool = True) -> EventsDevOutcome:
    return EventsDevOutcome(
        event_id=f"EVT-DEV-{index:03d}",
        incident_id=f"INC-F1-{index:02d}",
        family="terminal_cascade",
        event_type="PORT_STRIKE",
        detected_event_type="PORT_STRIKE" if detected else None,
        detected=detected,
        recommendation="APPROVE_OPTIMAL_PLAN",
        recommendation_accepted=True,
        plan_status="OPTIMAL",
        p90_predicted_eur=1000.0,
        realized_cost_eur=900.0,
        p90_covered=True,
        fork_latency_ms=100.0,
        zero_recompute=True,
        llm_cost_eur=0.0,
    )


def _report(outcomes: tuple[EventsDevOutcome, ...]) -> EvalReport:
    metrics = compute_events_dev_metrics(outcomes)
    return EvalReport(
        split="events_dev",
        seed=202701,
        incidents_total=EVENTS_DEV_TOTAL,
        incidents_evaluated=len(outcomes),
        elapsed_seconds=1.0,
        metrics=metrics,
        all_passed=all(item.passed for item in metrics),
        metadata={
            "source_split": "dev",
            "golden_split_isolated": True,
            "golden_incidents_used": 0,
            "event_outcomes": [item.model_dump(mode="json") for item in outcomes],
        },
    )


def test_events_dev_gate_passes_healthy_and_fails_recomputed_regressions() -> None:
    healthy = _report(tuple(_outcome(index) for index in range(1, 31)))
    assert tuple(metric.name for metric in healthy.metrics) == EVENTS_DEV_METRIC_NAMES
    assert gate_module.evaluate_events_dev_report(healthy).passed is True
    regressed_outcomes = tuple(
        _outcome(index, detected=index > 5) for index in range(1, 31)
    )
    regressed = _report(regressed_outcomes)
    # Serialized passed flags stay green like a stale upstream report.
    stale = regressed.model_copy(
        update={
            "metrics": tuple(
                metric.model_copy(update={"passed": True})
                for metric in regressed.metrics
            ),
            "all_passed": True,
        }
    )
    verdict = gate_module.evaluate_events_dev_report(stale)
    assert verdict.passed is False
    assert any("event_detection_rate" in failure for failure in verdict.failures)
    leaked = healthy.model_copy(
        update={
            "metadata": {
                **healthy.metadata,
                "golden_incidents_used": 1,
                "golden_split_isolated": False,
            }
        }
    )
    assert gate_module.evaluate_events_dev_report(leaked).passed is False
