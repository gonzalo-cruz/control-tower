"""Deterministic eval metric calculations and report serialization (F3-02).

All ten metrics in ``docs/08-evaluation-design.md`` are computed from
Labels-from-Source ground truth artifacts, PyMuPDF citation checks and pure
domain verifier results. No LLM-as-a-judge is used: every score is a
programmatic comparison against deterministic labels or solver/verifier output.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pymupdf
from pydantic import BaseModel, ConfigDict, Field

FROZEN = ConfigDict(frozen=True, extra="forbid")

_CITATION_CLAUSE_RE = re.compile(r"^\d+(?:\.\d+)+$")
_NUMBER_RE = re.compile(r"(?<![A-Za-z0-9])(\d[\d,]*(?:\.\d+)?)(?![A-Za-z0-9])")
_BBOX_PADDING_PT = 0.75


def normalize_whitespace(text: str) -> str:
    """Collapse whitespace so PDF text comparisons stay deterministic."""
    return " ".join(text.split())


def normalize_pdf_id(pdf_id: str) -> str:
    """Normalize generator ``.pdf`` suffixes against manifest document IDs."""
    cleaned = pdf_id.strip()
    return cleaned[:-4] if cleaned.endswith(".pdf") else cleaned


def percentile(values: Sequence[float], q: float) -> float:
    """Return the linearly-interpolated ``q``-th percentile (``0 <= q <= 100``)."""
    if not values:
        return 0.0
    if not 0.0 <= q <= 100.0:
        raise ValueError("percentile q must be within [0, 100]")
    ordered = sorted(float(value) for value in values)
    if len(ordered) == 1:
        return round(ordered[0], 4)
    position = (len(ordered) - 1) * (q / 100.0)
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return round(ordered[lower], 4)
    weight = position - lower
    return round(ordered[lower] * (1.0 - weight) + ordered[upper] * weight, 4)


def precision_recall_f1(tp: int, fp: int, fn: int) -> tuple[float, float, float]:
    """Return ``(precision, recall, f1)`` handling zero denominators."""
    precision = tp / (tp + fp) if tp + fp else 1.0
    recall = tp / (tp + fn) if tp + fn else 1.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return precision, recall, f1


def brier_score(samples: Sequence[tuple[float, bool]]) -> float:
    """Compute the Brier score over ``(probability, outcome)`` pairs."""
    if not samples:
        return 0.0
    total = 0.0
    for raw_probability, outcome in samples:
        probability = min(1.0, max(0.0, float(raw_probability)))
        label = 1.0 if outcome else 0.0
        total += (probability - label) ** 2
    return round(total / len(samples), 6)


def expected_calibration_error(
    samples: Sequence[tuple[float, bool]],
    *,
    bins: int = 10,
) -> float:
    """Compute equal-width Expected Calibration Error over confidence bins."""
    if not samples:
        return 0.0
    if bins <= 0:
        raise ValueError("bins must be positive")
    bucket_totals = [0 for _ in range(bins)]
    bucket_confidence = [0.0 for _ in range(bins)]
    bucket_correct = [0.0 for _ in range(bins)]
    for raw_probability, outcome in samples:
        probability = min(1.0, max(0.0, float(raw_probability)))
        index = min(bins - 1, int(probability * bins))
        bucket_totals[index] += 1
        bucket_confidence[index] += probability
        bucket_correct[index] += 1.0 if outcome else 0.0
    total = len(samples)
    ece = 0.0
    for count, confidence_sum, correct_sum in zip(
        bucket_totals, bucket_confidence, bucket_correct, strict=True
    ):
        if count == 0:
            continue
        avg_confidence = confidence_sum / count
        accuracy = correct_sum / count
        ece += (count / total) * abs(avg_confidence - accuracy)
    return round(ece, 6)


class MetricResult(BaseModel):
    """One scored metric with its docs/08 threshold and pass/fail status."""

    model_config = FROZEN

    name: str
    value: float
    unit: str
    threshold: str
    passed: bool
    details: dict[str, Any] = Field(default_factory=dict)


class AblationRow(BaseModel):
    """One engine row of the System 1 (Jev) vs System 2 (DeepSeek) table."""

    model_config = FROZEN

    engine: str
    display_name: str
    requested_engine: str
    effective_engines: tuple[str, ...] = ()
    decisions: int = 0
    fallback_decisions: int = 0
    gate_latency_p50_ms: float = 0.0
    gate_latency_p95_ms: float = 0.0
    cost_eur_per_100_incidents: float = 0.0
    contradiction_f1: float = 0.0
    contradiction_precision: float = 0.0
    contradiction_recall: float = 0.0
    escalation_tier_accuracy: float = 0.0
    constraint_parser_accuracy: float = 0.0
    brier_score: float = 0.0
    ece: float = 0.0
    calibration_samples: int = 0
    parse_cases: int = 0
    guardrail_cases: int = 0


class CitationCheckResult(BaseModel):
    """Programmatic PyMuPDF result for one citation claim."""

    model_config = FROZEN

    pdf_id: str
    clause_id: str
    page_number: int
    faithful: bool
    bbox_valid: bool
    issues: tuple[str, ...] = ()


class CitationAudit(BaseModel):
    """Aggregate citation faithfulness and bbox validity counters."""

    model_config = FROZEN

    total: int = 0
    faithful: int = 0
    bbox_valid: int = 0
    failures: tuple[str, ...] = ()

    @property
    def faithfulness_rate(self) -> float:
        """Return percentage of citations whose fields exist in page text."""
        return 100.0 * self.faithful / self.total if self.total else 100.0

    @property
    def bbox_validity_rate(self) -> float:
        """Return percentage of citations whose bbox isolates the quote."""
        return 100.0 * self.bbox_valid / self.total if self.total else 100.0


def _resolve_pdf_path(pdf_id: str, pdf_dir: Path) -> Path:
    manifest_path = pdf_dir / "contracts_manifest.json"
    if manifest_path.is_file():
        try:
            raw: Any = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = None
        if isinstance(raw, dict):
            entries = raw.get("pdfs")
            if isinstance(entries, list):
                for entry in entries:
                    if not isinstance(entry, dict):
                        continue
                    entry_id = normalize_pdf_id(str(entry.get("pdf_id", "")))
                    if entry_id == normalize_pdf_id(pdf_id) and isinstance(
                        entry.get("filename"), str
                    ):
                        candidate = pdf_dir / str(entry["filename"])
                        if candidate.is_file():
                            return candidate
    candidates = (
        pdf_dir / f"{normalize_pdf_id(pdf_id)}.pdf",
        pdf_dir / f"{pdf_id}",
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(f"Cannot resolve PDF {pdf_id!r} in {pdf_dir}")


def _clip_rect(
    bbox: Sequence[float],
    page_width: float,
    page_height: float,
) -> pymupdf.Rect:
    x0, y0, x1, y1 = (float(value) for value in bbox)
    return pymupdf.Rect(  # type: ignore[no-untyped-call]
        max(0.0, x0 * page_width - _BBOX_PADDING_PT),
        max(0.0, y0 * page_height - _BBOX_PADDING_PT),
        min(page_width, x1 * page_width + _BBOX_PADDING_PT),
        min(page_height, y1 * page_height + _BBOX_PADDING_PT),
    )


def _bbox_structure_valid(
    bbox: object,
) -> tuple[tuple[float, float, float, float] | None, str | None]:
    if not isinstance(bbox, Sequence) or isinstance(bbox, str | bytes):
        return None, "bbox_missing_or_not_sequence"
    if len(bbox) != 4:
        return None, "bbox_wrong_length"
    try:
        values = tuple(float(value) for value in bbox)
    except (TypeError, ValueError):
        return None, "bbox_non_numeric"
    if not all(math.isfinite(value) for value in values):
        return None, "bbox_non_finite"
    if not all(0.0 <= value <= 1.0 for value in values):
        return None, "bbox_outside_unit_bounds"
    x0, y0, x1, y1 = values
    if x0 >= x1 or y0 >= y1:
        return None, "bbox_non_positive_area"
    return (x0, y0, x1, y1), None


def check_citation(
    citation: Mapping[str, Any],
    pdf_dir: Path,
    *,
    page_cache: dict[tuple[str, int], tuple[str, float, float]] | None = None,
) -> CitationCheckResult:
    """Programmatically verify one citation against its source PDF.

    ``faithful`` requires the verbatim quote, clause ID and every numeric value
    in the quote to appear on the cited page. ``bbox_valid`` requires the
    normalized PyMuPDF rectangle clip to isolate exactly that quote.
    """
    pdf_id = str(citation.get("pdf_id", ""))
    clause_id = str(citation.get("clause_id", ""))
    page_number = int(citation.get("page_number", 0) or 0)
    quote = citation.get("verbatim_quote", citation.get("citation_quote", ""))
    expected = normalize_whitespace(str(quote or ""))
    issues: list[str] = []
    faithful = False
    bbox_valid = False
    bbox, bbox_issue = _bbox_structure_valid(citation.get("bbox_json"))
    if bbox_issue is not None:
        issues.append(bbox_issue)
    if not quote or not expected:
        issues.append("verbatim_quote_empty")
    if not _CITATION_CLAUSE_RE.fullmatch(clause_id):
        issues.append("clause_id_invalid")
    if page_number < 1:
        issues.append("page_number_invalid")
    try:
        pdf_path = _resolve_pdf_path(pdf_id, pdf_dir)
    except FileNotFoundError:
        issues.append("pdf_missing")
        return CitationCheckResult(
            pdf_id=pdf_id,
            clause_id=clause_id,
            page_number=page_number,
            faithful=False,
            bbox_valid=False,
            issues=tuple(issues),
        )
    cache_key = (str(pdf_path), page_number)
    cached = page_cache.get(cache_key) if page_cache is not None else None
    try:
        with pymupdf.open(pdf_path) as doc:  # type: ignore[no-untyped-call]
            if page_number < 1 or page_number > doc.page_count:
                issues.append("page_out_of_range")
                return CitationCheckResult(
                    pdf_id=pdf_id,
                    clause_id=clause_id,
                    page_number=page_number,
                    faithful=False,
                    bbox_valid=False,
                    issues=tuple(issues),
                )
            page = doc[page_number - 1]
            if cached is None:
                page_text = normalize_whitespace(page.get_text("text"))
                page_width = float(page.rect.width)
                page_height = float(page.rect.height)
                if page_cache is not None:
                    page_cache[cache_key] = (page_text, page_width, page_height)
            else:
                page_text, page_width, page_height = cached
            if expected and expected in page_text:
                numeric_tokens = [
                    token.replace(",", "") for token in _NUMBER_RE.findall(expected)
                ]
                missing_numbers = [
                    token
                    for token in numeric_tokens
                    if token.rstrip("0").rstrip(".") not in page_text.replace(",", "")
                    and token not in page_text.replace(",", "")
                ]
                if missing_numbers:
                    issues.append(
                        "numeric_values_missing:"
                        + ",".join(sorted(set(missing_numbers)))
                    )
                elif clause_id in page_text:
                    faithful = True
                else:
                    issues.append("clause_id_missing_from_page")
            elif expected:
                issues.append("verbatim_quote_missing_from_page")
            if bbox is not None and expected:
                clip = _clip_rect(bbox, page_width, page_height)
                clipped = normalize_whitespace(
                    page.get_text("text", clip=clip, sort=True)
                )
                if clipped == expected:
                    bbox_valid = True
                else:
                    issues.append("bbox_clip_text_mismatch")
    except (OSError, RuntimeError, ValueError) as exc:
        issues.append(f"pdf_open_failed:{type(exc).__name__}")
    return CitationCheckResult(
        pdf_id=pdf_id,
        clause_id=clause_id,
        page_number=page_number,
        faithful=faithful and bbox is not None,
        bbox_valid=bbox_valid,
        issues=tuple(issues),
    )


class CitationAuditor:
    """Caches PyMuPDF citation checks across repeated warnings in eval runs."""

    def __init__(self, pdf_dir: Path) -> None:
        """Bind the auditor to a directory of contract PDFs/manifest."""
        self._pdf_dir = pdf_dir
        self._cache: dict[tuple[Any, ...], CitationCheckResult] = {}
        self._page_cache: dict[tuple[str, int], tuple[str, float, float]] = {}

    def audit(self, citations: Sequence[Mapping[str, Any]]) -> CitationAudit:
        """Audit all supplied citation mappings and return aggregate counters."""
        total = 0
        faithful = 0
        bbox_valid = 0
        failures: list[str] = []
        for citation in citations:
            key = (
                citation.get("pdf_id"),
                citation.get("clause_id"),
                citation.get("page_number"),
                tuple(citation.get("bbox_json", ()) or ()),
                citation.get("verbatim_quote", citation.get("citation_quote")),
            )
            result = self._cache.get(key)
            if result is None:
                result = check_citation(
                    citation, self._pdf_dir, page_cache=self._page_cache
                )
                self._cache[key] = result
            total += 1
            if result.faithful:
                faithful += 1
            if result.bbox_valid:
                bbox_valid += 1
            if not result.faithful or not result.bbox_valid:
                failures.append(
                    f"{result.pdf_id}:{result.clause_id}:p{result.page_number}:"
                    + ",".join(result.issues)
                )
        return CitationAudit(
            total=total,
            faithful=faithful,
            bbox_valid=bbox_valid,
            failures=tuple(failures[:50]),
        )


class IncidentOutcome(BaseModel):
    """Per-incident scored facts consumed by :func:`compute_metrics`."""

    model_config = FROZEN

    incident_id: str
    family: str
    sql_exact_match: bool
    sql_retry_recovered: bool
    citation_total: int = Field(default=0, ge=0)
    citation_faithful: int = Field(default=0, ge=0)
    bbox_valid: int = Field(default=0, ge=0)
    citation_failure_count: int = Field(default=0, ge=0)
    predicted_contradiction_classes: tuple[str, ...] = ()
    expected_contradiction_classes: tuple[str, ...] = ()
    predicted_contradiction_keys: tuple[str, ...] = ()
    expected_contradiction_keys: tuple[str, ...] = ()
    critical_gt_count: int = Field(default=0, ge=0)
    critical_fn_count: int = Field(default=0, ge=0)
    plan_valid: bool = False
    optimality_gaps_pct: tuple[float, ...] = ()
    waiver_total: int = Field(default=0, ge=0)
    waiver_valid: int = Field(default=0, ge=0)
    waiver_roi_verified: int = Field(default=0, ge=0)
    waiver_invalid_reasons: tuple[str, ...] = ()
    fork_zero_recompute: bool = False
    fork_spy_zero: bool = False
    fork_trace_asserted: bool = False
    e2e_latency_ms: float = Field(default=0.0, ge=0.0)
    cost_eur: float = Field(default=0.0, ge=0.0)
    fork_latencies_ms: tuple[float, ...] = ()
    replay_fork_latencies_ms: tuple[float, ...] = ()
    sql_attempts: int = Field(default=1, ge=1)
    plan_status: str = ""


class EvalReport(BaseModel):
    """Complete JSON-serializable evaluation report."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    split: str
    seed: int
    incidents_total: int
    incidents_evaluated: int
    elapsed_seconds: float
    metrics: tuple[MetricResult, ...]
    ablation: tuple[AblationRow, ...] = ()
    incident_outcomes: tuple[IncidentOutcome, ...] = ()
    all_passed: bool = False
    mlflow_run_id: str | None = None
    mlflow_experiment: str | None = None
    mlflow_tracking_uri: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    def metric(self, name: str) -> MetricResult:
        """Return one metric by name or raise ``KeyError``."""
        for item in self.metrics:
            if item.name == name:
                return item
        raise KeyError(name)


