"""E2E contract tests for the forensic PDF RAG pipeline (F2-01, D3, D18)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import psycopg
import pymupdf
import pytest

from control_tower.db.postgres import apply_migrations, connect
from control_tower.rag.embeddings import EMBEDDING_DIM, embed_text
from control_tower.rag.ingest_pdfs import (
    IngestReport,
    build_chunk_records,
    ingest_directory,
)
from control_tower.rag.render_page import (
    normalized_bbox_to_pixels,
    render_page,
    render_page_bytes,
)
from control_tower.rag.retriever import hybrid_search
from control_tower.synthetic.pdf_factory import (
    ContractManifest,
    build_contract_corpus,
    normalize_ws,
)

DEFAULT_TEST_URL = (
    "postgresql://control_tower:control_tower@localhost:5432/control_tower"
)
_RASTER_PADDING_PT = 0.75


@pytest.fixture(scope="module")
def db_url() -> str:
    url = os.environ.get("DATABASE_URL", DEFAULT_TEST_URL)
    try:
        with psycopg.connect(url, connect_timeout=2):
            pass
    except psycopg.OperationalError as exc:
        pytest.skip(f"PostgreSQL unavailable at {url}: {exc}")
    with connect(url, autocommit=True) as conn:
        apply_migrations(conn)
    return url


@pytest.fixture(scope="module")
def corpus_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    directory = tmp_path_factory.mktemp("contract_pdfs")
    build_contract_corpus(directory)
    return directory


def _manifest(corpus_dir: Path) -> ContractManifest:
    path = corpus_dir / "contracts_manifest.json"
    return ContractManifest.model_validate_json(path.read_text(encoding="utf-8"))


def test_embeddings_are_deterministic_unit_384d_vectors() -> None:
    first = embed_text("Force Majeure wave height exceeds 3.5 m for 6 hours")
    second = embed_text("Force Majeure wave height exceeds 3.5 m for 6 hours")
    other = embed_text("Rail min-lot waiver fee 4,200 EUR per lane")

    assert len(first) == EMBEDDING_DIM
    assert first == second
    assert first != other
    norm = sum(value * value for value in first)
    assert norm == pytest.approx(1.0, abs=1e-9)


def test_ingest_verifies_100pct_bboxes_and_is_idempotent(
    corpus_dir: Path,
    db_url: str,
) -> None:
    manifest = _manifest(corpus_dir)
    records = build_chunk_records(corpus_dir)
    assert len(records) == 40
    assert len({record.chunk_id for record in records}) == 40
    assert records == build_chunk_records(corpus_dir)

    by_id = {record.chunk_id: record for record in records}
    s1_cliff = by_id["CTR-IBERPLAST-2026-ADD:p4:7.2"]
    assert s1_cliff.page_number == 4
    assert "85,000 EUR" in s1_cliff.content
    s2_waiver = by_id["CTR-TRANSIBERIA:p3:4.1"]
    assert "4,200 EUR" in s2_waiver.content

    conn = connect(db_url)
    try:
        first: IngestReport = ingest_directory(corpus_dir, conn=conn)
        assert first.pdf_count == 4
        assert first.chunk_count == 40
        assert first.removed_stale_chunks == 0

        second = ingest_directory(corpus_dir, conn=conn)
        assert second.chunk_count == 40
        assert second.removed_stale_chunks == 0

        rows = conn.execute(
            "SELECT chunk_id, pdf_id, doc_type, page_number, clause_id, "
            "content, char_start, char_end, bbox_json, embedding, fts "
            "FROM rag.contract_chunks ORDER BY chunk_id"
        ).fetchall()
        assert len(rows) == 40

        pdf_paths = {
            entry.pdf_id: corpus_dir / entry.filename for entry in manifest.pdfs
        }
        open_docs: dict[str, Any] = {}
        verified_bboxes = 0
        try:
            for row in rows:
                (
                    chunk_id,
                    pdf_id,
                    _doc_type,
                    page_number,
                    _clause_id,
                    content,
                    char_start,
                    char_end,
                    bbox_json,
                    embedding,
                    fts,
                ) = row
                assert embedding is not None
                assert fts is not None
                assert isinstance(bbox_json, list) and len(bbox_json) == 4
                x0, y0, x1, y1 = (float(value) for value in bbox_json)
                assert 0.0 <= x0 < x1 <= 1.0
                assert 0.0 <= y0 < y1 <= 1.0

                doc = open_docs.get(pdf_id)
                if doc is None:
                    doc = pymupdf.open(pdf_paths[pdf_id])  # type: ignore[no-untyped-call]
                    open_docs[pdf_id] = doc
                page = doc[int(page_number) - 1]
                page_text = normalize_ws(page.get_text("text"))
                assert page_text[int(char_start) : int(char_end)] == content

                width = float(page.rect.width)
                height = float(page.rect.height)
                clip = pymupdf.Rect(  # type: ignore[no-untyped-call]
                    max(0.0, x0 * width - _RASTER_PADDING_PT),
                    max(0.0, y0 * height - _RASTER_PADDING_PT),
                    min(width, x1 * width + _RASTER_PADDING_PT),
                    min(height, y1 * height + _RASTER_PADDING_PT),
                )
                clipped = normalize_ws(page.get_text("text", clip=clip, sort=True))
                assert clipped == content, f"bbox clip mismatch for {chunk_id}"
                verified_bboxes += 1
        finally:
            for doc in open_docs.values():
                doc.close()
        assert verified_bboxes == 40
    finally:
        conn.rollback()
        conn.close()


def test_hybrid_rrf_recall_at_5_and_trap_queries(
    corpus_dir: Path,
    db_url: str,
) -> None:
    manifest = _manifest(corpus_dir)
    conn = connect(db_url)
    try:
        ingest_directory(corpus_dir, conn=conn)
        total = 0
        correct = 0
        for entry in manifest.pdfs:
            for clause in entry.clauses:
                target_chunk = (
                    f"{entry.pdf_id}:p{clause.page_number}:{clause.clause_id}"
                )
                quote_norm = normalize_ws(clause.verbatim_quote)
                body = (
                    quote_norm.split(". ", 1)[1] if ". " in quote_norm else quote_norm
                )
                query = f"{clause.section_title} {' '.join(body.split()[:8])}"
                result = hybrid_search(query, top_k=5, conn=conn)
                total += 1
                if target_chunk in {hit.chunk_id for hit in result.hits}:
                    correct += 1

        recall_at_5 = correct / total
        assert total == 40
        assert recall_at_5 >= 0.95, f"Recall@5 dropped to {recall_at_5:.3f}"

        trap_expectations = {
            "furnace-restart cliff 85,000 EUR 36 h": "CTR-IBERPLAST-2026-ADD:p4:7.2",
            "rail minimum lot 60 t waiver 4,200 EUR 72 h": "CTR-TRANSIBERIA:p3:4.1",
            "ADR Class 3 SOLV-IND-90 PP-HOMO-25 segregation": (
                "CTR-ADR-ESG-CHARTER-2026:p3:3.1"
            ),
        }
        for query, expected_chunk in trap_expectations.items():
            result = hybrid_search(query, top_k=3, conn=conn)
            top_hit = result.hits[0]
            assert top_hit.chunk_id == expected_chunk
            assert top_hit.bm25_rank is not None
            assert top_hit.vector_rank is not None
            expected_rrf = 1.0 / (60 + top_hit.bm25_rank) + 1.0 / (
                60 + top_hit.vector_rank
            )
            assert top_hit.rrf_score == pytest.approx(expected_rrf)
            citation = top_hit.citation
            assert citation.verbatim_quote == top_hit.content
            assert citation.bbox_json == top_hit.bbox_json

        fm_result = hybrid_search(
            "Force Majeure Relief Trigger verified Force Majeure event "
            "Service Level Penalty suspended",
            top_k=3,
            conn=conn,
        )
        assert "CTR-IBERPLAST-2026-ADD:p5:11.3" in {
            hit.chunk_id for hit in fm_result.hits
        }

        filtered = hybrid_search(
            "ADR Class 3 segregation",
            top_k=5,
            doc_types=["ADR_ESG_CHARTER"],
            conn=conn,
        )
        assert filtered.hits
        assert all(hit.doc_type == "ADR_ESG_CHARTER" for hit in filtered.hits)
        empty = hybrid_search("   ", top_k=5, conn=conn)
        assert empty.hits == ()
    finally:
        conn.rollback()
        conn.close()


def test_cached_150dpi_png_render_and_bbox_pixel_mapping(
    corpus_dir: Path,
    tmp_path: Path,
) -> None:
    manifest = _manifest(corpus_dir)
    addendum = manifest.pdf("CTR-IBERPLAST-2026-ADD")
    records = build_chunk_records(corpus_dir)
    clause_7_2 = next(
        record
        for record in records
        if record.chunk_id == "CTR-IBERPLAST-2026-ADD:p4:7.2"
    )
    pdf_path = corpus_dir / addendum.filename
    cache_dir = tmp_path / "page_cache"

    rendered = render_page(pdf_path, 4, cache_dir=cache_dir)
    assert rendered.page_number == 4
    assert rendered.dpi == 150
    assert abs(rendered.width_px - rendered.width_pt * 150 / 72) <= 1.5
    assert abs(rendered.height_px - rendered.height_pt * 150 / 72) <= 1.5
    assert rendered.png_path.is_file()
    png_bytes = rendered.png_path.read_bytes()
    assert png_bytes.startswith(b"\x89PNG\r\n\x1a\n")
    assert len(png_bytes) > 5_000

    first_mtime = rendered.png_path.stat().st_mtime_ns
    cached = render_page(pdf_path, 4, cache_dir=cache_dir)
    assert cached.png_path == rendered.png_path
    assert cached.png_path.stat().st_mtime_ns == first_mtime
    assert render_page_bytes(pdf_path, 4, cache_dir=cache_dir) == png_bytes

    pixel_bbox = normalized_bbox_to_pixels(
        clause_7_2.bbox_json,
        rendered.width_px,
        rendered.height_px,
    )
    px0, py0, px1, py1 = pixel_bbox
    assert 0 <= px0 < px1 <= rendered.width_px
    assert 0 <= py0 < py1 <= rendered.height_px
    assert px0 / rendered.width_px == pytest.approx(clause_7_2.bbox_json[0], abs=0.002)
    assert py1 / rendered.height_px == pytest.approx(clause_7_2.bbox_json[3], abs=0.002)

    pixmap = pymupdf.Pixmap(str(rendered.png_path))  # type: ignore[no-untyped-call]
    dark_samples = 0
    for y in range(py0, py1, 4):
        for x in range(px0, px1, 4):
            pixel = pixmap.pixel(x, y)  # type: ignore[no-untyped-call]
            if min(pixel[0], pixel[1], pixel[2]) < 128:
                dark_samples += 1
    assert dark_samples > 0
