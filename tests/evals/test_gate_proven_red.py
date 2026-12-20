"""Proven-red CI eval gate tests (F3-04).

Each regression mutates a healthy 30-incident dev report (leaving the stored
metric ``passed`` flags green, as a stale/buggy upstream report would) and
drives the real ``python -m control_tower.evals.gate`` CLI: the healthy report
must exit 0, while every injected regression must exit 1.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import pytest

from control_tower.evals import gate as gate_module
from control_tower.evals.metrics import (
    EvalReport,
    IncidentOutcome,
    MetricResult,
    compute_metrics,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
FAMILIES = (
    "terminal_cascade",
    "port_corridor_storm",
    "multi_doc_legal_traps",
    "delta_schema_drift",
    "waiver_arbitrage",
)


def _healthy_outcomes() -> tuple[IncidentOutcome, ...]:
    outcomes: list[IncidentOutcome] = []
    for index in range(30):
        has_waiver = index < 4
        outcomes.append(
            IncidentOutcome(
                incident_id=f"INC-DEV-{index + 1:02d}",
                family=FAMILIES[index % len(FAMILIES)],
                sql_exact_match=True,
                sql_retry_recovered=True,
                citation_total=4,
                citation_faithful=4,
                bbox_valid=4,
                predicted_contradiction_classes=("stale_erp_vs_addendum_cliff",),
                expected_contradiction_classes=("stale_erp_vs_addendum_cliff",),
                critical_gt_count=1,
                critical_fn_count=0,
                plan_valid=True,
                optimality_gaps_pct=(0.5,),
                waiver_total=1 if has_waiver else 0,
                waiver_valid=1 if has_waiver else 0,
                waiver_roi_verified=1 if has_waiver else 0,
                fork_zero_recompute=True,
                fork_spy_zero=True,
                fork_trace_asserted=True,
                e2e_latency_ms=1200.0 + index,
                cost_eur=0.001,
                fork_latencies_ms=(200.0,),
                replay_fork_latencies_ms=(150.0,),
                plan_status="FEASIBLE",
            )
        )
    return tuple(outcomes)


def _healthy_eval_payload() -> dict[str, Any]:
    outcomes = _healthy_outcomes()
    metrics = compute_metrics(outcomes)
    report = EvalReport(
        split="dev",
        seed=202701,
        incidents_total=30,
        incidents_evaluated=30,
        elapsed_seconds=1.0,
        metrics=metrics,
        incident_outcomes=outcomes,
        all_passed=all(metric.passed for metric in metrics),
    )
    return report.model_dump(mode="json")


def _healthy_chaos_payload() -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "total": 6,
        "passed": 6,
        "failed": 0,
        "all_passed": True,
        "scenarios": [
            {
                "scenario_id": f"CH-{index:02d}",
                "status": "PASS",
                "passed": True,
                "error": None,
                "evidence": {"verified": True},
            }
            for index in range(1, 7)
        ],
    }


def _write_json(path: Path, payload: dict[str, Any]) -> Path:
    path.write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return path


def _run_gate(
    tmp_path: Path,
    *,
    eval_payload: dict[str, Any],
    chaos_payload: dict[str, Any] | None = None,
) -> subprocess.CompletedProcess[str]:
    eval_path = _write_json(tmp_path / "eval_dev.json", eval_payload)
    chaos_path = _write_json(
        tmp_path / "chaos_report.json",
        chaos_payload if chaos_payload is not None else _healthy_chaos_payload(),
    )
    env = dict(os.environ)
    existing_pythonpath = env.get("PYTHONPATH", "")
    src_path = str(PROJECT_ROOT / "src")
    env["PYTHONPATH"] = (
        f"{src_path}{os.pathsep}{existing_pythonpath}"
        if existing_pythonpath
        else src_path
    )
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "control_tower.evals.gate",
            "--eval-report",
            str(eval_path),
            "--chaos-report",
            str(chaos_path),
        ],
        cwd=PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_gate_passes_on_healthy_dev_and_chaos_reports(tmp_path: Path) -> None:
    payload = _healthy_eval_payload()
    assert payload["all_passed"] is True
    assert all(metric["passed"] for metric in payload["metrics"])

    result = _run_gate(tmp_path, eval_payload=payload)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "GATE PASS" in result.stdout
    for metric_name in (
        "sql_impact_exact_match",
        "sql_recovery_rate",
        "citation_faithfulness",
        "bbox_citation_validity",
        "contradiction_detection_f1",
        "plan_mathematical_validity",
        "optimality_gap_pct",
        "waiver_arbitrage_precision_and_roi",
        "time_travel_zero_recompute",
        "cost_and_latency",
    ):
        assert f"[PASS] {metric_name}" in result.stdout


def test_proven_red_contradiction_bypass_exits_one(tmp_path: Path) -> None:
    payload = _healthy_eval_payload()
    assert payload["all_passed"] is True
    outcome = payload["incident_outcomes"][0]
    # Bypass the CRITICAL Addendum contradiction detector on one incident.
    outcome["predicted_contradiction_classes"] = []
    outcome["critical_fn_count"] = 1

    result = _run_gate(tmp_path, eval_payload=payload)

    assert result.returncode == 1, result.stdout + result.stderr
    assert "GATE FAIL" in result.stdout
    assert "[FAIL] contradiction_detection_f1" in result.stdout
    assert "critical_fn=1" in result.stdout


def test_proven_red_adr_capacity_relaxation_exits_one(tmp_path: Path) -> None:
    payload = _healthy_eval_payload()
    assert payload["all_passed"] is True
    outcome = payload["incident_outcomes"][0]
    # Relax ADR Class 3 segregation / lane capacity; verifier rejects the plan.
    outcome["plan_valid"] = False
    outcome["plan_status"] = "INVALID:adr_segregation_or_capacity_relaxed"

    result = _run_gate(tmp_path, eval_payload=payload)

    assert result.returncode == 1, result.stdout + result.stderr
    assert "GATE FAIL" in result.stdout
    assert "[FAIL] plan_mathematical_validity" in result.stdout
    assert "valid=29/30" in result.stdout


def test_proven_red_unverified_waiver_roi_exits_one(tmp_path: Path) -> None:
    payload = _healthy_eval_payload()
    assert payload["all_passed"] is True
    outcome = payload["incident_outcomes"][0]
    assert outcome["waiver_total"] == 1
    # Accept an UnlockMove whose solver-verified net ROI was not proven.
    outcome["waiver_roi_verified"] = 0
    outcome["waiver_invalid_reasons"] = ["waiver_net_roi_mismatch"]

    result = _run_gate(tmp_path, eval_payload=payload)

    assert result.returncode == 1, result.stdout + result.stderr
    assert "GATE FAIL" in result.stdout
    assert "[FAIL] waiver_arbitrage_precision_and_roi" in result.stdout
    assert "solver_verified_roi=75.0000%" in result.stdout


def test_gate_fails_when_a_chaos_scenario_is_red(tmp_path: Path) -> None:
    chaos_payload = _healthy_chaos_payload()
    scenarios = cast(list[dict[str, Any]], chaos_payload["scenarios"])
    scenarios[5]["status"] = "FAIL"
    scenarios[5]["passed"] = False
    scenarios[5]["error"] = "CH-06 rescue missing"
    chaos_payload["passed"] = 5
    chaos_payload["failed"] = 1
    chaos_payload["all_passed"] = False

    result = _run_gate(
        tmp_path,
        eval_payload=_healthy_eval_payload(),
        chaos_payload=chaos_payload,
    )

    assert result.returncode == 1, result.stdout + result.stderr
    assert "GATE FAIL" in result.stdout
    assert "[FAIL] chaos:CH-06" in result.stdout


def _zero_contradictions(payload: dict[str, Any]) -> None:
    for outcome in payload["incident_outcomes"]:
        outcome["expected_contradiction_classes"] = []
        outcome["predicted_contradiction_classes"] = []
        outcome["critical_gt_count"] = 0
        outcome["critical_fn_count"] = 0


def _zero_waivers(payload: dict[str, Any]) -> None:
    for outcome in payload["incident_outcomes"]:
        outcome["waiver_total"] = 0
        outcome["waiver_valid"] = 0
        outcome["waiver_roi_verified"] = 0


def _zero_citations(payload: dict[str, Any]) -> None:
    for outcome in payload["incident_outcomes"]:
        outcome["citation_total"] = 0
        outcome["citation_faithful"] = 0
        outcome["bbox_valid"] = 0


def _zero_anchors(payload: dict[str, Any]) -> None:
    for outcome in payload["incident_outcomes"]:
        outcome["optimality_gaps_pct"] = []


@pytest.mark.parametrize(
    ("mutator", "metric_name", "observed_fragment"),
    [
        pytest.param(
            _zero_contradictions,
            "contradiction_detection_f1",
            "critical_gt=0",
            id="zero-critical-contradictions",
        ),
        pytest.param(
            _zero_waivers,
            "waiver_arbitrage_precision_and_roi",
            "proposals=0",
            id="zero-waiver-proposals",
        ),
        pytest.param(
            _zero_citations,
            "citation_faithfulness",
            "citations=0/0",
            id="zero-citations",
        ),
        pytest.param(
            _zero_anchors,
            "optimality_gap_pct",
            "anchors_evaluated=0",
            id="zero-pareto-anchors",
        ),
    ],
)
def test_gate_fails_on_vacuous_zero_coverage_metrics(
    tmp_path: Path,
    mutator: Callable[[dict[str, Any]], None],
    metric_name: str,
    observed_fragment: str,
) -> None:
    payload = _healthy_eval_payload()
    mutator(payload)

    result = _run_gate(tmp_path, eval_payload=payload)

    assert result.returncode == 1, result.stdout + result.stderr
    assert "GATE FAIL" in result.stdout
    assert f"[FAIL] {metric_name}" in result.stdout
    assert observed_fragment in result.stdout


def test_proven_red_fork_p95_spike_exits_one(tmp_path: Path) -> None:
    payload = _healthy_eval_payload()
    # 10/30 forks at 500 ms: mean stays < 300 ms (266.7) but p95 fails.
    for outcome in payload["incident_outcomes"][:10]:
        outcome["replay_fork_latencies_ms"] = [500.0]

    result = _run_gate(tmp_path, eval_payload=payload)

    assert result.returncode == 1, result.stdout + result.stderr
    assert "GATE FAIL" in result.stdout
    assert "[FAIL] cost_and_latency" in result.stdout
    assert "fork_mean=266.7ms" in result.stdout
    assert "fork_p95=500.0ms" in result.stdout


@pytest.mark.parametrize(
    ("metric_name", "detail_key"),
    [
        ("citation_faithfulness", "total"),
        ("bbox_citation_validity", "total"),
        ("contradiction_detection_f1", "critical_fn"),
        ("contradiction_detection_f1", "critical_gt"),
        ("plan_mathematical_validity", "valid"),
        ("optimality_gap_pct", "anchors_evaluated"),
        ("waiver_arbitrage_precision_and_roi", "solver_verified_roi_pct"),
        ("waiver_arbitrage_precision_and_roi", "proposals"),
        ("time_travel_zero_recompute", "zero_recompute_incidents"),
        ("cost_and_latency", "mean_cost_eur_per_incident"),
        ("cost_and_latency", "e2e_p95_latency_ms"),
        ("cost_and_latency", "fork_mean_latency_ms"),
        ("cost_and_latency", "fork_p95_latency_ms"),
    ],
)
def test_gate_fails_closed_when_metric_detail_key_is_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    metric_name: str,
    detail_key: str,
) -> None:
    payload = _healthy_eval_payload()
    eval_path = _write_json(tmp_path / "eval_dev.json", payload)
    original_compute_metrics = gate_module.compute_metrics  # type: ignore[attr-defined]

    def altered_compute_metrics(
        outcomes: tuple[IncidentOutcome, ...],
    ) -> tuple[MetricResult, ...]:
        changed: list[MetricResult] = []
        for metric in original_compute_metrics(outcomes):
            if metric.name == metric_name:
                details = dict(metric.details)
                details.pop(detail_key, None)
                metric = metric.model_copy(update={"details": details})
            changed.append(metric)
        return tuple(changed)

    monkeypatch.setattr(
        gate_module,
        "compute_metrics",
        altered_compute_metrics,
    )

    exit_code = gate_module.main(["--eval-report", str(eval_path)])
    captured = capsys.readouterr()

    assert exit_code == 1
    assert f"[FAIL] {metric_name}" in captured.out
    assert "missing/invalid detail" in captured.out