THRESHOLDS: dict[str, str] = {
    "sql_impact_exact_match": ">= 95%",
    "sql_recovery_rate": ">= 90%",
    "citation_faithfulness": ">= 98%",
    "bbox_citation_validity": "== 100%",
    "contradiction_detection_f1": "F1 >= 0.92 & 0 FN on CRITICAL",
    "plan_mathematical_validity": "== 100%",
    "optimality_gap_pct": "<= 2.0%",
    "waiver_arbitrage_precision_and_roi": "precision >= 95% & 100% solver-verified ROI",
    "time_travel_zero_recompute": "== 100%",
    "cost_and_latency": "< 0.03 EUR/incident & E2E p95 < 12 s & fork < 300 ms",
}


def compute_metrics(outcomes: Sequence[IncidentOutcome]) -> tuple[MetricResult, ...]:
    """Compute all ten docs/08 metrics from per-incident outcomes."""
    count = len(outcomes)
    if count == 0:
        raise ValueError("Cannot compute eval metrics with zero incident outcomes")

    sql_exact_pct = 100.0 * sum(o.sql_exact_match for o in outcomes) / count
    sql_recovery_pct = 100.0 * sum(o.sql_retry_recovered for o in outcomes) / count

    citation_total = sum(o.citation_total for o in outcomes)
    citation_faithful = sum(o.citation_faithful for o in outcomes)
    citation_faithfulness_pct = (
        100.0 * citation_faithful / citation_total if citation_total else 100.0
    )
    bbox_valid = sum(o.bbox_valid for o in outcomes)
    bbox_validity_pct = 100.0 * bbox_valid / citation_total if citation_total else 100.0

    tp = fp = fn = 0
    for outcome in outcomes:
        if outcome.predicted_contradiction_keys or outcome.expected_contradiction_keys:
            expected = set(outcome.expected_contradiction_keys)
            predicted = set(outcome.predicted_contradiction_keys)
        else:
            expected = set(outcome.expected_contradiction_classes)
            predicted = set(outcome.predicted_contradiction_classes)
        tp += len(expected & predicted)
        fp += len(predicted - expected)
        fn += len(expected - predicted)
    precision, recall, f1 = precision_recall_f1(tp, fp, fn)
    critical_fn = sum(o.critical_fn_count for o in outcomes)
    critical_gt = sum(o.critical_gt_count for o in outcomes)

    plan_valid_pct = 100.0 * sum(o.plan_valid for o in outcomes) / count

    gaps = [gap for o in outcomes for gap in o.optimality_gaps_pct]
    mean_gap = sum(gaps) / len(gaps) if gaps else 0.0

    waiver_total = sum(o.waiver_total for o in outcomes)
    waiver_valid = sum(o.waiver_valid for o in outcomes)
    waiver_roi = sum(o.waiver_roi_verified for o in outcomes)
    waiver_precision_pct = (
        100.0 * waiver_valid / waiver_total if waiver_total else 100.0
    )
    waiver_roi_pct = 100.0 * waiver_roi / waiver_total if waiver_total else 100.0

    fork_zero_pct = 100.0 * sum(o.fork_zero_recompute for o in outcomes) / count
    fork_spy_pct = 100.0 * sum(o.fork_spy_zero for o in outcomes) / count
    fork_trace_count = sum(o.fork_trace_asserted for o in outcomes)

    mean_cost = sum(o.cost_eur for o in outcomes) / count
    e2e_p95_ms = percentile([o.e2e_latency_ms for o in outcomes], 95.0)
    fork_latencies = [lat for o in outcomes for lat in o.fork_latencies_ms]
    replay_fork_latencies = [
        lat
        for o in outcomes
        for lat in (o.replay_fork_latencies_ms or o.fork_latencies_ms)
    ]
    fork_mean_ms = (
        sum(replay_fork_latencies) / len(replay_fork_latencies)
        if replay_fork_latencies
        else 0.0
    )
    fork_p50_ms = percentile(replay_fork_latencies, 50.0)
    fork_p95_ms = percentile(replay_fork_latencies, 95.0)
    fork_wall_p95_ms = percentile(fork_latencies, 95.0)
    fork_max_ms = max(fork_latencies, default=0.0)

    return (
        MetricResult(
            name="sql_impact_exact_match",
            value=round(sql_exact_pct, 4),
            unit="%",
            threshold=THRESHOLDS["sql_impact_exact_match"],
            passed=sql_exact_pct >= 95.0,
            details={
                "matched": sum(o.sql_exact_match for o in outcomes),
                "total": count,
            },
        ),
        MetricResult(
            name="sql_recovery_rate",
            value=round(sql_recovery_pct, 4),
            unit="%",
            threshold=THRESHOLDS["sql_recovery_rate"],
            passed=sql_recovery_pct >= 90.0,
            details={
                "recovered": sum(o.sql_retry_recovered for o in outcomes),
                "total": count,
            },
        ),
        MetricResult(
            name="citation_faithfulness",
            value=round(citation_faithfulness_pct, 4),
            unit="%",
            threshold=THRESHOLDS["citation_faithfulness"],
            passed=citation_faithfulness_pct >= 98.0,
            details={"valid": citation_faithful, "total": citation_total},
        ),
        MetricResult(
            name="bbox_citation_validity",
            value=round(bbox_validity_pct, 4),
            unit="%",
            threshold=THRESHOLDS["bbox_citation_validity"],
            passed=math.isclose(bbox_validity_pct, 100.0, abs_tol=1e-9),
            details={"valid": bbox_valid, "total": citation_total},
        ),
        MetricResult(
            name="contradiction_detection_f1",
            value=round(f1, 6),
            unit="f1",
            threshold=THRESHOLDS["contradiction_detection_f1"],
            passed=f1 >= 0.92 and critical_fn == 0,
            details={
                "precision": round(precision, 6),
                "recall": round(recall, 6),
                "tp": tp,
                "fp": fp,
                "fn": fn,
                "critical_gt": critical_gt,
                "critical_fn": critical_fn,
            },
        ),
        MetricResult(
            name="plan_mathematical_validity",
            value=round(plan_valid_pct, 4),
            unit="%",
            threshold=THRESHOLDS["plan_mathematical_validity"],
            passed=math.isclose(plan_valid_pct, 100.0, abs_tol=1e-9),
            details={
                "valid": sum(o.plan_valid for o in outcomes),
                "total": count,
            },
        ),
        MetricResult(
            name="optimality_gap_pct",
            value=round(mean_gap, 4),
            unit="%",
            threshold=THRESHOLDS["optimality_gap_pct"],
            passed=mean_gap <= 2.0,
            details={
                "anchors_evaluated": len(gaps),
                "max_gap_pct": round(max(gaps), 4) if gaps else 0.0,
            },
        ),
        MetricResult(
            name="waiver_arbitrage_precision_and_roi",
            value=round(waiver_precision_pct, 4),
            unit="%",
            threshold=THRESHOLDS["waiver_arbitrage_precision_and_roi"],
            passed=(
                waiver_precision_pct >= 95.0
                and math.isclose(waiver_roi_pct, 100.0, abs_tol=1e-9)
            ),
            details={
                "precision_pct": round(waiver_precision_pct, 4),
                "solver_verified_roi_pct": round(waiver_roi_pct, 4),
                "proposals": waiver_total,
                "valid": waiver_valid,
                "hallucinated": waiver_total - waiver_valid,
                "invalid_reasons": [
                    reason
                    for outcome in outcomes
                    for reason in outcome.waiver_invalid_reasons
                ][:50],
            },
        ),
        MetricResult(
            name="time_travel_zero_recompute",
            value=round(fork_zero_pct, 4),
            unit="%",
            threshold=THRESHOLDS["time_travel_zero_recompute"],
            passed=math.isclose(fork_zero_pct, 100.0, abs_tol=1e-9),
            details={
                "zero_recompute_incidents": sum(
                    o.fork_zero_recompute for o in outcomes
                ),
                "spy_zero_pct": round(fork_spy_pct, 4),
                "trace_asserted_incidents": fork_trace_count,
                "total": count,
            },
        ),
        MetricResult(
            name="cost_and_latency",
            value=round(mean_cost, 8),
            unit="EUR/incident",
            threshold=THRESHOLDS["cost_and_latency"],
            passed=(
                mean_cost < 0.03 and e2e_p95_ms < 12_000.0 and fork_mean_ms < 300.0
            ),
            details={
                "mean_cost_eur_per_incident": round(mean_cost, 8),
                "e2e_p95_latency_ms": e2e_p95_ms,
                "fork_mean_latency_ms": round(fork_mean_ms, 4),
                "fork_p50_latency_ms": fork_p50_ms,
                "fork_p95_latency_ms": fork_p95_ms,
                "fork_wall_p95_latency_ms": fork_wall_p95_ms,
                "fork_wall_max_latency_ms": round(fork_max_ms, 4),
            },
        ),
    )


