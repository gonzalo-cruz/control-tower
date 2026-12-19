"""E2E contract tests for the forensic PDF RAG pipeline (F2-01, D3, D18)."""

from __future__ import annotations

import os
import re
import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import psycopg
import pymupdf
import pytest
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import Paragraph, SimpleDocTemplate

from control_tower.db.postgres import apply_migrations, connect
from control_tower.rag.embeddings import EMBEDDING_DIM, embed_text
from control_tower.rag.ingest_pdfs import (
    IngestReport,
    PdfChunkingError,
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

_STOPWORDS = frozenset(
    {
        "the",
        "a",
        "an",
        "and",
        "or",
        "of",
        "to",
        "in",
        "on",
        "for",
        "with",
        "from",
        "by",
        "at",
        "as",
        "is",
        "are",
        "be",
        "been",
        "being",
        "it",
        "its",
        "this",
        "that",
        "those",
        "these",
        "any",
        "all",
        "each",
        "every",
        "per",
        "no",
        "not",
        "must",
        "may",
        "can",
        "shall",
        "will",
        "under",
        "after",
        "before",
        "within",
        "during",
        "when",
        "while",
        "once",
        "into",
        "onto",
        "through",
        "across",
        "about",
        "against",
        "between",
        "both",
        "either",
        "neither",
        "more",
        "most",
        "less",
        "least",
        "very",
        "only",
        "also",
        "than",
        "then",
        "there",
        "here",
        "such",
        "own",
        "same",
        "so",
        "too",
        "just",
        "do",
        "does",
        "did",
        "done",
        "have",
        "has",
        "had",
        "having",
        "i",
        "you",
        "he",
        "she",
        "we",
        "they",
        "them",
        "their",
        "our",
        "your",
        "his",
        "her",
    }
)

# Independently written user-like paraphrases (not substrings or 8-word copies
# of indexed clauses); each maps to the clause a human would expect in top-5.
PARAPHRASE_QUERIES: tuple[tuple[str, str], ...] = (
    (
        "recurring hourly damages for overdue consignments at the Valencia "
        "factory under the base terms",
        "CTR-IBERPLAST-2026-MSA:p2:7.1",
    ),
    (
        "advance warning required a full day ahead of expected warehouse run-out",
        "CTR-IBERPLAST-2026-MSA:p2:7.3",
    ),
    (
        "inflated hourly damages plus hefty re-ignition payment after thirty-six "
        "hours without supply",
        "CTR-IBERPLAST-2026-ADD:p4:7.2",
    ),
    (
        "sensor records and checksum anchored to its origin and capture time",
        "CTR-IBERPLAST-2026-ADD:p5:11.2",
    ),
    (
        "stormy sea swell over three and a half metres persisting for half a "
        "dozen hours or fierce blasts permits emergency relief after prompt "
        "letter with checksum",
        "CTR-IBERPLAST-2026-ADD:p5:11.3",
    ),
    (
        "during confirmed emergency, late charges and re-ignition payment are "
        "paused for impacted consignments with nothing accumulating",
        "CTR-IBERPLAST-2026-ADD:p5:11.4",
    ),
    (
        "flammable solvent must never ride alongside edible resin in one lorry, "
        "train car or boat load and needs its own carrier",
        "CTR-ADR-ESG-CHARTER-2026:p3:3.1",
    ),
    (
        "hazmat paperwork listing chemical code, hazard tier, weight and urgent "
        "phone number",
        "CTR-ADR-ESG-CHARTER-2026:p3:3.2",
    ),
    (
        "train footprint derived from Spanish electricity emission factor while "
        "lorries rely on fuel coefficients; results stated as tonnes greenhouse "
        "gas per consignment",
        "CTR-ADR-ESG-CHARTER-2026:p4:4.1",
    ),
    (
        "carbon excess levy per unit of haul distance once consignment climate "
        "impact surpasses ceiling",
        "CTR-ADR-ESG-CHARTER-2026:p4:4.2",
    ),
    (
        "every actor has to archive measurements, shipping logs and fine "
        "arithmetic for half a decade so regulators can inspect them",
        "CTR-ADR-ESG-CHARTER-2026:p4:6.1",
    ),
    (
        "deal lists multiple resin families shipped to the Valencia compounding "
        "factory within promised transit durations",
        "CTR-IBERPLAST-2026-MSA:p1:2.1",
    ),
    (
        "Iberian jurisdiction clause chooses Spain's tribunal system in the "
        "capital while respecting compulsory European carriage protection "
        "statutes",
        "CTR-IBERPLAST-2026-MSA:p3:15.1",
    ),
    (
        "legally binding communications transmitted via verified digital post to "
        "official inboxes become operative the following working morning",
        "CTR-IBERPLAST-2026-MSA:p3:16.2",
    ),
    (
        "dock walkout triggers twenty-eight percent markup on every road and "
        "train shipment and blocks lots smaller than sixty tonnes without paid "
        "relief",
        "CTR-TRANSIBERIA:p2:3.4",
    ),
    (
        "provider can relax the sixty-tonne train threshold for forty-two "
        "hundred euros for each route every three days if spare rolling stock "
        "and accepted consignments exist",
        "CTR-TRANSIBERIA:p3:4.1",
    ),
    (
        "transporting dangerous chemicals costs an extra fifty-five euros a "
        "tonne for isolation and bans sharing space with edible goods",
        "CTR-TRANSIBERIA:p3:5.1",
    ),
    (
        "haulier responsibility for ruined freight limited to about eight point "
        "three three special drawing rights a kilo except deliberate bad faith",
        "CTR-TRANSIBERIA:p3:6.1",
    ),
    (
        "ordinary lorry trips cost thirty-five euros a tonne to handle and "
        "ordinary train trips eighteen euros a tonne prior to modal add-ons",
        "CTR-TRANSIBERIA:p1:2.2",
    ),
    (
        "each week's haulage energy adjustment comes from the government's "
        "regional oil benchmark and is spread evenly over every lorry route",
        "CTR-TRANSIBERIA:p2:3.1",
    ),
    (
        "dock stoppage at either Catalan or Murcian terminal lets hauler add "
        "emergency markup on every impacted lane",
        "CTR-TRANSIBERIA:p2:3.2",
    ),
    (
        "train runs arranged in blocks of six hours pending rolling-stock supply "
        "and the batch-size rule",
        "CTR-TRANSIBERIA:p2:3.3",
    ),
    (
        "ordinary haulage pricing is expressed per unit distance covering "
        "typical cargo handling, paperwork and regular fuel changes except when "
        "clause three emergency add-on is triggered",
        "CTR-TRANSIBERIA:p1:2.1",
    ),
    (
        "every distribution centre has to estimate remaining cover in six-hour "
        "blocks and raise alarm once expected shortfall drops under eighteen "
        "hours for premium-client goods",
        "CTR-ADR-ESG-CHARTER-2026:p2:2.2",
    ),
)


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


@pytest.fixture
def clean_rag_conn(db_url: str) -> Iterator[psycopg.Connection[Any]]:
    """Yield a connection with an empty ``rag.contract_chunks`` baseline.

    Rows committed by other suites or ad-hoc runs in the shared database are
    removed inside the test transaction, so teardown rollback restores them
    instead of mutating developer state.
    """
    conn = connect(db_url)
    try:
        conn.execute("DELETE FROM rag.contract_chunks")
        yield conn
    finally:
        conn.rollback()
        conn.close()


def _manifest(corpus_dir: Path) -> ContractManifest:
    path = corpus_dir / "contracts_manifest.json"
    return ContractManifest.model_validate_json(path.read_text(encoding="utf-8"))


def _tokens(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", text.lower())) - _STOPWORDS


def _write_numbered_pdf(path: Path, paragraphs: list[str]) -> None:
    doc = SimpleDocTemplate(
        str(path),
        pagesize=A4,
        leftMargin=72,
        rightMargin=72,
        topMargin=72,
        bottomMargin=72,
    )
    style = ParagraphStyle(
        "Body",
        fontName="Helvetica",
        fontSize=10,
        leading=14.5,
        spaceAfter=12,
    )
    doc.build([Paragraph(paragraph, style) for paragraph in paragraphs])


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
    clean_rag_conn: psycopg.Connection[Any],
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

    conn = clean_rag_conn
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

    pdf_paths = {entry.pdf_id: corpus_dir / entry.filename for entry in manifest.pdfs}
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


def test_hybrid_rrf_paraphrase_recall_at_5_and_trap_queries(
    corpus_dir: Path,
    db_url: str,
) -> None:
    records_by_id = {
        record.chunk_id: record for record in build_chunk_records(corpus_dir)
    }
    conn = connect(db_url)
    try:
        ingest_directory(corpus_dir, conn=conn)
        correct = 0
        overlap_ratios: list[float] = []
        for query, target_chunk in PARAPHRASE_QUERIES:
            query_tokens = _tokens(query)
            target_tokens = _tokens(records_by_id[target_chunk].content)
            overlap_ratios.append(
                len(query_tokens & target_tokens) / max(1, len(query_tokens))
            )
            result = hybrid_search(query, top_k=5, conn=conn)
            if target_chunk in {hit.chunk_id for hit in result.hits}:
                correct += 1

        recall_at_5 = correct / len(PARAPHRASE_QUERIES)
        assert recall_at_5 >= 0.95, f"Recall@5 dropped to {recall_at_5:.3f}"
        # Guard against self-retrieval: paraphrases must not copy the chunk.
        assert max(overlap_ratios) <= 0.25
        assert sum(overlap_ratios) / len(overlap_ratios) <= 0.10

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


def test_reingesting_single_pdf_subset_prunes_stale_pdf_chunks(
    corpus_dir: Path,
    db_url: str,
    tmp_path: Path,
) -> None:
    subset_dir = tmp_path / "subset"
    subset_dir.mkdir()
    charter_filename = "CTR-ADR-ESG-CHARTER-2026.pdf"
    shutil.copy2(corpus_dir / charter_filename, subset_dir / charter_filename)
    shutil.copy2(
        corpus_dir / "contracts_manifest.json",
        subset_dir / "contracts_manifest.json",
    )

    conn = connect(db_url)
    try:
        first = ingest_directory(corpus_dir, conn=conn)
        assert first.chunk_count == 40

        pruned = ingest_directory(subset_dir, conn=conn)
        assert pruned.pdf_ids == ("CTR-ADR-ESG-CHARTER-2026",)
        assert pruned.chunk_count == 10
        assert pruned.removed_stale_chunks == 30

        rows = conn.execute(
            "SELECT pdf_id FROM rag.contract_chunks ORDER BY chunk_id"
        ).fetchall()
        assert len(rows) == 10
        assert {str(row[0]) for row in rows} == {"CTR-ADR-ESG-CHARTER-2026"}
    finally:
        conn.rollback()
        conn.close()


def test_manifest_free_ingest_rejects_clause_spanning_page_break(
    tmp_path: Path,
) -> None:
    pdf_path = tmp_path / "CLIENT-X-SPLIT.pdf"
    long_body = " ".join(["prolonged contractual sentence"] * 500)
    _write_numbered_pdf(pdf_path, [f"1.1 Split Clause. {long_body}"])
    with pymupdf.open(pdf_path) as doc:  # type: ignore[no-untyped-call]
        assert doc.page_count >= 2

    with pytest.raises(PdfChunkingError, match="page break"):
        build_chunk_records(tmp_path)


def test_manifest_free_ingest_rejects_duplicate_clause_id(tmp_path: Path) -> None:
    pdf_path = tmp_path / "CLIENT-X-DUP.pdf"
    _write_numbered_pdf(
        pdf_path,
        [
            "1.1 First Heading. Short first clause body.",
            "1.1 Second Heading. Short second clause body.",
        ],
    )

    with pytest.raises(PdfChunkingError, match=r"duplicate clause_id 1\.1 on page 1"):
        build_chunk_records(tmp_path)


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

    rendered.png_path.write_bytes(b"corrupt-but-nonzero")
    healed = render_page(pdf_path, 4, cache_dir=cache_dir)
    assert healed.png_path == rendered.png_path
    assert healed.width_px == rendered.width_px
    assert healed.height_px == rendered.height_px
    healed_bytes = healed.png_path.read_bytes()
    assert healed_bytes.startswith(b"\x89PNG\r\n\x1a\n")
    assert len(healed_bytes) > 5_000
    assert healed_bytes == png_bytes

    rendered.png_path.write_bytes(b"")
    healed_empty = render_page(pdf_path, 4, cache_dir=cache_dir)
    assert healed_empty.png_path == rendered.png_path
    assert healed_empty.png_path.read_bytes() == png_bytes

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
