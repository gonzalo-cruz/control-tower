"""Deterministic CI eval gate for the Control Tower (F3-04).

Evaluates saved ``uv run eval`` and ``uv run chaos`` JSON reports against the
thresholds in ``docs/08-evaluation-design.md``. Eval metrics are recomputed
from per-incident outcomes instead of trusting serialized ``passed`` flags, so
an upstream regression (a bypassed CRITICAL contradiction, a relaxed ADR or
capacity check, or an unverified waiver ROI) always exits non-zero in CI.
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from control_tower.evals.events_dev_metrics import (
    EVENTS_DEV_METRIC_NAMES,
    EVENTS_DEV_THRESHOLDS,
    EVENTS_DEV_TOTAL,
    EventsDevOutcome,
    compute_events_dev_metrics,
)
from control_tower.evals.metrics import (
    EvalReport,
    MetricResult,
    compute_metrics,
)

logger = logging.getLogger(__name__)

DEFAULT_EVAL_REPORT = Path("data/evals/eval_dev.json")
DEFAULT_CHAOS_REPORT = Path("data/outputs/chaos_report.json")
DEV_INCIDENT_COUNT = 30
CHAOS_SCENARIO_COUNT = 6
CHAOS_SCENARIO_IDS: tuple[str, ...] = (
    "CH-01",
    "CH-02",
    "CH-03",
    "CH-04",
    "CH-05",
    "CH-06",
)

# Canonical thresholds from docs/08-evaluation-design.md §3.
GATE_THRESHOLDS: dict[str, str] = {
    "sql_impact_exact_match": ">= 95%",
    "sql_recovery_rate": ">= 90%",
    "citation_faithfulness": ">= 98%",
    "bbox_citation_validity": "== 100%",
    "contradiction_detection_f1": "F1 >= 0.92 & 0 FN on CRITICAL",
    "plan_mathematical_validity": "== 100%",
    "optimality_gap_pct": "<= 2.0%",
    "waiver_arbitrage_precision_and_roi": (
        "precision >= 95% & 100% solver-verified ROI"
    ),
    "time_travel_zero_recompute": "== 100%",
    "cost_and_latency": ("< 0.03 EUR/incident & E2E p95 < 12 s & fork < 300 ms"),
}

_FROZEN = ConfigDict(frozen=True, extra="forbid")


class GateCheck(BaseModel):
    """One deterministic threshold check with observed value and threshold."""

    model_config = _FROZEN

    name: str
    passed: bool
    observed: str
    threshold: str
    detail: str = ""


class GateReport(BaseModel):
    """Aggregated eval/chaos gate result rendered by the CLI and tests."""

    model_config = _FROZEN

    passed: bool
    checks: tuple[GateCheck, ...]
    failures: tuple[str, ...] = ()

    def render(self) -> str:
        """Render a compact human-readable PASS/FAIL table."""
        header = "GATE PASS" if self.passed else "GATE FAIL"
        lines = [header]
        for check in self.checks:
            status = "PASS" if check.passed else "FAIL"
            line = (
                f"[{status}] {check.name}: observed={check.observed} "
                f"threshold={check.threshold}"
            )
            if check.detail:
                line = f"{line} ({check.detail})"
            lines.append(line)
        return "\n".join(lines)


class _ChaosScenario(BaseModel):
    """Minimal projection of a chaos scenario result from the JSON report."""

    model_config = ConfigDict(extra="ignore")

    scenario_id: str
    status: str
    passed: bool | None = None
    error: str | None = None
    evidence: dict[str, Any] = Field(default_factory=dict)


class _ChaosReportPayload(BaseModel):
    """Minimal projection of the chaos report payload consumed by the API."""

    model_config = ConfigDict(extra="ignore")

    schema_version: str
    total: int
    passed: int
    failed: int
    all_passed: bool
    scenarios: tuple[_ChaosScenario, ...] = ()


def _build_report(checks: Sequence[GateCheck]) -> GateReport:
    failures = tuple(
        f"{check.name}: observed={check.observed} threshold={check.threshold}"
        for check in checks
        if not check.passed
    )
    return GateReport(
        passed=not failures,
        checks=tuple(checks),
        failures=failures,
    )


def _invalid_check(name: str, detail: str) -> GateReport:
    return _build_report(
        (
            GateCheck(
                name=name,
                passed=False,
                observed="invalid payload",
                threshold="valid report schema",
                detail=detail,
            ),
        )
    )


def _metric_check(
    metrics: Mapping[str, MetricResult],
    name: str,
    *,
    passed: bool,
    observed: str,
    detail: str = "",
) -> GateCheck:
    if name not in metrics:
        return GateCheck(
            name=name,
            passed=False,
            observed="missing metric",
            threshold=GATE_THRESHOLDS[name],
            detail="compute_metrics did not emit this metric",
        )
    return GateCheck(
        name=name,
        passed=passed,
        observed=observed,
        threshold=GATE_THRESHOLDS[name],
        detail=detail,
    )


def _detail_float(metric: MetricResult, key: str) -> float | None:
    """Return a numeric detail key or ``None`` so the gate fails closed."""
    raw: Any = metric.details.get(key)
    if isinstance(raw, bool) or not isinstance(raw, int | float):
        return None
    return float(raw)


def _detail_int(metric: MetricResult, key: str) -> int | None:
    """Return an integer detail key or ``None`` so the gate fails closed."""
    raw: Any = metric.details.get(key)
    if isinstance(raw, bool) or not isinstance(raw, int):
        return None
    return raw


def _missing_detail_check(name: str, key: str) -> GateCheck:
    return GateCheck(
        name=name,
        passed=False,
        observed=f"missing/invalid detail {key!r}",
        threshold=GATE_THRESHOLDS[name],
        detail="metric details schema mismatch (fail closed)",
    )


def _missing_check(name: str) -> GateCheck:
    return GateCheck(
        name=name,
        passed=False,
        observed="missing metric",
        threshold=GATE_THRESHOLDS[name],
        detail="compute_metrics did not emit this metric",
    )


def _eval_metric_checks(
    metrics: Mapping[str, MetricResult],
) -> list[GateCheck]:
    checks: list[GateCheck] = []

    sql_exact = metrics.get("sql_impact_exact_match")
    checks.append(
        _metric_check(
            metrics,
            "sql_impact_exact_match",
            passed=sql_exact is not None and sql_exact.value >= 95.0,
            observed=(
                f"{sql_exact.value:.4f}%" if sql_exact is not None else "missing"
            ),
        )
    )

    sql_recovery = metrics.get("sql_recovery_rate")
    checks.append(
        _metric_check(
            metrics,
            "sql_recovery_rate",
            passed=sql_recovery is not None and sql_recovery.value >= 90.0,
            observed=(
                f"{sql_recovery.value:.4f}%" if sql_recovery is not None else "missing"
            ),
        )
    )

    citation = metrics.get("citation_faithfulness")
    if citation is None:
        checks.append(_missing_check("citation_faithfulness"))
    else:
        valid = _detail_int(citation, "valid")
        total = _detail_int(citation, "total")
        if valid is None:
            checks.append(_missing_detail_check("citation_faithfulness", "valid"))
        elif total is None:
            checks.append(_missing_detail_check("citation_faithfulness", "total"))
        else:
            checks.append(
                _metric_check(
                    metrics,
                    "citation_faithfulness",
                    passed=citation.value >= 98.0 and total > 0,
                    observed=(f"{citation.value:.4f}% (citations={valid}/{total})"),
                    detail="" if total > 0 else "zero citation coverage (vacuous)",
                )
            )

    bbox = metrics.get("bbox_citation_validity")
    if bbox is None:
        checks.append(_missing_check("bbox_citation_validity"))
    else:
        valid = _detail_int(bbox, "valid")
        total = _detail_int(bbox, "total")
        if valid is None:
            checks.append(_missing_detail_check("bbox_citation_validity", "valid"))
        elif total is None:
            checks.append(_missing_detail_check("bbox_citation_validity", "total"))
        else:
            checks.append(
                _metric_check(
                    metrics,
                    "bbox_citation_validity",
                    passed=math.isclose(bbox.value, 100.0, abs_tol=1e-9) and total > 0,
                    observed=f"{bbox.value:.4f}% (valid={valid}/{total})",
                    detail="" if total > 0 else "zero citation coverage (vacuous)",
                )
            )

    contradiction = metrics.get("contradiction_detection_f1")
    if contradiction is None:
        checks.append(_missing_check("contradiction_detection_f1"))
    else:
        critical_fn = _detail_int(contradiction, "critical_fn")
        critical_gt = _detail_int(contradiction, "critical_gt")
        if critical_fn is None:
            checks.append(
                _missing_detail_check("contradiction_detection_f1", "critical_fn")
            )
        elif critical_gt is None:
            checks.append(
                _missing_detail_check("contradiction_detection_f1", "critical_gt")
            )
        else:
            checks.append(
                _metric_check(
                    metrics,
                    "contradiction_detection_f1",
                    passed=(
                        contradiction.value >= 0.92
                        and critical_fn == 0
                        and critical_gt > 0
                    ),
                    observed=(
                        f"F1={contradiction.value:.4f}, "
                        f"critical_fn={critical_fn}, critical_gt={critical_gt}"
                    ),
                    detail=(
                        ""
                        if critical_gt > 0
                        else "zero CRITICAL contradiction coverage (vacuous)"
                    ),
                )
            )

    plan = metrics.get("plan_mathematical_validity")
    if plan is None:
        checks.append(_missing_check("plan_mathematical_validity"))
    else:
        valid = _detail_int(plan, "valid")
        total = _detail_int(plan, "total")
        if valid is None:
            checks.append(_missing_detail_check("plan_mathematical_validity", "valid"))
        elif total is None:
            checks.append(_missing_detail_check("plan_mathematical_validity", "total"))
        else:
            checks.append(
                _metric_check(
                    metrics,
                    "plan_mathematical_validity",
                    passed=(
                        math.isclose(plan.value, 100.0, abs_tol=1e-9)
                        and total > 0
                        and valid == total
                    ),
                    observed=f"{plan.value:.4f}% valid={valid}/{total}",
                )
            )

    gap = metrics.get("optimality_gap_pct")
    if gap is None:
        checks.append(_missing_check("optimality_gap_pct"))
    else:
        anchors = _detail_int(gap, "anchors_evaluated")
        max_gap = _detail_float(gap, "max_gap_pct")
        if anchors is None:
            checks.append(
                _missing_detail_check("optimality_gap_pct", "anchors_evaluated")
            )
        elif max_gap is None:
            checks.append(_missing_detail_check("optimality_gap_pct", "max_gap_pct"))
        else:
            checks.append(
                _metric_check(
                    metrics,
                    "optimality_gap_pct",
                    passed=gap.value <= 2.0 and anchors > 0,
                    observed=(f"{gap.value:.4f}% anchors_evaluated={anchors}"),
                    detail=(
                        f"max_gap_pct={max_gap:.4f}"
                        if anchors > 0
                        else "zero Pareto anchors evaluated (vacuous)"
                    ),
                )
            )

    waiver = metrics.get("waiver_arbitrage_precision_and_roi")
    if waiver is None:
        checks.append(_missing_check("waiver_arbitrage_precision_and_roi"))
    else:
        precision = _detail_float(waiver, "precision_pct")
        roi = _detail_float(waiver, "solver_verified_roi_pct")
        proposals = _detail_int(waiver, "proposals")
        valid = _detail_int(waiver, "valid")
        if precision is None:
            checks.append(
                _missing_detail_check(
                    "waiver_arbitrage_precision_and_roi", "precision_pct"
                )
            )
        elif roi is None:
            checks.append(
                _missing_detail_check(
                    "waiver_arbitrage_precision_and_roi",
                    "solver_verified_roi_pct",
                )
            )
        elif proposals is None:
            checks.append(
                _missing_detail_check("waiver_arbitrage_precision_and_roi", "proposals")
            )
        elif valid is None:
            checks.append(
                _missing_detail_check("waiver_arbitrage_precision_and_roi", "valid")
            )
        else:
            checks.append(
                _metric_check(
                    metrics,
                    "waiver_arbitrage_precision_and_roi",
                    passed=(
                        precision >= 95.0
                        and math.isclose(roi, 100.0, abs_tol=1e-9)
                        and proposals > 0
                    ),
                    observed=(
                        f"precision={precision:.4f}%, "
                        f"solver_verified_roi={roi:.4f}%, proposals={proposals}"
                    ),
                    detail=(
                        f"valid={valid}"
                        if proposals > 0
                        else "zero waiver proposals (vacuous)"
                    ),
                )
            )

    time_travel = metrics.get("time_travel_zero_recompute")
    if time_travel is None:
        checks.append(_missing_check("time_travel_zero_recompute"))
    else:
        zero_recompute = _detail_int(time_travel, "zero_recompute_incidents")
        total = _detail_int(time_travel, "total")
        if zero_recompute is None:
            checks.append(
                _missing_detail_check(
                    "time_travel_zero_recompute", "zero_recompute_incidents"
                )
            )
        elif total is None:
            checks.append(_missing_detail_check("time_travel_zero_recompute", "total"))
        else:
            checks.append(
                _metric_check(
                    metrics,
                    "time_travel_zero_recompute",
                    passed=(
                        math.isclose(time_travel.value, 100.0, abs_tol=1e-9)
                        and total > 0
                        and zero_recompute == total
                    ),
                    observed=(
                        f"{time_travel.value:.4f}% "
                        f"zero_recompute={zero_recompute}/{total}"
                    ),
                )
            )

    cost = metrics.get("cost_and_latency")
    if cost is None:
        checks.append(_missing_check("cost_and_latency"))
    else:
        mean_cost = _detail_float(cost, "mean_cost_eur_per_incident")
        e2e_p95 = _detail_float(cost, "e2e_p95_latency_ms")
        fork_mean = _detail_float(cost, "fork_mean_latency_ms")
        fork_p95 = _detail_float(cost, "fork_p95_latency_ms")
        required: tuple[tuple[str, float | None], ...] = (
            ("mean_cost_eur_per_incident", mean_cost),
            ("e2e_p95_latency_ms", e2e_p95),
            ("fork_mean_latency_ms", fork_mean),
            ("fork_p95_latency_ms", fork_p95),
        )
        missing_key = next((key for key, value in required if value is None), None)
        if (
            missing_key is not None
            or mean_cost is None
            or e2e_p95 is None
            or fork_mean is None
            or fork_p95 is None
        ):
            checks.append(
                _missing_detail_check(
                    "cost_and_latency", missing_key or "cost_and_latency"
                )
            )
        else:
            checks.append(
                _metric_check(
                    metrics,
                    "cost_and_latency",
                    passed=(
                        mean_cost < 0.03
                        and e2e_p95 < 12_000.0
                        and fork_mean < 300.0
                        and fork_p95 < 300.0
                    ),
                    observed=(
                        f"cost={mean_cost:.6f}EUR/incident, "
                        f"e2e_p95={e2e_p95:.1f}ms, "
                        f"fork_mean={fork_mean:.1f}ms, "
                        f"fork_p95={fork_p95:.1f}ms"
                    ),
                )
            )

    return checks


def evaluate_eval_report(
    payload: Mapping[str, Any] | EvalReport,
) -> GateReport:
    """Evaluate a dev eval report against docs/08 metric thresholds.

    Metrics are recomputed from ``incident_outcomes`` so stale or tampered
    ``metrics[*].passed`` flags cannot mask a regression.
    """
    try:
        report = (
            payload
            if isinstance(payload, EvalReport)
            else EvalReport.model_validate(payload)
        )
    except ValidationError as exc:
        return _invalid_check("eval:report_schema", str(exc))
    if report.split == "events_dev":
        return evaluate_events_dev_report(report)

    checks: list[GateCheck] = [
        GateCheck(
            name="eval:split",
            passed=report.split == "dev",
            observed=report.split,
            threshold="dev (golden is never gated in CI)",
        ),
        GateCheck(
            name="eval:dev_incident_count",
            passed=(
                report.incidents_total == DEV_INCIDENT_COUNT
                and report.incidents_evaluated == DEV_INCIDENT_COUNT
                and len(report.incident_outcomes) == DEV_INCIDENT_COUNT
            ),
            observed=(
                f"total={report.incidents_total}, "
                f"evaluated={report.incidents_evaluated}, "
                f"outcomes={len(report.incident_outcomes)}"
            ),
            threshold=f"== {DEV_INCIDENT_COUNT} dev incidents",
        ),
    ]

    if not report.incident_outcomes:
        checks.append(
            GateCheck(
                name="eval:incident_outcomes",
                passed=False,
                observed="0 outcomes",
                threshold="> 0 outcomes",
            )
        )
        return _build_report(checks)

    computed = compute_metrics(report.incident_outcomes)
    metrics = {metric.name: metric for metric in computed}
    checks.extend(_eval_metric_checks(metrics))
    return _build_report(checks)


def evaluate_events_dev_report(
    payload: Mapping[str, Any] | EvalReport,
) -> GateReport:
    """Evaluate the isolated v2.0 ``events_dev`` report against its thresholds.

    Metrics are recomputed from ``metadata.event_outcomes`` (never trusting
    serialized ``passed`` flags) and the split must remain isolated from golden.
    """
    try:
        report = (
            payload
            if isinstance(payload, EvalReport)
            else EvalReport.model_validate(payload)
        )
    except ValidationError as exc:
        return _invalid_check("events_dev:report_schema", str(exc))
    raw_outcomes = report.metadata.get("event_outcomes")
    if not isinstance(raw_outcomes, list):
        return _invalid_check(
            "events_dev:event_outcomes",
            "metadata.event_outcomes must be a list",
        )
    try:
        outcomes = tuple(
            EventsDevOutcome.model_validate(item)
            for item in raw_outcomes
            if isinstance(item, Mapping)
        )
    except ValidationError as exc:
        return _invalid_check("events_dev:event_outcomes_schema", str(exc))
    if len(outcomes) != len(raw_outcomes):
        return _invalid_check(
            "events_dev:event_outcomes_schema",
            "every event outcome must be a JSON object",
        )
    try:
        from control_tower.synthetic.generator import generate_dataset

        dev_ids = {
            item.incident_id
            for item in generate_dataset(seed=report.seed, split="dev").incidents
        }
        golden_ids = {
            item.incident_id
            for item in generate_dataset(seed=report.seed, split="golden").incidents
        }
    except Exception as exc:  # pragma: no cover - defensive isolation guard
        return _invalid_check(
            "events_dev:golden_isolation",
            f"could not derive split incident ids for seed={report.seed}: {exc}",
        )
    observed_ids = {outcome.incident_id for outcome in outcomes}
    golden_overlap = sorted(observed_ids & golden_ids)
    non_dev_ids = sorted(observed_ids - dev_ids)
    isolation_passed = (
        report.metadata.get("source_split") == "dev"
        and report.metadata.get("golden_split_isolated") is True
        and report.metadata.get("golden_incidents_used") == 0
        and not golden_overlap
        and not non_dev_ids
    )
    checks: list[GateCheck] = [
        GateCheck(
            name="events_dev:split",
            passed=report.split == "events_dev",
            observed=report.split,
            threshold="events_dev",
        ),
        GateCheck(
            name="events_dev:count",
            passed=(
                report.incidents_total == EVENTS_DEV_TOTAL
                and report.incidents_evaluated == EVENTS_DEV_TOTAL
                and len(outcomes) == EVENTS_DEV_TOTAL
            ),
            observed=(
                f"total={report.incidents_total}, "
                f"evaluated={report.incidents_evaluated}, "
                f"outcomes={len(outcomes)}"
            ),
            threshold=f"== {EVENTS_DEV_TOTAL} isolated events",
        ),
        GateCheck(
            name="events_dev:golden_isolation",
            passed=isolation_passed,
            observed=(
                f"source_split={report.metadata.get('source_split')}, "
                "golden_split_isolated="
                f"{report.metadata.get('golden_split_isolated')}, "
                f"golden_incidents_used="
                f"{report.metadata.get('golden_incidents_used')}, "
                f"golden_overlap={len(golden_overlap)}, "
                f"non_dev_ids={len(non_dev_ids)}"
            ),
            threshold=(
                "source_split=dev, 0 golden incidents used, all outcome "
                "incident_ids in dev and disjoint from golden"
            ),
        ),
    ]
    if not outcomes:
        checks.append(
            GateCheck(
                name="events_dev:outcomes",
                passed=False,
                observed="0 outcomes",
                threshold="> 0 outcomes",
            )
        )
        return _build_report(checks)
    raw_latencies = report.metadata.get("runtime_fork_latencies_ms")
    fork_latencies: list[float] | None = None
    if isinstance(raw_latencies, list):
        parsed: list[float] = []
        for item in raw_latencies:
            if isinstance(item, bool) or not isinstance(item, int | float):
                parsed = []
                break
            parsed.append(float(item))
        if len(parsed) == len(raw_latencies):
            fork_latencies = parsed
    computed = compute_events_dev_metrics(
        outcomes,
        fork_latencies_ms=fork_latencies,
    )
    computed_names = tuple(metric.name for metric in computed)
    checks.append(
        GateCheck(
            name="events_dev:metric_names",
            passed=computed_names == EVENTS_DEV_METRIC_NAMES,
            observed=",".join(computed_names),
            threshold=",".join(EVENTS_DEV_METRIC_NAMES),
        )
    )
    for metric in computed:
        threshold = EVENTS_DEV_THRESHOLDS[metric.name]
        checks.append(
            GateCheck(
                name=f"events_dev:{metric.name}",
                passed=metric.passed,
                observed=f"{metric.value:g} {metric.unit}",
                threshold=threshold,
            )
        )
    return _build_report(checks)


def evaluate_chaos_report(payload: Mapping[str, Any]) -> GateReport:
    """Evaluate a chaos report against the docs/08 6/6 PASS criterion."""
    try:
        report = _ChaosReportPayload.model_validate(payload)
    except ValidationError as exc:
        return _invalid_check("chaos:report_schema", str(exc))

    checks: list[GateCheck] = [
        GateCheck(
            name="chaos:schema_version",
            passed=report.schema_version == "1.0",
            observed=report.schema_version,
            threshold="== 1.0",
        ),
        GateCheck(
            name="chaos:all_passed",
            passed=(
                report.total == CHAOS_SCENARIO_COUNT
                and report.passed == CHAOS_SCENARIO_COUNT
                and report.failed == 0
                and report.all_passed
            ),
            observed=(
                f"passed={report.passed}/{report.total}, "
                f"failed={report.failed}, all_passed={report.all_passed}"
            ),
            threshold=f"== {CHAOS_SCENARIO_COUNT}/{CHAOS_SCENARIO_COUNT} PASS",
        ),
    ]

    observed_ids = tuple(scenario.scenario_id for scenario in report.scenarios)
    checks.append(
        GateCheck(
            name="chaos:scenario_ids",
            passed=(
                len(observed_ids) == CHAOS_SCENARIO_COUNT
                and set(observed_ids) == set(CHAOS_SCENARIO_IDS)
            ),
            observed=",".join(observed_ids) or "none",
            threshold=",".join(CHAOS_SCENARIO_IDS),
        )
    )
    for scenario in report.scenarios:
        checks.append(
            GateCheck(
                name=f"chaos:{scenario.scenario_id}",
                passed=(
                    scenario.status == "PASS"
                    and scenario.passed is True
                    and scenario.error is None
                ),
                observed=(
                    f"status={scenario.status}, passed={scenario.passed}, "
                    f"error={scenario.error!r}"
                ),
                threshold="status=PASS, passed=True, error=None",
            )
        )
    return _build_report(checks)


def combine_gate_reports(reports: Sequence[GateReport]) -> GateReport:
    """Merge eval and chaos gate reports into one CI verdict."""
    checks = tuple(check for report in reports for check in report.checks)
    return _build_report(checks)


def _load_json_report(path: Path) -> Mapping[str, Any]:
    raw: Any = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Report {path} must be a JSON object")
    return raw


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Enforce docs/08 eval metric thresholds (and optional chaos 6/6) "
            "from saved JSON reports; exits 1 on any failure."
        )
    )
    parser.add_argument(
        "--eval-report",
        type=Path,
        default=DEFAULT_EVAL_REPORT,
        help=(
            "Path to eval_<split>.json (default: "
            f"{DEFAULT_EVAL_REPORT}; auto-detects events_dev split)."
        ),
    )
    parser.add_argument(
        "--events-dev-report",
        type=Path,
        default=None,
        help="Optional v2.0 events_dev eval JSON report to gate.",
    )
    parser.add_argument(
        "--chaos-report",
        type=Path,
        default=None,
        help=(
            "Optional chaos_report.json path; when given, enforces CH-01..CH-06 "
            f"all PASS (example: {DEFAULT_CHAOS_REPORT})."
        ),
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint returning 0 only when every gate check passes."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(levelname)s %(message)s",
        stream=sys.stderr,
    )
    args = _build_parser().parse_args(list(argv) if argv is not None else None)
    reports: list[GateReport] = []
    eval_path = args.eval_report
    try:
        eval_payload = _load_json_report(eval_path)
    except (OSError, ValueError) as exc:
        logger.error("Could not read eval report %s: %s", eval_path, exc)
        return 1
    reports.append(evaluate_eval_report(eval_payload))
    if args.events_dev_report is not None:
        try:
            events_payload = _load_json_report(args.events_dev_report)
        except (OSError, ValueError) as exc:
            logger.error(
                "Could not read events_dev report %s: %s",
                args.events_dev_report,
                exc,
            )
            return 1
        reports.append(evaluate_events_dev_report(events_payload))
    if args.chaos_report is not None:
        try:
            chaos_payload = _load_json_report(args.chaos_report)
        except (OSError, ValueError) as exc:
            logger.error(
                "Could not read chaos report %s: %s",
                args.chaos_report,
                exc,
            )
            return 1
        reports.append(evaluate_chaos_report(chaos_payload))
    combined = combine_gate_reports(reports)
    sys.stdout.write(combined.render() + "\n")
    return 0 if combined.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
