"""Evaluation harness and metric implementations for the Control Tower (F3-02).

Public entry points live in :mod:`control_tower.evals.metrics` (pure scoring
helpers and report models) and :mod:`control_tower.evals.runner` (the
``uv run eval`` CLI/orchestrator).
"""

from __future__ import annotations

from control_tower.evals.metrics import (
    AblationRow,
    CitationAudit,
    CitationAuditor,
    EvalReport,
    IncidentOutcome,
    MetricResult,
    brier_score,
    compute_metrics,
    expected_calibration_error,
    precision_recall_f1,
    render_markdown,
)

__all__ = [
    "AblationRow",
    "CitationAudit",
    "CitationAuditor",
    "EvalReport",
    "IncidentOutcome",
    "MetricResult",
    "brier_score",
    "compute_metrics",
    "expected_calibration_error",
    "precision_recall_f1",
    "render_markdown",
]
