"""Unit checks for pure eval metric math and PyMuPDF citation auditing."""

from __future__ import annotations

from pathlib import Path

from control_tower.evals.metrics import (
    CitationAuditor,
    IncidentOutcome,
    brier_score,
    check_citation,
    compute_metrics,
    expected_calibration_error,
    percentile,
    precision_recall_f1,
)
from control_tower.synthetic.pdf_factory import (
    build_contract_corpus,
    default_contract_specs,
)


def test_calibration_f1_and_percentile_math() -> None:
    precision, recall, f1 = precision_recall_f1(8, 2, 2)
    assert precision == 0.8
    assert recall == 0.8
    assert abs(f1 - 0.8) < 1e-9
    assert precision_recall_f1(0, 0, 0) == (1.0, 1.0, 1.0)

    samples = [(1.0, True), (1.0, True), (0.0, False), (0.0, False)]
    assert brier_score(samples) == 0.0
    assert expected_calibration_error(samples) == 0.0
    imperfect = [(0.9, True), (0.9, True), (0.1, False), (0.1, False)]
    assert brier_score(imperfect) == 0.01
    assert abs(expected_calibration_error(imperfect) - 0.1) < 1e-9
    assert percentile([10.0, 20.0, 30.0, 40.0], 50.0) == 25.0
    assert percentile([], 95.0) == 0.0


def test_pymupdf_citation_audit_accepts_exact_bbox_and_rejects_tamper(
    tmp_path: Path,
) -> None:
    manifest = build_contract_corpus(tmp_path, default_contract_specs())
    entry = manifest.pdfs[1]
    clause = entry.clauses[1]
    citation = {
        "pdf_id": entry.pdf_id,
        "clause_id": clause.clause_id,
        "page_number": clause.page_number,
        "bbox_json": list(clause.bbox_json),
        "verbatim_quote": clause.verbatim_quote,
    }
    result = check_citation(citation, tmp_path)
    assert result.faithful
    assert result.bbox_valid
    tampered = dict(citation, bbox_json=[0.0, 0.0, 0.01, 0.01])
    bad = check_citation(tampered, tmp_path)
    assert not bad.bbox_valid
    audit = CitationAuditor(tmp_path).audit([citation, tampered])
    assert audit.total == 2
    assert audit.faithful == 2
    assert audit.bbox_valid == 1


def test_compute_metrics_emits_ten_thresholded_metrics() -> None:
    outcome = IncidentOutcome(
        incident_id="INC-TEST",
        family="terminal_cascade",
        sql_exact_match=True,
        sql_retry_recovered=True,
        citation_total=2,
        citation_faithful=2,
        bbox_valid=2,
        predicted_contradiction_classes=("stale_erp_vs_addendum_cliff",),
        expected_contradiction_classes=("stale_erp_vs_addendum_cliff",),
        predicted_contradiction_keys=("CTR-TEST-ADD:7.2:stale_erp_vs_addendum_cliff",),
        expected_contradiction_keys=("CTR-TEST-ADD:7.2:stale_erp_vs_addendum_cliff",),
        critical_gt_count=1,
        critical_fn_count=0,
        plan_valid=True,
        optimality_gaps_pct=(0.0,),
        waiver_total=1,
        waiver_valid=1,
        waiver_roi_verified=1,
        fork_zero_recompute=True,
        fork_spy_zero=True,
        fork_trace_asserted=True,
        e2e_latency_ms=1000.0,
        cost_eur=0.0,
        fork_latencies_ms=(100.0, 800.0),
        replay_fork_latencies_ms=(100.0,),
    )
    metrics = compute_metrics([outcome])
    assert len(metrics) == 10
    assert all(metric.passed for metric in metrics)
    assert metrics[4].name == "contradiction_detection_f1"
    assert metrics[-1].name == "cost_and_latency"
