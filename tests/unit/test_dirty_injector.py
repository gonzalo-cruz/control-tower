"""Tests for S1/S2 dirty contract injections and bbox-backed unlock anchors."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pymupdf

from control_tower.synthetic.dirty_injector import (
    INJECTIONS_FILENAME,
    S1_CONTRACT_SLA_EUR_PER_HOUR,
    S1_FURNACE_RESTART_CLIFF_EUR,
    S1_STALE_SLA_EUR_PER_HOUR,
    S2_RAIL_MIN_LOT_T,
    S2_RAIL_WAIVER_FEE_EUR,
    S2_STRIKE_SURCHARGE_PCT,
    DirtyContractArtifacts,
    build_dirty_contract_artifacts,
    build_dirty_injections,
)
from control_tower.synthetic.pdf_factory import MANIFEST_FILENAME, normalize_ws


def _build(tmp_path: Path) -> tuple[DirtyContractArtifacts, Path]:
    output_dir = tmp_path / "contracts"
    artifacts = build_dirty_contract_artifacts(output_dir)
    return artifacts, output_dir


def _assert_bbox_extracts_quote(
    output_dir: Path,
    filename: str,
    page_number: int,
    bbox: tuple[float, float, float, float],
    quote: str,
) -> None:
    with pymupdf.open(output_dir / filename) as doc:  # type: ignore[no-untyped-call]
        page = doc[page_number - 1]
        width, height = page.rect.width, page.rect.height
        x0, y0, x1, y1 = bbox
        assert 0.0 <= x0 < x1 <= 1.0
        assert 0.0 <= y0 < y1 <= 1.0
        clip = pymupdf.Rect(  # type: ignore[no-untyped-call]
            x0 * width - 0.75,
            y0 * height - 0.75,
            x1 * width + 0.75,
            y1 * height + 0.75,
        )
        extracted = normalize_ws(page.get_text("text", clip=clip, sort=True))
        assert extracted == normalize_ws(quote)


def test_s1_dirty_injection_stale_erp_vs_addendum_page_4(tmp_path: Path) -> None:
    artifacts, output_dir = _build(tmp_path)
    report = artifacts.report
    s1 = next(
        item
        for item in report.contradictions
        if item.contradiction_id == "S1-IBERPLAST-SLA-CLIFF"
    )
    assert s1.scenario == "S1"
    assert s1.contradiction_class == "a_stale_erp_addendum"
    assert s1.severity == "CRITICAL"
    assert s1.requires_escalation is True
    assert s1.entity_id == "CUST-IBERPLAST"
    assert s1.stale_erp_values["sla_penalty_eur_per_hour"] == (
        S1_STALE_SLA_EUR_PER_HOUR
    )
    assert s1.stale_erp_values["sla_penalty_eur_per_hour"] == 1200.0
    assert s1.contract_values["sla_penalty_eur_per_hour"] == (
        S1_CONTRACT_SLA_EUR_PER_HOUR
    )
    assert s1.contract_values["sla_penalty_eur_per_hour"] == 3400.0
    assert s1.contract_values["stoppage_cliff_eur"] == (S1_FURNACE_RESTART_CLIFF_EUR)
    assert s1.contract_values["stoppage_cliff_eur"] == 85_000.0
    assert s1.stale_erp_values["stoppage_threshold_hours"] is None
    assert s1.contract_values["stoppage_threshold_hours"] == 36
    assert s1.citation.pdf_id == "CTR-IBERPLAST-2026-ADD"
    assert s1.citation.clause_id == "7.2"
    assert s1.citation.page_number == 4
    assert "3,400 EUR/h" in s1.citation.verbatim_quote
    assert "85,000 EUR" in s1.citation.verbatim_quote
    _assert_bbox_extracts_quote(
        output_dir,
        "CTR-IBERPLAST-2026-ADD.pdf",
        4,
        s1.citation.bbox_json,
        s1.citation.verbatim_quote,
    )
    assert s1.superseded_citation is not None
    assert s1.superseded_citation.pdf_id == "CTR-IBERPLAST-2026-MSA"
    assert s1.superseded_citation.clause_id == "7.1"
    assert "1,200 EUR/h" in s1.superseded_citation.verbatim_quote

    fm = next(
        item for item in report.unlock_clauses if item.unlock_id == "S1-UNLOCK-FM-11.3"
    )
    assert fm.kind == "force_majeure"
    assert fm.citation.pdf_id == "CTR-IBERPLAST-2026-ADD"
    assert fm.citation.clause_id == "11.3"
    assert fm.contract_terms["wave_height_threshold_m"] == 3.5
    assert fm.contract_terms["notice_window_h"] == 12
    _assert_bbox_extracts_quote(
        output_dir,
        "CTR-IBERPLAST-2026-ADD.pdf",
        fm.citation.page_number,
        fm.citation.bbox_json,
        fm.citation.verbatim_quote,
    )


def test_s2_dirty_injection_transiberia_surcharge_minlot_and_waiver(
    tmp_path: Path,
) -> None:
    artifacts, output_dir = _build(tmp_path)
    report = artifacts.report
    s2 = next(
        item
        for item in report.contradictions
        if item.contradiction_id == "S2-TRANSIBERIA-SURCHARGE-MINLOT"
    )
    assert s2.scenario == "S2"
    assert s2.contradiction_class == "b_hidden_carrier_tariff"
    assert s2.entity_id == "CARRIER-TRANSIBERIA"
    assert s2.stale_erp_values["strike_surcharge_pct"] == 0.0
    assert s2.stale_erp_values["rail_min_lot_t"] is None
    assert s2.contract_values["strike_surcharge_pct"] == S2_STRIKE_SURCHARGE_PCT
    assert s2.contract_values["strike_surcharge_pct"] == 28.0
    assert s2.contract_values["rail_min_lot_t"] == S2_RAIL_MIN_LOT_T
    assert s2.contract_values["rail_min_lot_t"] == 60.0
    assert s2.citation.pdf_id == "CTR-TRANSIBERIA"
    assert s2.citation.clause_id == "3.4"
    assert s2.citation.page_number == 2
    assert "28%" in s2.citation.verbatim_quote
    assert "60 t" in s2.citation.verbatim_quote
    _assert_bbox_extracts_quote(
        output_dir,
        "CTR-TRANSIBERIA.pdf",
        2,
        s2.citation.bbox_json,
        s2.citation.verbatim_quote,
    )

    waiver = next(
        item
        for item in report.unlock_clauses
        if item.unlock_id == "S2-UNLOCK-RAIL-WAIVER-4.1"
    )
    assert waiver.kind == "rail_min_lot_waiver"
    assert waiver.fee_eur == S2_RAIL_WAIVER_FEE_EUR
    assert waiver.fee_eur == 4200.0
    assert waiver.citation.pdf_id == "CTR-TRANSIBERIA"
    assert waiver.citation.clause_id == "4.1"
    assert "4,200 EUR" in waiver.citation.verbatim_quote
    _assert_bbox_extracts_quote(
        output_dir,
        "CTR-TRANSIBERIA.pdf",
        waiver.citation.page_number,
        waiver.citation.bbox_json,
        waiver.citation.verbatim_quote,
    )


def test_dirty_artifacts_json_written_and_deterministic(tmp_path: Path) -> None:
    artifacts_a, dir_a = _build(tmp_path / "a")
    artifacts_b, dir_b = _build(tmp_path / "b")
    assert artifacts_a.report == artifacts_b.report
    assert artifacts_a.manifest == artifacts_b.manifest
    manifest_sha = hashlib.sha256((dir_a / MANIFEST_FILENAME).read_bytes()).hexdigest()
    assert artifacts_a.report.manifest_sha256 == manifest_sha
    in_memory_report = build_dirty_injections(artifacts_a.manifest)
    assert in_memory_report == artifacts_a.report
    report_bytes_a = (dir_a / INJECTIONS_FILENAME).read_bytes()
    report_bytes_b = (dir_b / INJECTIONS_FILENAME).read_bytes()
    assert report_bytes_a == report_bytes_b
    payload = json.loads(report_bytes_a)
    assert payload["schema_version"] == "1.0"
    assert len(payload["contradictions"]) == 2
    assert len(payload["unlock_clauses"]) == 2
    for contradiction in payload["contradictions"]:
        assert len(contradiction["citation"]["bbox_json"]) == 4
