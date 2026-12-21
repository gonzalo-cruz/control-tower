"""Unit tests for the isolated deterministic ``events_dev`` split and gate."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

import pytest

from control_tower.domain.models import SolverProblem
from control_tower.evals import events_dev as events_dev_module
from control_tower.evals import gate as gate_module
from control_tower.evals.events_dev import (
    EVENT_TYPES,
    EventObservation,
    _ForkEvidenceCache,
    detect_event_from_observations,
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


def _dev_incident_ids(seed: int = 202701) -> list[str]:
    return [
        item.incident_id for item in generate_dataset(seed=seed, split="dev").incidents
    ]


def _golden_incident_ids(seed: int = 202701) -> list[str]:
    return [
        item.incident_id
        for item in generate_dataset(seed=seed, split="golden").incidents
    ]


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
    dev_ids = set(_dev_incident_ids())
    golden_ids = set(_golden_incident_ids())
    assert {item.incident_id for item in first} <= dev_ids
    assert {item.incident_id for item in first}.isdisjoint(golden_ids)
    for event in first:
        assert len(event.observations) == 3
        assert detect_event_from_observations(event.observations) == event.event_type
        assert (
            detect_event_type(
                event.signal_metric,
                event.signal_value,
                event.signal_threshold,
            )
            == event.event_type
        )


def test_event_detector_ignores_below_threshold_and_picks_max_exceedance() -> None:
    below = EventObservation(metric="wave_height_m", value=2.0, threshold=3.5)
    weak = EventObservation(metric="port_congestion_pct", value=71.0, threshold=70.0)
    strong = EventObservation(metric="demand_index", value=1.8, threshold=1.4)
    assert detect_event_from_observations((below,)) is None
    assert detect_event_from_observations((below, weak, strong)) == "DEMAND_SPIKE"
    # Order must not matter: threshold-less/first-match detectors fail here.
    assert detect_event_from_observations((weak, strong, below)) == "DEMAND_SPIKE"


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
    assert tuple(metric.name for metric in report.metrics) == EVENTS_DEV_METRIC_NAMES
    assert report.metadata["golden_split_isolated"] is True
    assert report.metadata["golden_incidents_used"] == 0
    assert report.metadata["source_split"] == SplitName.DEV.value
    assert len(report.metadata["event_outcomes"]) == 2


def test_fork_evidence_cache_counters_detect_upstream_calls() -> None:
    cache = _ForkEvidenceCache(
        "INC-F1-01",
        "PLAN-1",
        sql_provider=lambda query: {"query": query},
        rag_provider=lambda query: {"query": query},
    )
    assert cache.zero_recompute is True
    cache.sql_lookup("SELECT 1")
    assert cache.sql_executions == 1
    assert cache.zero_recompute is False
    cache.rag_lookup("force majeure")
    assert cache.rag_executions == 1


def test_events_dev_metrics_fail_on_real_regressions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _metric_failed(report: EvalReport, name: str) -> bool:
        metric = report.metric(name)
        return metric.passed is False and report.all_passed is False

    # Detection regression: detector always returns None.
    monkeypatch.setattr(
        events_dev_module,
        "detect_event_from_observations",
        lambda observations: None,
    )
    detection_report = run_events_dev_eval(seed=202701, limit=1)
    assert _metric_failed(detection_report, "event_detection_rate")

    monkeypatch.undo()
    # Zero-recompute regression: fork calls upstream SQL/RAG providers.
    original_fork = events_dev_module.fork_with_evidence_cache

    def bad_fork(
        cache: _ForkEvidenceCache,
        problem: SolverProblem,
    ) -> object:
        cache.sql_lookup("SELECT recompute")
        cache.rag_lookup("recompute contracts")
        return original_fork(cache, problem)

    monkeypatch.setattr(events_dev_module, "fork_with_evidence_cache", bad_fork)
    recompute_report = run_events_dev_eval(seed=202701, limit=1)
    assert _metric_failed(recompute_report, "zero_recompute_rate")

    monkeypatch.undo()
    # LLM cost regression: decision engine accounting reports non-zero EUR.
    monkeypatch.setattr(
        events_dev_module,
        "_decision_cost",
        lambda event: (0.01, "llm"),
    )
    cost_report = run_events_dev_eval(seed=202701, limit=1)
    assert _metric_failed(cost_report, "llm_cost_eur_per_event")


def _outcome(
    index: int,
    incident_id: str,
    *,
    detected: bool = True,
    accepted: bool = True,
    covered_count: int = 9,
    zero_recompute: bool = True,
    llm_cost_eur: float = 0.0,
) -> EventsDevOutcome:
    return EventsDevOutcome(
        event_id=f"EVT-DEV-{index:03d}",
        incident_id=incident_id,
        family="terminal_cascade",
        event_type="PORT_STRIKE",
        detected_event_type="PORT_STRIKE" if detected else None,
        detected=detected,
        recommendation="APPROVE_OPTIMAL_PLAN",
        recommendation_accepted=accepted,
        plan_status="OPTIMAL",
        p90_predicted_eur=1000.0,
        p90_holdout_total=10,
        p90_covered_count=covered_count,
        zero_recompute=zero_recompute,
        llm_cost_eur=llm_cost_eur,
        decision_engine="deterministic",
    )


def _report(
    outcomes: tuple[EventsDevOutcome, ...],
    *,
    seed: int = 202701,
    metadata_overrides: dict[str, object] | None = None,
    fork_latencies_ms: list[float] | None = None,
) -> EvalReport:
    latencies = (
        fork_latencies_ms
        if fork_latencies_ms is not None
        else [100.0 for _ in outcomes]
    )
    metrics = compute_events_dev_metrics(outcomes, fork_latencies_ms=latencies)
    metadata: dict[str, object] = {
        "source_split": "dev",
        "golden_split_isolated": True,
        "golden_incidents_used": 0,
        "event_outcomes": [item.model_dump(mode="json") for item in outcomes],
        "runtime_fork_latencies_ms": latencies,
    }
    if metadata_overrides:
        metadata.update(metadata_overrides)
    return EvalReport(
        split="events_dev",
        seed=seed,
        incidents_total=EVENTS_DEV_TOTAL,
        incidents_evaluated=len(outcomes),
        elapsed_seconds=1.0,
        metrics=metrics,
        all_passed=all(item.passed for item in metrics),
        metadata=metadata,
    )


def _healthy_report() -> EvalReport:
    dev_ids = _dev_incident_ids()
    return _report(
        tuple(
            _outcome(index, dev_ids[index - 1])
            for index in range(1, EVENTS_DEV_TOTAL + 1)
        )
    )


def test_events_dev_gate_passes_healthy_and_fails_every_metric_regression() -> None:
    healthy = _healthy_report()
    assert tuple(metric.name for metric in healthy.metrics) == EVENTS_DEV_METRIC_NAMES
    assert gate_module.evaluate_events_dev_report(healthy).passed is True

    dev_ids = _dev_incident_ids()
    healthy_outcomes = tuple(
        _outcome(index, dev_ids[index - 1]) for index in range(1, EVENTS_DEV_TOTAL + 1)
    )
    regressions: dict[str, tuple[tuple[EventsDevOutcome, ...], list[float]]] = {
        "event_detection_rate": (
            tuple(
                _outcome(index, dev_ids[index - 1], detected=index > 5)
                for index in range(1, EVENTS_DEV_TOTAL + 1)
            ),
            [100.0] * EVENTS_DEV_TOTAL,
        ),
        "recommendation_acceptance_rate": (
            tuple(
                _outcome(index, dev_ids[index - 1], accepted=index > 5)
                for index in range(1, EVENTS_DEV_TOTAL + 1)
            ),
            [100.0] * EVENTS_DEV_TOTAL,
        ),
        "p90_calibration_coverage": (
            tuple(
                _outcome(
                    index,
                    dev_ids[index - 1],
                    covered_count=0 if index <= 10 else 9,
                )
                for index in range(1, EVENTS_DEV_TOTAL + 1)
            ),
            [100.0] * EVENTS_DEV_TOTAL,
        ),
        "fork_p95_latency_ms": (
            healthy_outcomes,
            [
                500.0 if index >= 29 else 100.0
                for index in range(1, EVENTS_DEV_TOTAL + 1)
            ],
        ),
        "zero_recompute_rate": (
            tuple(
                _outcome(
                    index,
                    dev_ids[index - 1],
                    zero_recompute=index != 1,
                )
                for index in range(1, EVENTS_DEV_TOTAL + 1)
            ),
            [100.0] * EVENTS_DEV_TOTAL,
        ),
        "llm_cost_eur_per_event": (
            tuple(
                _outcome(
                    index,
                    dev_ids[index - 1],
                    llm_cost_eur=0.01 if index == 1 else 0.0,
                )
                for index in range(1, EVENTS_DEV_TOTAL + 1)
            ),
            [100.0] * EVENTS_DEV_TOTAL,
        ),
    }
    for metric_name, (outcomes, latencies) in regressions.items():
        regressed = _report(outcomes, fork_latencies_ms=latencies)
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
        assert verdict.passed is False, metric_name
        assert any(metric_name in failure for failure in verdict.failures), metric_name


def test_events_dev_gate_rejects_fabricated_golden_incidents() -> None:
    golden_ids = _golden_incident_ids()
    fabricated = _report(
        tuple(
            _outcome(index, golden_ids[(index - 1) % len(golden_ids)])
            for index in range(1, EVENTS_DEV_TOTAL + 1)
        ),
        metadata_overrides={
            "source_split": "dev",
            "golden_split_isolated": True,
            "golden_incidents_used": 0,
        },
    )
    verdict = gate_module.evaluate_events_dev_report(fabricated)
    assert verdict.passed is False
    assert any("golden_isolation" in failure for failure in verdict.failures)


def test_gate_cli_does_not_skip_default_v1_report_with_events_dev_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    events_path = tmp_path / "eval_events_dev.json"
    events_path.write_text(
        json.dumps(_healthy_report().model_dump(mode="json")),
        encoding="utf-8",
    )
    # Default v1 report is missing under tmp cwd, so --events-dev-report alone
    # must fail closed instead of silently gating only events_dev.
    assert gate_module.main(["--events-dev-report", str(events_path)]) == 1
    # Explicit --eval-report auto-detects the events_dev split and gates it.
    assert gate_module.main(["--eval-report", str(events_path)]) == 0
