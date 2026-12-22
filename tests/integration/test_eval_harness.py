"""E2E smoke test for ``uv run eval`` metrics, ablation and MLflow logging."""

from __future__ import annotations

import json
from pathlib import Path

from mlflow.tracking import MlflowClient

from control_tower.config import Settings
from control_tower.db.postgres import apply_migrations, connect
from control_tower.evals.runner import run_eval


def test_eval_harness_limit_one_logs_metrics_and_ablation_table(
    tmp_path: Path,
) -> None:
    mlflow_uri = f"sqlite:///{tmp_path / 'mlflow_eval.db'}"
    settings = Settings(
        mlflow_tracking_uri=mlflow_uri,
        external_feeds_mode="snapshot",
        decision_engine="deterministic",
        llm_api_key=None,
        typesafe_api_key=None,
    )
    sentinel_chunk = "EVAL-SENTINEL-PRESERVE-CHUNK"
    database_url = Settings().database_url
    with connect(database_url) as conn:
        apply_migrations(conn)
        conn.execute(
            "DELETE FROM rag.contract_chunks WHERE chunk_id = %s",
            (sentinel_chunk,),
        )
        conn.execute(
            """
            INSERT INTO rag.contract_chunks (
                chunk_id, pdf_id, doc_type, entity_id, page_number, clause_id,
                section_title, content, char_start, char_end, bbox_json
            ) VALUES (
                %s, 'CTR-SENTINEL', 'MSA', 'SENTINEL', 1, '1.1',
                'Sentinel', 'Sentinel clause preserved across eval', 0, 12,
                '[0.1,0.1,0.2,0.2]'::jsonb
            )
            """,
            (sentinel_chunk,),
        )
        conn.commit()
    try:
        output_dir = tmp_path / "eval_reports"
        report = run_eval(
            split="dev",
            ablation="decision-engine",
            limit=1,
            output_dir=output_dir,
            settings=settings,
            write_outputs=True,
            log_mlflow=True,
        )
        with connect(database_url) as conn:
            row = conn.execute(
                "SELECT 1 FROM rag.contract_chunks WHERE chunk_id = %s",
                (sentinel_chunk,),
            ).fetchone()
        assert row is not None
    finally:
        with connect(database_url) as conn:
            conn.execute(
                "DELETE FROM rag.contract_chunks WHERE chunk_id = %s",
                (sentinel_chunk,),
            )
            conn.commit()
    metric_names = {metric.name for metric in report.metrics}
    assert len(report.metrics) == 10
    assert {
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
    } == metric_names
    assert report.incidents_evaluated == 1
    assert report.all_passed
    assert report.mlflow_run_id is not None
    assert {row.engine for row in report.ablation} == {"jev", "deepseek"}
    assert (output_dir / "eval_dev.json").is_file()
    assert (output_dir / "eval_dev.md").is_file()
    assert (output_dir / "ablation_dev.json").is_file()

    client = MlflowClient(tracking_uri=mlflow_uri)
    run = client.get_run(report.mlflow_run_id)
    assert "sql_impact_exact_match" in run.data.metrics
    artifact_path = client.download_artifacts(
        report.mlflow_run_id,
        "ablation_jev_vs_deepseek.json",
        dst_path=str(tmp_path / "artifacts"),
    )
    table = json.loads(Path(artifact_path).read_text(encoding="utf-8"))
    columns = list(table["columns"])
    rows = [dict(zip(columns, row, strict=True)) for row in table["data"]]
    assert len(rows) == 2
    assert {row["engine"] for row in rows} == {"jev", "deepseek"}
    assert "p95_latency_ms" in columns
    assert "brier_score" in columns
    assert "ece" in columns
    assert "effective_engines" in columns
    assert "fallback_decisions" in columns
    assert "cost_eur_per_100_incidents" in columns
