"""Build deterministic offline demo assets baked into deploy images (F6-01).

The public zero-key Replay deployment must serve the 2.5D telemetry, forensic
PDF page PNGs and Delta/DuckDB Medallion workbench without external network
calls. This module renders the synthetic contract corpus and runs the snapshot
lakehouse pipeline so ``Dockerfile.api`` produces a self-contained image.
"""

from __future__ import annotations

import argparse
import logging
import time
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

from control_tower.config import Settings
from control_tower.evals.runner import contract_specs_from_ground_truth
from control_tower.lakehouse.ingest import run_pipeline
from control_tower.synthetic.generator import DEFAULT_SEED, generate_dataset
from control_tower.synthetic.pdf_factory import MANIFEST_FILENAME, build_contract_corpus

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_PDF_DIR = PROJECT_ROOT / "data" / "contracts"
DEFAULT_SNAPSHOT_DIR = PROJECT_ROOT / "data" / "external" / "snapshots"


@dataclass(frozen=True, slots=True)
class OfflineAssetReport:
    """Summary of generated deploy assets."""

    pdf_dir: str
    pdf_documents: int
    delta_bronze_dir: str
    warehouse_path: str
    dbt_status: str
    healthy: bool
    elapsed_seconds: float


def build_offline_assets(
    settings: Settings | None = None,
    *,
    pdf_dir: Path | None = None,
    snapshot_dir: Path | None = None,
) -> OfflineAssetReport:
    """Generate contract PDFs plus Delta Bronze/Silver/Gold and DuckDB Gold.

    Args:
        settings: Optional runtime settings (defaults to environment/cwd).
        pdf_dir: Contract PDF output directory (defaults to ``data/contracts``).
        snapshot_dir: Tracked SHA-256 feed snapshots directory.

    Returns:
        Report with document count, warehouse paths and pipeline health.
    """
    started = time.perf_counter()
    resolved_settings = settings if settings is not None else Settings()
    resolved_pdf_dir = pdf_dir if pdf_dir is not None else DEFAULT_PDF_DIR
    resolved_snapshot_dir = (
        snapshot_dir if snapshot_dir is not None else DEFAULT_SNAPSHOT_DIR
    )
    dataset = generate_dataset(seed=DEFAULT_SEED)
    specs = contract_specs_from_ground_truth(dataset.ground_truth.contract_documents)
    manifest = build_contract_corpus(resolved_pdf_dir, specs)
    manifest_path = resolved_pdf_dir / MANIFEST_FILENAME
    if not manifest_path.is_file():
        raise RuntimeError(f"Contract manifest was not written: {manifest_path}")
    report = run_pipeline(
        resolved_settings,
        mode="snapshot",
        snapshot_dir=resolved_snapshot_dir,
        dataset=dataset,
    )
    if not report.healthy:
        raise RuntimeError("Snapshot lakehouse pipeline reported unhealthy artifacts")
    return OfflineAssetReport(
        pdf_dir=str(resolved_pdf_dir),
        pdf_documents=len(manifest.pdfs),
        delta_bronze_dir=report.bronze_dir,
        warehouse_path=report.warehouse_path,
        dbt_status=report.dbt_status,
        healthy=report.healthy,
        elapsed_seconds=round(time.perf_counter() - started, 3),
    )


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point used by ``Dockerfile.api`` during image builds."""
    parser = argparse.ArgumentParser(
        description="Build offline contract PDFs and Medallion demo assets."
    )
    parser.add_argument("--pdf-dir", type=Path, default=None)
    parser.add_argument("--snapshot-dir", type=Path, default=None)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        report = build_offline_assets(
            pdf_dir=args.pdf_dir,
            snapshot_dir=args.snapshot_dir,
        )
    except Exception as exc:
        logger.error("Offline asset build failed: %s", exc)
        return 1
    logger.info("Offline deploy assets ready: %s", asdict(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