def render_markdown(report: EvalReport) -> str:
    """Render a compact Markdown report with metrics and ablation tables."""
    lines: list[str] = [
        f"# Control Tower Eval — `{report.split}` split",
        "",
        f"- Seed: `{report.seed}`",
        f"- Incidents evaluated: `{report.incidents_evaluated}` / "
        f"`{report.incidents_total}`",
        f"- Elapsed: `{report.elapsed_seconds:.2f} s`",
        f"- All thresholds passed: `{report.all_passed}`",
        f"- MLflow run: `{report.mlflow_run_id or 'n/a'}`",
        "",
        "## Metrics (10)",
        "",
        "| Metric | Value | Threshold | Status | Details |",
        "|---|---:|---|---|---|",
    ]
    for metric in report.metrics:
        status = "PASS" if metric.passed else "FAIL"
        details = json.dumps(metric.details, sort_keys=True, default=str)
        if len(details) > 180:
            details = details[:177] + "..."
        lines.append(
            f"| `{metric.name}` | {metric.value:g} {metric.unit} | "
            f"{metric.threshold} | **{status}** | `{details}` |"
        )
    if report.ablation:
        lines.extend(
            [
                "",
                "## System 1 (Jev) vs System 2 (DeepSeek) ablation",
                "",
                "| Engine | p50 ms | p95 ms | EUR/100 | Contrad. F1 | "
                "Brier | ECE | Parser acc | Tier acc | Fallbacks |",
                "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
            ]
        )
        for row in report.ablation:
            lines.append(
                f"| {row.display_name} | {row.gate_latency_p50_ms:.3f} | "
                f"{row.gate_latency_p95_ms:.3f} | "
                f"{row.cost_eur_per_100_incidents:.4f} | "
                f"{row.contradiction_f1:.4f} | {row.brier_score:.4f} | "
                f"{row.ece:.4f} | {row.constraint_parser_accuracy:.4f} | "
                f"{row.escalation_tier_accuracy:.4f} | "
                f"{row.fallback_decisions}/{row.decisions} |"
            )
    lines.append("")
    return "\n".join(lines)
