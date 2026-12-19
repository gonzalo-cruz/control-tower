"""E2E contract test for the 6-scenario Chaos Harness (F3-03)."""

from __future__ import annotations

import json
from pathlib import Path

from control_tower.evals.chaos import run_chaos_harness

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SNAPSHOT_DIR = PROJECT_ROOT / "data" / "external" / "snapshots"


def test_chaos_harness_passes_all_six_and_writes_api_report(tmp_path: Path) -> None:
    output_path = tmp_path / "chaos_report.json"
    report = run_chaos_harness(
        snapshot_dir=SNAPSHOT_DIR,
        output_path=output_path,
    )

    assert report.total == 6
    assert report.passed == 6
    assert report.failed == 0
    assert report.all_passed is True
    assert [scenario.scenario_id for scenario in report.scenarios] == [
        "CH-01",
        "CH-02",
        "CH-03",
        "CH-04",
        "CH-05",
        "CH-06",
    ]
    assert all(
        scenario.status == "PASS" and scenario.passed and scenario.evidence
        for scenario in report.scenarios
    )
    assert all(scenario.error is None for scenario in report.scenarios)

    payload = json.loads(output_path.read_text(encoding="utf-8"))
    assert payload["schema_version"] == "1.0"
    assert payload["all_passed"] is True
    assert payload["total"] == payload["passed"] == 6
    assert payload["failed"] == 0
    assert {item["scenario_id"] for item in payload["scenarios"]} == {
        "CH-01",
        "CH-02",
        "CH-03",
        "CH-04",
        "CH-05",
        "CH-06",
    }
    by_id = {item["scenario_id"]: item for item in payload["scenarios"]}
    assert by_id["CH-01"]["evidence"]["mlflow_tags"]["tags"]
    assert by_id["CH-02"]["evidence"]["guardrail"]["auto_commit_allowed"] is False
    assert by_id["CH-03"]["evidence"]["quarantine_coverage_pct"] == 100.0
    assert by_id["CH-04"]["evidence"]["attempts"] == 3
    assert by_id["CH-05"]["evidence"]["ledger_rows"] == 1
    assert by_id["CH-06"]["evidence"]["rescue"]["move_type"] == "SPOT_CHARTER"
