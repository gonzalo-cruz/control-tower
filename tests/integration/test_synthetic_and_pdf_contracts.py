"""Concise E2E contract tests for synthetic splits determinism and PDF bbox forensics."""

from __future__ import annotations

from pathlib import Path

from control_tower.synthetic.dirty_injector import (
    S1_CONTRACT_SLA_EUR_PER_HOUR,
    S1_FURNACE_RESTART_CLIFF_EUR,
    S1_STALE_SLA_EUR_PER_HOUR,
    build_dirty_contract_artifacts,
)
from control_tower.synthetic.generator import generate_dataset
from control_tower.synthetic.pdf_factory import verify_manifest


def test_seeded_generator_is_deterministic_with_zero_split_leakage() -> None:
    """Same seed produces byte-identical output and disjoint 30 dev / 15 golden splits."""
    ds1 = generate_dataset(seed=202701)
    ds2 = generate_dataset(seed=202701)

    assert ds1.model_dump_json() == ds2.model_dump_json()

    dev_ids = {inc.incident_id for inc in ds1.incidents if inc.split == "dev"}
    golden_ids = {inc.incident_id for inc in ds1.incidents if inc.split == "golden"}
    assert len(dev_ids) == 30
    assert len(golden_ids) == 15
    assert dev_ids.isdisjoint(golden_ids)


def test_pdf_factory_and_contradictions_verify_pymupdf_bboxes(tmp_path: Path) -> None:
    """Generated ReportLab PDFs verify 100% verbatim text + normalized bboxes via PyMuPDF."""
    artifacts = build_dirty_contract_artifacts(tmp_path)
    report = verify_manifest(artifacts.manifest, tmp_path)

    assert report.valid, f"PDF manifest verification issues: {report.issues}"
    assert len(list(tmp_path.glob("*.pdf"))) >= 4

    by_id = {c.contradiction_id: c for c in artifacts.report.contradictions}
    s1 = by_id["S1-IBERPLAST-SLA-CLIFF"]
    assert s1.severity == "CRITICAL"
    assert s1.stale_erp_values["sla_penalty_eur_per_hour"] == S1_STALE_SLA_EUR_PER_HOUR
    assert (
        s1.contract_values["sla_penalty_eur_per_hour"] == S1_CONTRACT_SLA_EUR_PER_HOUR
    )
    assert s1.contract_values["stoppage_cliff_eur"] == S1_FURNACE_RESTART_CLIFF_EUR
    assert s1.citation.page_number == 4
    assert len(s1.citation.bbox_json) == 4
    assert all(0.0 <= coord <= 1.0 for coord in s1.citation.bbox_json)

    unlock_ids = {u.unlock_id for u in artifacts.report.unlock_clauses}
    assert {"S1-UNLOCK-FM-11.3", "S2-UNLOCK-RAIL-WAIVER-4.1"} <= unlock_ids
