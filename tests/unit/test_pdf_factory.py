"""Acceptance tests for the deterministic multi-doc PDF factory and PyMuPDF bbox."""

from __future__ import annotations

from pathlib import Path

import pymupdf
import pytest

from control_tower.synthetic.pdf_factory import (
    MANIFEST_FILENAME,
    ClauseManifestEntry,
    ClauseSpec,
    ContractManifest,
    ContractPage,
    ContractPdfLayoutError,
    ContractSpec,
    build_contract_corpus,
    build_contract_pdf,
    normalize_ws,
    verify_manifest,
)


def _build(tmp_path: Path) -> tuple[ContractManifest, Path]:
    output_dir = tmp_path / "contracts"
    manifest = build_contract_corpus(output_dir)
    return manifest, output_dir


def _clip_text(
    pdf_path: Path,
    clause: ClauseManifestEntry,
) -> str:
    with pymupdf.open(pdf_path) as doc:  # type: ignore[no-untyped-call]
        page = doc[clause.page_number - 1]
        width = page.rect.width
        height = page.rect.height
        x0, y0, x1, y1 = clause.bbox_normalized
        rect = pymupdf.Rect(  # type: ignore[no-untyped-call]
            x0 * width - 0.75,
            y0 * height - 0.75,
            x1 * width + 0.75,
            y1 * height + 0.75,
        )
        return normalize_ws(page.get_text("text", clip=rect, sort=True))


def test_contract_corpus_covers_all_four_document_types(tmp_path: Path) -> None:
    manifest, output_dir = _build(tmp_path)
    assert {pdf.doc_type for pdf in manifest.pdfs} == {
        "MSA",
        "ADDENDUM",
        "CARRIER_TARIFF",
        "ADR_ESG_CHARTER",
    }
    assert {pdf.pdf_id for pdf in manifest.pdfs} == {
        "CTR-IBERPLAST-2026-MSA",
        "CTR-IBERPLAST-2026-ADD",
        "CTR-TRANSIBERIA",
        "CTR-ADR-ESG-CHARTER-2026",
    }
    assert (output_dir / MANIFEST_FILENAME).is_file()
    for pdf in manifest.pdfs:
        assert (output_dir / pdf.filename).is_file()
        assert len(pdf.clauses) >= 4


def test_pymupdf_extracts_exact_verbatim_text_and_normalized_bbox(
    tmp_path: Path,
) -> None:
    manifest, output_dir = _build(tmp_path)
    report = verify_manifest(manifest, output_dir)
    assert report.valid, report.issues
    assert report.document_count == 4

    checked = 0
    for entry in manifest.pdfs:
        pdf_path = output_dir / entry.filename
        with pymupdf.open(pdf_path) as doc:  # type: ignore[no-untyped-call]
            assert doc.page_count == entry.page_count
            for clause in entry.clauses:
                assert len(clause.bbox_json) == 4
                x0, y0, x1, y1 = clause.bbox_normalized
                assert 0.0 <= x0 < x1 <= 1.0
                assert 0.0 <= y0 < y1 <= 1.0
                page = doc[clause.page_number - 1]
                page_text = normalize_ws(page.get_text("text"))
                assert normalize_ws(clause.verbatim_quote) in page_text
                assert _clip_text(pdf_path, clause) == normalize_ws(
                    clause.verbatim_quote
                )
                assert clause.char_start < clause.char_end
                checked += 1
    assert checked == report.clause_count
    assert checked >= 40


def test_s1_iberplast_addendum_page_4_clause_7_2_and_force_majeure_11_3(
    tmp_path: Path,
) -> None:
    manifest, output_dir = _build(tmp_path)
    addendum = manifest.pdf("CTR-IBERPLAST-2026-ADD")
    assert addendum.doc_type == "ADDENDUM"
    assert addendum.entity_id == "CUST-IBERPLAST"
    assert addendum.page_count == 5

    clause_7_2 = addendum.clause("7.2")
    assert clause_7_2.page_number == 4
    assert "3,400 EUR/h" in clause_7_2.verbatim_quote
    assert "85,000 EUR" in clause_7_2.verbatim_quote
    assert "36 h" in clause_7_2.verbatim_quote
    assert _clip_text(output_dir / addendum.filename, clause_7_2) == normalize_ws(
        clause_7_2.verbatim_quote
    )

    clause_11_3 = addendum.clause("11.3")
    assert "3.5 m" in clause_11_3.verbatim_quote
    assert "6 consecutive hours" in clause_11_3.verbatim_quote
    assert "90 km/h" in clause_11_3.verbatim_quote
    assert "12 h" in clause_11_3.verbatim_quote
    assert "SHA-256" in clause_11_3.verbatim_quote
    assert _clip_text(output_dir / addendum.filename, clause_11_3) == normalize_ws(
        clause_11_3.verbatim_quote
    )

    msa = manifest.pdf("CTR-IBERPLAST-2026-MSA")
    clause_7_1 = msa.clause("7.1")
    assert "1,200 EUR/h" in clause_7_1.verbatim_quote
    assert _clip_text(output_dir / msa.filename, clause_7_1) == normalize_ws(
        clause_7_1.verbatim_quote
    )


