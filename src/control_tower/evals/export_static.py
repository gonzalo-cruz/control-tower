"""Export a static, MLflow-free JSON bundle for the public ``/evals`` page.

Combines local evaluation artifacts (``eval_events_dev.json``,
``ablation_dev.json``, ``chaos_report.json``) with the frozen v1 ``dev`` and
``golden`` scorecards documented in ``docs/08-evaluation-design.md``. Internal
MLflow tracking URIs and machine-local paths are intentionally excluded so the
static bundle can be committed under ``web/public/evals.json`` and served with
zero public MLflow exposure (D26).
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

SCHEMA_VERSION = "1.0"
SYNTHETIC_DISCLAIMER = "0% proprietary data — 100% synthetic entities + public APIs"
DEFAULT_EVALS_DIR = Path("data/evals")
DEFAULT_CHAOS_REPORT = Path("data/outputs/chaos_report.json")
DEFAULT_OUTPUT_PATH = Path("web/public/evals.json")

_FROZEN = ConfigDict(frozen=True, extra="forbid")


class StaticMetric(BaseModel):
    """One scored evaluation metric row suitable for static UI rendering."""

    model_config = _FROZEN

    name: str
    value: float
    unit: str
    threshold: str
    passed: bool
    note: str | None = None


class StaticSplitSummary(BaseModel):
    """Aggregate scorecard for a single evaluation split."""

    model_config = _FROZEN

    split: str
    label: str
    incidents_total: int = Field(ge=0)
    incidents_evaluated: int = Field(ge=0)
    elapsed_seconds: float | None = Field(default=None, ge=0.0)
    all_passed: bool
    mlflow_run_id: str | None = None
    source: str
    golden_incidents_used: int = Field(default=0, ge=0)
    metrics: tuple[StaticMetric, ...]
    caveats: tuple[str, ...] = ()


class StaticGoldenIncidentRow(BaseModel):
    """Per-incident outcome row from the frozen 15-incident ``golden`` run."""

    model_config = _FROZEN

    incident_id: str
    family: str
    plan_status: Literal["OPTIMAL", "INFEASIBLE"]
    citations_valid: int = Field(ge=0)
    citations_total: int = Field(ge=0)
    contradictions_predicted: int = Field(ge=0)
    contradictions_expected: int = Field(ge=0)
    critical_fn: int = Field(ge=0)
    critical_gt: int = Field(ge=0)
    plan_valid: bool
    zero_recompute: bool
    e2e_ms: float = Field(ge=0.0)


class StaticAblationEngineRow(BaseModel):
    """One engine row inside a System 1 (Jev) vs System 2 (DeepSeek) ablation."""

    model_config = _FROZEN

    engine: str
    display_name: str
    decisions: int = Field(ge=0)
    fallback_decisions: int = Field(ge=0)
    fallback_rate_pct: float = Field(ge=0.0, le=100.0)
    gate_latency_p50_ms: float = Field(ge=0.0)
    gate_latency_p95_ms: float = Field(ge=0.0)
    cost_eur_per_100_incidents: float = Field(ge=0.0)
    contradiction_f1: float = Field(ge=0.0, le=1.0)
    brier_score: float = Field(ge=0.0)
    ece: float = Field(ge=0.0)
    constraint_parser_accuracy: float = Field(ge=0.0, le=1.0)
    escalation_tier_accuracy: float = Field(ge=0.0, le=1.0)
    effective_engines: tuple[str, ...]


class StaticAblationRun(BaseModel):
    """A single recorded System 1 vs System 2 gate ablation run."""

    model_config = _FROZEN

    id: str
    label: str
    split: str
    mlflow_run_id: str
    source: str
    summary: str
    engines: tuple[StaticAblationEngineRow, ...]


class StaticChaosScenario(BaseModel):
    """Sanitized Chaos Harness scenario summary for public rendering."""

    model_config = _FROZEN

    scenario_id: str = Field(pattern=r"^CH-0[1-6]$")
    title: str
    fault_injected: str
    acceptance: str
    status: Literal["PASS", "FAIL"]
    passed: bool
    duration_ms: float = Field(ge=0.0)
    summary: str


class StaticChaosSummary(BaseModel):
    """Aggregate 6-scenario Chaos Harness summary."""

    model_config = _FROZEN

    schema_version: str
    seed: int
    total: int = Field(ge=0)
    passed: int = Field(ge=0)
    failed: int = Field(ge=0)
    all_passed: bool
    duration_ms: float = Field(ge=0.0)
    scenarios: tuple[StaticChaosScenario, ...]


class StaticProvenance(BaseModel):
    """Provenance and NDA-safe disclosure metadata for the public export."""

    model_config = _FROZEN

    reference_customer: str = "Iberia Polymers"
    disclaimer: str = SYNTHETIC_DISCLAIMER
    seed: int = 202701
    external_feeds_mode: Literal["snapshot"] = "snapshot"
    mlflow_experiment: str = "control-tower"
    mlflow_publicly_exposed: Literal[False] = False
    golden_split_isolated: Literal[True] = True
    generated_from: tuple[str, ...]


class StaticEvalsBundle(BaseModel):
    """Complete MLflow-free static payload served at ``/evals.json``."""

    model_config = _FROZEN

    schema_version: str = SCHEMA_VERSION
    provenance: StaticProvenance
    v1_dev: StaticSplitSummary
    v1_golden: StaticSplitSummary
    v1_golden_incidents: tuple[StaticGoldenIncidentRow, ...]
    v2_events_dev: StaticSplitSummary
    ablation_runs: tuple[StaticAblationRun, ...]
    chaos: StaticChaosSummary


# Frozen post-fix v1 dev/golden tables from docs/08-evaluation-design.md §7.1-§7.3.
_FROZEN_V1_DEV = StaticSplitSummary(
    split="dev",
    label="v1 Frozen Dev (30 incidents)",
    incidents_total=30,
    incidents_evaluated=30,
    elapsed_seconds=483.81,
    all_passed=True,
    mlflow_run_id="a55855eac56449749d652bcbbb9f4084",
    source="docs/08-evaluation-design.md §7.1",
    golden_incidents_used=0,
    metrics=(
        StaticMetric(
            name="sql_impact_exact_match",
            value=100.0,
            unit="%",
            threshold=">= 95%",
            passed=True,
            note="30/30 matched",
        ),
        StaticMetric(
            name="sql_recovery_rate",
            value=100.0,
            unit="%",
            threshold=">= 90%",
            passed=True,
            note="30/30 recovered",
        ),
        StaticMetric(
            name="citation_faithfulness",
            value=100.0,
            unit="%",
            threshold=">= 98%",
            passed=True,
            note="784/784 verbatim",
        ),
        StaticMetric(
            name="bbox_citation_validity",
            value=100.0,
            unit="%",
            threshold="== 100%",
            passed=True,
            note="784/784 PyMuPDF bbox verified",
        ),
        StaticMetric(
            name="contradiction_detection_f1",
            value=1.0,
            unit="f1",
            threshold="F1 >= 0.92 & 0 FN on CRITICAL",
            passed=True,
            note="TP 249 / FP 0 / FN 0; critical FN 0/112",
        ),
        StaticMetric(
            name="plan_mathematical_validity",
            value=100.0,
            unit="%",
            threshold="== 100%",
            passed=True,
            note="30/30 valid (23 OPTIMAL, 7 honest INFEASIBLE)",
        ),
        StaticMetric(
            name="optimality_gap_pct",
            value=0.0,
            unit="%",
            threshold="<= 2.0%",
            passed=True,
            note="92 anchors; max gap 0.0%",
        ),
        StaticMetric(
            name="waiver_arbitrage_precision_and_roi",
            value=100.0,
            unit="%",
            threshold="precision >= 95% & 100% solver-verified ROI",
            passed=True,
            note="4/4 solver-verified proposals; 0 hallucinated",
        ),
        StaticMetric(
            name="time_travel_zero_recompute",
            value=100.0,
            unit="%",
            threshold="== 100%",
            passed=True,
            note="30/30 spy + trace verified",
        ),
        StaticMetric(
            name="cost_and_latency",
            value=0.0,
            unit="EUR/incident",
            threshold="< 0.03 EUR/inc & E2E p95 < 12 s & fork < 300 ms",
            passed=True,
            note="E2E p95 1600.4 ms; fork mean 216.4 ms / p95 297.0 ms",
        ),
    ),
    caveats=(
        "Timing thresholds require an isolated host without competing CPU-heavy builds or browsers.",
    ),
)

_FROZEN_V1_GOLDEN = StaticSplitSummary(
    split="golden",
    label="v1 Frozen Golden (15 held-out incidents)",
    incidents_total=15,
    incidents_evaluated=15,
    elapsed_seconds=232.26,
    all_passed=True,
    mlflow_run_id="c96a0142403143e4bb606c3f3af3bebf",
    source="docs/08-evaluation-design.md §7.1",
    golden_incidents_used=15,
    metrics=(
        StaticMetric(
            name="sql_impact_exact_match",
            value=100.0,
            unit="%",
            threshold=">= 95%",
            passed=True,
            note="15/15 matched",
        ),
        StaticMetric(
            name="sql_recovery_rate",
            value=100.0,
            unit="%",
            threshold=">= 90%",
            passed=True,
            note="15/15 recovered",
        ),
        StaticMetric(
            name="citation_faithfulness",
            value=100.0,
            unit="%",
            threshold=">= 98%",
            passed=True,
            note="390/390 verbatim",
        ),
        StaticMetric(
            name="bbox_citation_validity",
            value=100.0,
            unit="%",
            threshold="== 100%",
            passed=True,
            note="390/390 PyMuPDF bbox verified",
        ),
        StaticMetric(
            name="contradiction_detection_f1",
            value=1.0,
            unit="f1",
            threshold="F1 >= 0.92 & 0 FN on CRITICAL",
            passed=True,
            note="TP 116 / FP 0 / FN 0; critical FN 0/50",
        ),
        StaticMetric(
            name="plan_mathematical_validity",
            value=100.0,
            unit="%",
            threshold="== 100%",
            passed=True,
            note="15/15 valid (13 OPTIMAL, 2 honest INFEASIBLE)",
        ),
        StaticMetric(
            name="optimality_gap_pct",
            value=0.0,
            unit="%",
            threshold="<= 2.0%",
            passed=True,
            note="52 anchors; max gap 0.0%",
        ),
        StaticMetric(
            name="waiver_arbitrage_precision_and_roi",
            value=100.0,
            unit="%",
            threshold="precision >= 95% & 100% solver-verified ROI",
            passed=True,
            note="0 proposals (vacuous denominator — see caveat)",
        ),
        StaticMetric(
            name="time_travel_zero_recompute",
            value=100.0,
            unit="%",
            threshold="== 100%",
            passed=True,
            note="15/15 spy + trace verified",
        ),
        StaticMetric(
            name="cost_and_latency",
            value=0.0,
            unit="EUR/incident",
            threshold="< 0.03 EUR/inc & E2E p95 < 12 s & fork < 300 ms",
            passed=True,
            note="E2E p95 1468.7 ms; fork mean 210.1 ms / p95 287.5 ms",
        ),
    ),
    caveats=(
        "Golden waiver_arbitrage_precision_and_roi is vacuous (0 UnlockMove proposals); waiver ROI evidence comes from dev (4/4) and Chaos CH-06.",
        "Run was re-executed once after fixing LLMDecisionEngine response-shape parsing and isolating host CPU load (see docs/08-evaluation-design.md §7).",
    ),
)

_FROZEN_GOLDEN_INCIDENTS: tuple[StaticGoldenIncidentRow, ...] = (
    StaticGoldenIncidentRow(
        incident_id="INC-F1-07",
        family="terminal_cascade",
        plan_status="OPTIMAL",
        citations_valid=26,
        citations_total=26,
        contradictions_predicted=8,
        contradictions_expected=8,
        critical_fn=0,
        critical_gt=4,
        plan_valid=True,
        zero_recompute=True,
        e2e_ms=1411.0,
    ),
    StaticGoldenIncidentRow(
        incident_id="INC-F1-08",
        family="terminal_cascade",
        plan_status="OPTIMAL",
        citations_valid=26,
        citations_total=26,
        contradictions_predicted=6,
        contradictions_expected=6,
        critical_fn=0,
        critical_gt=2,
        plan_valid=True,
        zero_recompute=True,
        e2e_ms=876.0,
    ),
    StaticGoldenIncidentRow(
        incident_id="INC-F1-09",
        family="terminal_cascade",
        plan_status="OPTIMAL",
        citations_valid=26,
        citations_total=26,
        contradictions_predicted=6,
        contradictions_expected=6,
        critical_fn=0,
        critical_gt=2,
        plan_valid=True,
        zero_recompute=True,
        e2e_ms=1034.0,
    ),
    StaticGoldenIncidentRow(
        incident_id="INC-F2-07",
        family="storm_adr_scope3",
        plan_status="OPTIMAL",
        citations_valid=26,
        citations_total=26,
        contradictions_predicted=7,
        contradictions_expected=7,
        critical_fn=0,
        critical_gt=3,
        plan_valid=True,
        zero_recompute=True,
        e2e_ms=737.0,
    ),
    StaticGoldenIncidentRow(
        incident_id="INC-F2-08",
        family="storm_adr_scope3",
        plan_status="OPTIMAL",
        citations_valid=26,
        citations_total=26,
        contradictions_predicted=8,
        contradictions_expected=8,
        critical_fn=0,
        critical_gt=4,
        plan_valid=True,
        zero_recompute=True,
        e2e_ms=1143.0,
    ),
    StaticGoldenIncidentRow(
        incident_id="INC-F2-09",
        family="storm_adr_scope3",
        plan_status="OPTIMAL",
        citations_valid=26,
        citations_total=26,
        contradictions_predicted=8,
        contradictions_expected=8,
        critical_fn=0,
        critical_gt=4,
        plan_valid=True,
        zero_recompute=True,
        e2e_ms=1603.0,
    ),
    StaticGoldenIncidentRow(
        incident_id="INC-F3-07",
        family="multidoc_force_majeure",
        plan_status="OPTIMAL",
        citations_valid=26,
        citations_total=26,
        contradictions_predicted=6,
        contradictions_expected=6,
        critical_fn=0,
        critical_gt=2,
        plan_valid=True,
        zero_recompute=True,
        e2e_ms=1108.0,
    ),
    StaticGoldenIncidentRow(
        incident_id="INC-F3-08",
        family="multidoc_force_majeure",
        plan_status="OPTIMAL",
        citations_valid=26,
        citations_total=26,
        contradictions_predicted=12,
        contradictions_expected=12,
        critical_fn=0,
        critical_gt=4,
        plan_valid=True,
        zero_recompute=True,
        e2e_ms=1056.0,
    ),
    StaticGoldenIncidentRow(
        incident_id="INC-F3-09",
        family="multidoc_force_majeure",
        plan_status="INFEASIBLE",
        citations_valid=26,
        citations_total=26,
        contradictions_predicted=7,
        contradictions_expected=7,
        critical_fn=0,
        critical_gt=3,
        plan_valid=True,
        zero_recompute=True,
        e2e_ms=492.0,
    ),
    StaticGoldenIncidentRow(
        incident_id="INC-F4-07",
        family="schema_drift_quarantine",
        plan_status="OPTIMAL",
        citations_valid=26,
        citations_total=26,
        contradictions_predicted=7,
        contradictions_expected=7,
        critical_fn=0,
        critical_gt=3,
        plan_valid=True,
        zero_recompute=True,
        e2e_ms=1020.0,
    ),
    StaticGoldenIncidentRow(
        incident_id="INC-F4-08",
        family="schema_drift_quarantine",
        plan_status="OPTIMAL",
        citations_valid=26,
        citations_total=26,
        contradictions_predicted=9,
        contradictions_expected=9,
        critical_fn=0,
        critical_gt=5,
        plan_valid=True,
        zero_recompute=True,
        e2e_ms=907.0,
    ),
    StaticGoldenIncidentRow(
        incident_id="INC-F4-09",
        family="schema_drift_quarantine",
        plan_status="OPTIMAL",
        citations_valid=26,
        citations_total=26,
        contradictions_predicted=6,
        contradictions_expected=6,
        critical_fn=0,
        critical_gt=3,
        plan_valid=True,
        zero_recompute=True,
        e2e_ms=953.0,
    ),
    StaticGoldenIncidentRow(
        incident_id="INC-F5-07",
        family="iis_waiver_arbitrage",
        plan_status="OPTIMAL",
        citations_valid=26,
        citations_total=26,
        contradictions_predicted=10,
        contradictions_expected=10,
        critical_fn=0,
        critical_gt=3,
        plan_valid=True,
        zero_recompute=True,
        e2e_ms=738.0,
    ),
    StaticGoldenIncidentRow(
        incident_id="INC-F5-08",
        family="iis_waiver_arbitrage",
        plan_status="OPTIMAL",
        citations_valid=26,
        citations_total=26,
        contradictions_predicted=8,
        contradictions_expected=8,
        critical_fn=0,
        critical_gt=4,
        plan_valid=True,
        zero_recompute=True,
        e2e_ms=557.0,
    ),
    StaticGoldenIncidentRow(
        incident_id="INC-F5-09",
        family="iis_waiver_arbitrage",
        plan_status="INFEASIBLE",
        citations_valid=26,
        citations_total=26,
        contradictions_predicted=8,
        contradictions_expected=8,
        critical_fn=0,
        critical_gt=4,
        plan_valid=True,
        zero_recompute=True,
        e2e_ms=422.0,
    ),
)


def _engine_row_from_raw(raw: dict[str, Any]) -> StaticAblationEngineRow:
    """Convert one raw ``ablation_*.json`` entry into the public schema."""
    decisions = int(raw["decisions"])
    fallbacks = int(raw["fallback_decisions"])
    fallback_rate_pct = (
        round((fallbacks / decisions) * 100.0, 2) if decisions > 0 else 0.0
    )
    return StaticAblationEngineRow(
        engine=str(raw["engine"]),
        display_name=str(raw["display_name"]),
        decisions=decisions,
        fallback_decisions=fallbacks,
        fallback_rate_pct=fallback_rate_pct,
        gate_latency_p50_ms=float(raw["gate_latency_p50_ms"]),
        gate_latency_p95_ms=float(raw["gate_latency_p95_ms"]),
        cost_eur_per_100_incidents=float(raw["cost_eur_per_100_incidents"]),
        contradiction_f1=float(raw["contradiction_f1"]),
        brier_score=float(raw["brier_score"]),
        ece=float(raw["ece"]),
        constraint_parser_accuracy=float(raw["constraint_parser_accuracy"]),
        escalation_tier_accuracy=float(raw["escalation_tier_accuracy"]),
        effective_engines=tuple(str(item) for item in raw["effective_engines"]),
    )


_FROZEN_POST_FIX_ABLATIONS: tuple[StaticAblationRun, ...] = (
    StaticAblationRun(
        id="dev_post_fix_frozen",
        label="dev — post-fix hardened parser",
        split="dev",
        mlflow_run_id="a55855eac56449749d652bcbbb9f4084",
        source="docs/08-evaluation-design.md §7.2",
        summary=(
            "After hardening LLMDecisionEngine JSON key/rubric parsing, both engines "
            "hit 0/52 fallbacks; DeepSeek remains ~23x slower p50 (4.63 s vs 0.20 s) "
            "and ~39x slower p95 (9.34 s vs 0.24 s) at EUR 0.3075/100 vs EUR 0.00/100."
        ),
        engines=(
            StaticAblationEngineRow(
                engine="jev",
                display_name="System 1 (Jev)",
                decisions=52,
                fallback_decisions=0,
                fallback_rate_pct=0.0,
                gate_latency_p50_ms=200.3,
                gate_latency_p95_ms=237.4,
                cost_eur_per_100_incidents=0.0,
                contradiction_f1=1.0,
                brier_score=0.0041,
                ece=0.044,
                constraint_parser_accuracy=1.0,
                escalation_tier_accuracy=1.0,
                effective_engines=("jev",),
            ),
            StaticAblationEngineRow(
                engine="deepseek",
                display_name="System 2 (DeepSeek)",
                decisions=52,
                fallback_decisions=0,
                fallback_rate_pct=0.0,
                gate_latency_p50_ms=4626.4,
                gate_latency_p95_ms=9341.9,
                cost_eur_per_100_incidents=0.3075,
                contradiction_f1=1.0,
                brier_score=0.0005,
                ece=0.0187,
                constraint_parser_accuracy=1.0,
                escalation_tier_accuracy=1.0,
                effective_engines=("llm",),
            ),
        ),
    ),
    StaticAblationRun(
        id="golden_post_fix_frozen",
        label="golden — post-fix hardened parser",
        split="golden",
        mlflow_run_id="c96a0142403143e4bb606c3f3af3bebf",
        source="docs/08-evaluation-design.md §7.2",
        summary=(
            "Both engines achieve 0/25 fallbacks and F1 1.00; DeepSeek retains a small "
            "calibration edge (Brier 0.0005 vs 0.0029) but is ~21x slower p50 "
            "(4.30 s vs 0.20 s) and ~38x slower p95 (9.32 s vs 0.24 s)."
        ),
        engines=(
            StaticAblationEngineRow(
                engine="jev",
                display_name="System 1 (Jev)",
                decisions=25,
                fallback_decisions=0,
                fallback_rate_pct=0.0,
                gate_latency_p50_ms=201.1,
                gate_latency_p95_ms=242.8,
                cost_eur_per_100_incidents=0.0,
                contradiction_f1=1.0,
                brier_score=0.0029,
                ece=0.0384,
                constraint_parser_accuracy=1.0,
                escalation_tier_accuracy=1.0,
                effective_engines=("jev",),
            ),
            StaticAblationEngineRow(
                engine="deepseek",
                display_name="System 2 (DeepSeek)",
                decisions=25,
                fallback_decisions=0,
                fallback_rate_pct=0.0,
                gate_latency_p50_ms=4304.7,
                gate_latency_p95_ms=9318.1,
                cost_eur_per_100_incidents=0.2887,
                contradiction_f1=1.0,
                brier_score=0.0005,
                ece=0.0198,
                constraint_parser_accuracy=1.0,
                escalation_tier_accuracy=1.0,
                effective_engines=("llm",),
            ),
        ),
    ),
)


def _load_events_dev_summary(path: Path) -> StaticSplitSummary:
    """Read and sanitize ``eval_events_dev.json`` without internal URLs."""
    payload = json.loads(path.read_text(encoding="utf-8"))
    metadata = payload.get("metadata", {})
    metrics: list[StaticMetric] = []
    for raw in payload["metrics"]:
        details = raw.get("details") or {}
        note: str | None = None
        if raw["name"] == "p90_calibration_coverage" and "covered" in details:
            note = f"{details['covered']}/{details['holdout_total']} holdouts covered"
        elif raw["name"] == "fork_p95_latency_ms" and "p50_ms" in details:
            note = (
                f"p50 {details['p50_ms']} ms / p95 {details['p95_ms']} ms / "
                f"max {details['max_ms']} ms ({details['samples']} samples)"
            )
        elif raw["name"] in {"event_detection_rate", "recommendation_acceptance_rate"}:
            count_key = "detected" if "detected" in details else "accepted"
            if count_key in details and "total" in details:
                note = f"{details[count_key]}/{details['total']}"
        elif raw["name"] == "zero_recompute_rate" and "zero_recompute" in details:
            note = f"{details['zero_recompute']}/{details['total']} forks"
        elif raw["name"] == "llm_cost_eur_per_event":
            note = f"{details.get('total_llm_cost_eur', 0.0)} EUR across {details.get('events', 0)} events"
        metrics.append(
            StaticMetric(
                name=str(raw["name"]),
                value=float(raw["value"]),
                unit=str(raw["unit"]),
                threshold=str(raw["threshold"]),
                passed=bool(raw["passed"]),
                note=note,
            )
        )
    return StaticSplitSummary(
        split="events_dev",
        label="v2 Isolated Events Dev (30 seeded events)",
        incidents_total=int(payload["incidents_total"]),
        incidents_evaluated=int(payload["incidents_evaluated"]),
        elapsed_seconds=float(payload["elapsed_seconds"]),
        all_passed=bool(payload["all_passed"]),
        mlflow_run_id=payload.get("mlflow_run_id"),
        source="data/evals/eval_events_dev.json",
        golden_incidents_used=int(metadata.get("golden_incidents_used", 0)),
        metrics=tuple(metrics),
        caveats=(
            "Strictly isolated from v1 frozen golden split (golden_incidents_used=0).",
        ),
    )


def _load_chaos_summary(path: Path) -> StaticChaosSummary:
    """Read and sanitize ``chaos_report.json`` for public static hosting."""
    payload = json.loads(path.read_text(encoding="utf-8"))
    scenarios = tuple(
        StaticChaosScenario(
            scenario_id=str(item["scenario_id"]),
            title=str(item["title"]),
            fault_injected=str(item["fault_injected"]),
            acceptance=str(item["acceptance"]),
            status="PASS" if item["passed"] else "FAIL",
            passed=bool(item["passed"]),
            duration_ms=float(item["duration_ms"]),
            summary=str(item["summary"]),
        )
        for item in payload["scenarios"]
    )
    return StaticChaosSummary(
        schema_version=str(payload["schema_version"]),
        seed=int(payload["seed"]),
        total=int(payload["total"]),
        passed=int(payload["passed"]),
        failed=int(payload["failed"]),
        all_passed=bool(payload["all_passed"]),
        duration_ms=float(payload["duration_ms"]),
        scenarios=scenarios,
    )


def build_static_evals_bundle(
    *,
    evals_dir: Path = DEFAULT_EVALS_DIR,
    chaos_report_path: Path = DEFAULT_CHAOS_REPORT,
) -> StaticEvalsBundle:
    """Build the validated static ``/evals.json`` bundle from repo artifacts."""
    ablation_path = evals_dir / "ablation_dev.json"
    eval_dev_path = evals_dir / "eval_dev.json"
    events_dev_path = evals_dir / "eval_events_dev.json"

    ablation_raw = json.loads(ablation_path.read_text(encoding="utf-8"))
    pre_fix_run_id = "bd14b082b6ec447383f4aa25cf5e87cf"
    if eval_dev_path.is_file():
        eval_dev_meta = json.loads(eval_dev_path.read_text(encoding="utf-8"))
        if eval_dev_meta.get("mlflow_run_id"):
            pre_fix_run_id = str(eval_dev_meta["mlflow_run_id"])

    pre_fix_ablation = StaticAblationRun(
        id="dev_pre_fix_raw_schema",
        label="dev — pre-fix raw schema contract",
        split="dev",
        mlflow_run_id=pre_fix_run_id,
        source="data/evals/ablation_dev.json",
        summary=(
            "Raw generative JSON output caused DeepSeek to fall back on 32/52 (61.5%) "
            "gate decisions with 15.32 s p95 latency, versus 0/52 (0.0%) fallbacks "
            "and 212.3 ms p95 latency for calibrated System 1 (Jev)."
        ),
        engines=tuple(_engine_row_from_raw(row) for row in ablation_raw),
    )

    events_dev = _load_events_dev_summary(events_dev_path)
    chaos = _load_chaos_summary(chaos_report_path)

    return StaticEvalsBundle(
        provenance=StaticProvenance(
            generated_from=(
                "docs/08-evaluation-design.md §7.1-§7.3",
                "data/evals/ablation_dev.json",
                "data/evals/eval_events_dev.json",
                "data/outputs/chaos_report.json",
            )
        ),
        v1_dev=_FROZEN_V1_DEV,
        v1_golden=_FROZEN_V1_GOLDEN,
        v1_golden_incidents=_FROZEN_GOLDEN_INCIDENTS,
        v2_events_dev=events_dev,
        ablation_runs=(pre_fix_ablation, *_FROZEN_POST_FIX_ABLATIONS),
        chaos=chaos,
    )


def export_static_evals(
    *,
    evals_dir: Path = DEFAULT_EVALS_DIR,
    chaos_report_path: Path = DEFAULT_CHAOS_REPORT,
    output_path: Path = DEFAULT_OUTPUT_PATH,
) -> Path:
    """Write the validated static bundle JSON to ``output_path``."""
    bundle = build_static_evals_bundle(
        evals_dir=evals_dir,
        chaos_report_path=chaos_report_path,
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    rendered = json.dumps(bundle.model_dump(mode="json"), indent=2) + "\n"
    output_path.write_text(rendered, encoding="utf-8")
    return output_path


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for exporting static ``/evals.json`` artifacts."""
    parser = argparse.ArgumentParser(
        description="Export static MLflow-free JSON bundle for the public /evals page."
    )
    parser.add_argument("--evals-dir", type=Path, default=DEFAULT_EVALS_DIR)
    parser.add_argument("--chaos-report", type=Path, default=DEFAULT_CHAOS_REPORT)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT_PATH)
    args = parser.parse_args(argv)
    written = export_static_evals(
        evals_dir=args.evals_dir,
        chaos_report_path=args.chaos_report,
        output_path=args.output,
    )
    print(f"Exported static /evals bundle to {written}")  # noqa: T201
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
