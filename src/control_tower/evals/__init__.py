"""Evaluation, gate and chaos-engineering entry points for the Control Tower.

Public entry points live in :mod:`control_tower.evals.metrics` (pure scoring
helpers and report models), :mod:`control_tower.evals.runner` (the
``uv run eval`` CLI/orchestrator), :mod:`control_tower.evals.gate` (CI eval
threshold gate) and :mod:`control_tower.evals.chaos` (``uv run chaos``).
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
