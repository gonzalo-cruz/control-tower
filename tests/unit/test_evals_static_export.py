"""Contract tests for the static MLflow-free ``web/public/evals.json`` export."""

from __future__ import annotations

import json
from pathlib import Path

from control_tower.evals.export_static import (
    SYNTHETIC_DISCLAIMER,
    StaticEvalsBundle,
    export_static_evals,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
STATIC_EXPORT = PROJECT_ROOT / "web" / "public" / "evals.json"


def test_committed_static_evals_bundle_matches_contract_and_hides_mlflow() -> None:
    assert STATIC_EXPORT.is_file(), f"Missing static export: {STATIC_EXPORT}"
    raw_text = STATIC_EXPORT.read_text(encoding="utf-8")

    # Never leak internal tracking URIs or local machine paths into public assets.
    assert "localhost:5000" not in raw_text
    assert "/home/" not in raw_text
    assert "mlflow_tracking_uri" not in raw_text

    bundle = StaticEvalsBundle.model_validate(json.loads(raw_text))
    assert bundle.provenance.reference_customer == "Iberia Polymers"
    assert bundle.provenance.disclaimer == SYNTHETIC_DISCLAIMER
    assert bundle.provenance.mlflow_publicly_exposed is False
    assert bundle.provenance.golden_split_isolated is True

    assert bundle.v1_dev.all_passed is True
    assert bundle.v1_golden.all_passed is True
    assert len(bundle.v1_golden_incidents) == 15
    assert bundle.v2_events_dev.all_passed is True
    assert bundle.v2_events_dev.golden_incidents_used == 0
    assert bundle.chaos.all_passed is True
    assert bundle.chaos.passed == 6
    assert bundle.chaos.total == 6

    pre_fix = next(
        run for run in bundle.ablation_runs if run.id == "dev_pre_fix_raw_schema"
    )
    by_engine = {row.engine: row for row in pre_fix.engines}
    assert by_engine["deepseek"].fallback_decisions == 32
    assert by_engine["deepseek"].fallback_rate_pct == 61.54
    assert by_engine["deepseek"].gate_latency_p95_ms > 15000.0
    assert by_engine["jev"].fallback_decisions == 0
    assert by_engine["jev"].gate_latency_p95_ms < 250.0


def test_export_static_evals_round_trips_into_valid_bundle(tmp_path: Path) -> None:
    evals_dir = tmp_path / "evals"
    evals_dir.mkdir()
    (evals_dir / "ablation_dev.json").write_text(
        json.dumps(
            [
                {
                    "engine": "jev",
                    "display_name": "System 1 (Jev)",
                    "decisions": 52,
                    "fallback_decisions": 0,
                    "gate_latency_p50_ms": 164.1,
                    "gate_latency_p95_ms": 212.3,
                    "cost_eur_per_100_incidents": 0.0,
                    "contradiction_f1": 1.0,
                    "brier_score": 0.004,
                    "ece": 0.043,
                    "constraint_parser_accuracy": 1.0,
                    "escalation_tier_accuracy": 1.0,
                    "effective_engines": ["jev"],
                },
                {
                    "engine": "deepseek",
                    "display_name": "System 2 (DeepSeek)",
                    "decisions": 52,
                    "fallback_decisions": 32,
                    "gate_latency_p50_ms": 5782.4,
                    "gate_latency_p95_ms": 15322.4,
                    "cost_eur_per_100_incidents": 0.0938,
                    "contradiction_f1": 1.0,
                    "brier_score": 0.0007,
                    "ece": 0.024,
                    "constraint_parser_accuracy": 1.0,
                    "escalation_tier_accuracy": 1.0,
                    "effective_engines": ["deterministic", "llm"],
                },
            ]
        ),
        encoding="utf-8",
    )
    (evals_dir / "eval_events_dev.json").write_text(
        json.dumps(
            {
                "split": "events_dev",
                "incidents_total": 30,
                "incidents_evaluated": 30,
                "elapsed_seconds": 6.1,
                "all_passed": True,
                "metadata": {"golden_incidents_used": 0},
                "metrics": [
                    {
                        "name": "event_detection_rate",
                        "value": 100.0,
                        "unit": "%",
                        "threshold": ">= 95%",
                        "passed": True,
                        "details": {"detected": 30, "total": 30},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    chaos_path = tmp_path / "chaos_report.json"
    chaos_path.write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "seed": 202701,
                "total": 1,
                "passed": 1,
                "failed": 0,
                "all_passed": True,
                "duration_ms": 100.0,
                "scenarios": [
                    {
                        "scenario_id": "CH-01",
                        "title": "External feed fallback",
                        "fault_injected": "HTTP 500",
                        "acceptance": "Snapshot fallback",
                        "passed": True,
                        "duration_ms": 100.0,
                        "summary": "Fell back cleanly",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    out = tmp_path / "public" / "evals.json"
    export_static_evals(
        evals_dir=evals_dir,
        chaos_report_path=chaos_path,
        output_path=out,
    )
    loaded = StaticEvalsBundle.model_validate(json.loads(out.read_text("utf-8")))
    assert loaded.v2_events_dev.incidents_total == 30
    assert loaded.chaos.passed == 1