def test_s2_transiberia_clause_3_4_surcharge_min_lot_and_waiver_4_1(
    tmp_path: Path,
) -> None:
    manifest, output_dir = _build(tmp_path)
    tariff = manifest.pdf("CTR-TRANSIBERIA")
    assert tariff.doc_type == "CARRIER_TARIFF"
    assert tariff.entity_name == "TransIberia Logistics S.L."

    clause_3_4 = tariff.clause("3.4")
    assert clause_3_4.page_number == 2
    assert "28% surcharge" in clause_3_4.verbatim_quote
    assert "60 t minimum lot" in clause_3_4.verbatim_quote
    assert _clip_text(output_dir / tariff.filename, clause_3_4) == normalize_ws(
        clause_3_4.verbatim_quote
    )

    clause_4_1 = tariff.clause("4.1")
    assert "4,200 EUR" in clause_4_1.verbatim_quote
    assert "60 t rail minimum lot" in clause_4_1.verbatim_quote
    assert _clip_text(output_dir / tariff.filename, clause_4_1) == normalize_ws(
        clause_4_1.verbatim_quote
    )


def test_charter_contains_adr_rules_stoppage_cliffs_and_carbon_penalty(
    tmp_path: Path,
) -> None:
    manifest, _ = _build(tmp_path)
    charter = manifest.pdf("CTR-ADR-ESG-CHARTER-2026")
    assert charter.doc_type == "ADR_ESG_CHARTER"
    assert "UN 3295" in charter.clause("3.1").verbatim_quote
    assert "PP-HOMO-25" in charter.clause("3.1").verbatim_quote
    assert "55,000 EUR" in charter.clause("2.1").verbatim_quote
    assert "95,000 EUR" in charter.clause("2.1").verbatim_quote
    assert "95 EUR/tCO2e" in charter.clause("4.2").verbatim_quote


def test_pdf_and_manifest_are_byte_deterministic(tmp_path: Path) -> None:
    manifest_a, dir_a = _build(tmp_path / "run_a")
    manifest_b, dir_b = _build(tmp_path / "run_b")
    assert manifest_a == manifest_b
    for filename in [MANIFEST_FILENAME, *(pdf.filename for pdf in manifest_a.pdfs)]:
        assert (dir_a / filename).read_bytes() == (dir_b / filename).read_bytes()
        assert (dir_a / filename).stat().st_size > 0


def test_verification_rejects_bbox_that_misses_the_clause(tmp_path: Path) -> None:
    manifest, output_dir = _build(tmp_path)
    original_pdf = manifest.pdf("CTR-TRANSIBERIA")
    original_clause = original_pdf.clause("3.4")
    tampered_clause = original_clause.model_copy(
        update={"bbox_json": (0.01, 0.01, 0.05, 0.05)}
    )
    tampered_pdf = original_pdf.model_copy(
        update={
            "clauses": tuple(
                tampered_clause if c.clause_id == "3.4" else c
                for c in original_pdf.clauses
            )
        }
    )
    tampered_manifest = manifest.model_copy(
        update={
            "pdfs": tuple(
                tampered_pdf if pdf.pdf_id == original_pdf.pdf_id else pdf
                for pdf in manifest.pdfs
            )
        }
    )
    report = verify_manifest(tampered_manifest, output_dir)
    assert not report.valid
    assert any(
        issue.pdf_id == "CTR-TRANSIBERIA" and issue.clause_id == "3.4"
        for issue in report.issues
    )


def test_overflowing_clause_fails_cleanly_without_partial_pdf(
    tmp_path: Path,
) -> None:
    output_dir = tmp_path / "overflow"
    spec = ContractSpec(
        pdf_id="CTR-OVERFLOW-TEST",
        filename="CTR-OVERFLOW-TEST.pdf",
        doc_type="MSA",
        entity_id="CUST-TEST",
        entity_name="Overflow Test S.L.",
        title="Overflow Probe",
        effective_date="2026-01-01",
        pages=(
            ContractPage(
                heading="Oversized Clause Page",
                clauses=(
                    ClauseSpec(
                        clause_id="1.1",
                        section_title="Oversized Clause",
                        text="Overflow sentence repeated to exceed one page. " * 600,
                    ),
                ),
            ),
        ),
    )
    with pytest.raises(ContractPdfLayoutError, match=r"Clause 1\.1 overflows"):
        build_contract_pdf(spec, output_dir)
    assert not (output_dir / spec.filename).exists()


def test_reference_models_validate_manifest_and_bbox() -> None:
    with pytest.raises(ValueError):
        ClauseManifestEntry(
            clause_id="1.1",
            section_title="Bad",
            page_number=1,
            content="x",
            verbatim_quote="x",
            bbox_json=(0.9, 0.1, 0.2, 0.2),
            char_start=0,
            char_end=1,
        )
    with pytest.raises(ValueError):
        ClauseManifestEntry(
            clause_id="1.1",
            section_title="Bad",
            page_number=1,
            content="x",
            verbatim_quote="x",
            bbox_json=(1.1, 0.1, 1.2, 0.2),
            char_start=0,
            char_end=1,
        )
    with pytest.raises(ValueError):
        ClauseManifestEntry(
            clause_id="1.1",
            section_title="Bad",
            page_number=1,
            content="x",
            verbatim_quote="different",
            bbox_json=(0.1, 0.1, 0.2, 0.2),
            char_start=0,
            char_end=1,
        )
