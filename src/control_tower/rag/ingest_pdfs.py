"""Forensic PDF ingestion into ``rag.contract_chunks`` with normalized bboxes.

Clauses are extracted directly from the rendered pages with PyMuPDF line
geometry: each numbered clause becomes one chunk whose ``bbox_json`` is the
normalized ``[x0, y0, x1, y1]`` union of its rendered lines, and every chunk is
re-verified by clipping the page with that rectangle and confirming the
extracted text matches the clause verbatim (D3, D18).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Literal

import psycopg
import pymupdf
from pydantic import BaseModel, ConfigDict, Field, model_validator

from control_tower.db.postgres import apply_migrations, connect
from control_tower.rag.embeddings import EMBEDDING_DIM, embed_text, embedding_literal
from control_tower.synthetic.pdf_factory import (
    MANIFEST_FILENAME,
    ClauseManifestEntry,
    ContractManifest,
    ContractManifestEntry,
    normalize_ws,
)

logger = logging.getLogger(__name__)

DocType = Literal["MSA", "ADDENDUM", "CARRIER_TARIFF", "ADR_ESG_CHARTER"]
BBox = tuple[float, float, float, float]

_CLAUSE_START_RE: Final[re.Pattern[str]] = re.compile(r"^(\d+(?:\.\d+)+)\s+(?=\S)")
_SECTION_TITLE_RE: Final[re.Pattern[str]] = re.compile(r"^\d+(?:\.\d+)+\s+(.+?)\.\s")
_CHROME_TOP_FRACTION: Final[float] = 0.055
_CHROME_BOTTOM_FRACTION: Final[float] = 0.945
_CLIP_PADDING_PT: Final[float] = 0.75
_PARAGRAPH_GAP_PT: Final[float] = 4.0

_INSERT_SQL: Final[str] = """
INSERT INTO rag.contract_chunks (
    chunk_id, pdf_id, doc_type, entity_id, page_number, clause_id,
    section_title, content, char_start, char_end, bbox_json, embedding
) VALUES (
    %s, %s, %s, %s, %s, %s,
    %s, %s, %s, %s, %s::jsonb, %s::vector
)
ON CONFLICT (chunk_id) DO UPDATE SET
    pdf_id = EXCLUDED.pdf_id,
    doc_type = EXCLUDED.doc_type,
    entity_id = EXCLUDED.entity_id,
    page_number = EXCLUDED.page_number,
    clause_id = EXCLUDED.clause_id,
    section_title = EXCLUDED.section_title,
    content = EXCLUDED.content,
    char_start = EXCLUDED.char_start,
    char_end = EXCLUDED.char_end,
    bbox_json = EXCLUDED.bbox_json,
    embedding = EXCLUDED.embedding,
    created_at = now()
"""


class PdfChunkingError(RuntimeError):
    """Raised when a PDF clause cannot be anchored to verified geometry."""


class ChunkRecord(BaseModel):
    """One verified contract clause ready for ``rag.contract_chunks``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    chunk_id: str = Field(min_length=1)
    pdf_id: str = Field(min_length=1)
    doc_type: DocType
    entity_id: str = Field(min_length=1)
    page_number: int = Field(ge=1)
    clause_id: str = Field(pattern=r"^\d+(?:\.\d+)+$")
    section_title: str
    content: str = Field(min_length=1)
    char_start: int = Field(ge=0)
    char_end: int = Field(ge=0)
    bbox_json: BBox
    embedding: tuple[float, ...] = Field(repr=False)

    @model_validator(mode="after")
    def _validate_anchor(self) -> ChunkRecord:
        x0, y0, x1, y1 = self.bbox_json
        if not all(0.0 <= value <= 1.0 for value in self.bbox_json):
            raise ValueError(f"{self.chunk_id}: bbox outside [0, 1]")
        if x0 >= x1 or y0 >= y1:
            raise ValueError(f"{self.chunk_id}: bbox has non-positive area")
        if self.char_end <= self.char_start:
            raise ValueError(f"{self.chunk_id}: empty character span")
        if len(self.embedding) != EMBEDDING_DIM:
            raise ValueError(
                f"{self.chunk_id}: expected {EMBEDDING_DIM}-d embedding, "
                f"got {len(self.embedding)}"
            )
        return self


class IngestReport(BaseModel):
    """Summary of one idempotent contract PDF ingestion run."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    pdf_count: int = Field(ge=0)
    chunk_count: int = Field(ge=0)
    chunk_ids: tuple[str, ...]
    pdf_ids: tuple[str, ...]
    removed_stale_chunks: int = Field(ge=0)


@dataclass(frozen=True, slots=True)
class _PdfLine:
    text: str
    bbox: tuple[float, float, float, float]


@dataclass(frozen=True, slots=True)
class _ExtractedClause:
    clause_id: str
    section_title: str
    content: str
    char_start: int
    char_end: int
    bbox_json: BBox


def _extract_page_lines(page: Any) -> list[_PdfLine]:
    height = float(page.rect.height)
    page_dict: dict[str, Any] = page.get_text("dict")
    lines: list[_PdfLine] = []
    for block in page_dict.get("blocks", []):
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            raw_text = "".join(
                str(span.get("text", "")) for span in line.get("spans", [])
            )
            text = normalize_ws(raw_text)
            if not text:
                continue
            coords = tuple(float(value) for value in line.get("bbox", ()))
            if len(coords) != 4:
                continue
            bbox = (coords[0], coords[1], coords[2], coords[3])
            if bbox[1] < height * _CHROME_TOP_FRACTION:
                continue
            if bbox[3] > height * _CHROME_BOTTOM_FRACTION:
                continue
            lines.append(_PdfLine(text=text, bbox=bbox))
    return lines


def _union_bbox(lines: list[_PdfLine]) -> tuple[float, float, float, float]:
    return (
        min(line.bbox[0] for line in lines),
        min(line.bbox[1] for line in lines),
        max(line.bbox[2] for line in lines),
        max(line.bbox[3] for line in lines),
    )


def _clip_rect(
    bbox_json: BBox,
    page_width: float,
    page_height: float,
) -> pymupdf.Rect:
    x0, y0, x1, y1 = bbox_json
    return pymupdf.Rect(  # type: ignore[no-untyped-call]
        max(0.0, x0 * page_width - _CLIP_PADDING_PT),
        max(0.0, y0 * page_height - _CLIP_PADDING_PT),
        min(page_width, x1 * page_width + _CLIP_PADDING_PT),
        min(page_height, y1 * page_height + _CLIP_PADDING_PT),
    )


def _verify_clip_text(
    page: Any,
    clause_id: str,
    content: str,
    bbox_json: BBox,
) -> None:
    clip = _clip_rect(bbox_json, float(page.rect.width), float(page.rect.height))
    extracted = normalize_ws(page.get_text("text", clip=clip, sort=True))
    if extracted != content:
        raise PdfChunkingError(
            f"Clause {clause_id} bbox clip text mismatch: expected {content!r}, "
            f"got {extracted!r}"
        )


def _extract_page_clauses(page: Any, page_number: int) -> list[_ExtractedClause]:
    lines = _extract_page_lines(page)
    raw_groups: list[tuple[str, list[_PdfLine]]] = []
    current_id: str | None = None
    current_lines: list[_PdfLine] = []

    def flush() -> None:
        if current_id is not None and current_lines:
            raw_groups.append((current_id, list(current_lines)))

    for index, line in enumerate(lines):
        match = _CLAUSE_START_RE.match(line.text)
        starts_new_block = index == 0 or (
            line.bbox[1] - lines[index - 1].bbox[3] > _PARAGRAPH_GAP_PT
        )
        if match and starts_new_block:
            flush()
            current_id = match.group(1)
            current_lines = [line]
        elif current_id is not None:
            current_lines.append(line)
    flush()

    page_text_norm = normalize_ws(page.get_text("text"))
    page_width = float(page.rect.width)
    page_height = float(page.rect.height)
    clauses: list[_ExtractedClause] = []
    for clause_id, group_lines in raw_groups:
        content = normalize_ws(" ".join(line.text for line in group_lines))
        char_start = page_text_norm.find(content)
        if char_start < 0:
            raise PdfChunkingError(
                f"Page {page_number} clause {clause_id} text not found in "
                "normalized page text"
            )
        char_end = char_start + len(content)
        if page_text_norm[char_start:char_end] != content:
            raise PdfChunkingError(
                f"Page {page_number} clause {clause_id} character span mismatch"
            )
        raw_bbox = _union_bbox(group_lines)
        bbox_json: BBox = (
            round(raw_bbox[0] / page_width, 6),
            round(raw_bbox[1] / page_height, 6),
            round(raw_bbox[2] / page_width, 6),
            round(raw_bbox[3] / page_height, 6),
        )
        x0, y0, x1, y1 = bbox_json
        if not (0.0 <= x0 < x1 <= 1.0 and 0.0 <= y0 < y1 <= 1.0):
            raise PdfChunkingError(
                f"Page {page_number} clause {clause_id} bbox out of bounds: {bbox_json}"
            )
        _verify_clip_text(page, clause_id, content, bbox_json)
        title_match = _SECTION_TITLE_RE.match(content)
        section_title = title_match.group(1) if title_match else ""
        clauses.append(
            _ExtractedClause(
                clause_id=clause_id,
                section_title=section_title,
                content=content,
                char_start=char_start,
                char_end=char_end,
                bbox_json=bbox_json,
            )
        )
    return clauses


def _load_manifest(
    pdf_dir: Path,
    manifest_path: Path | None,
) -> ContractManifest | None:
    path = manifest_path or (pdf_dir / MANIFEST_FILENAME)
    if not path.is_file():
        if manifest_path is not None:
            raise FileNotFoundError(f"Contract manifest not found: {path}")
        return None
    return ContractManifest.model_validate_json(path.read_text(encoding="utf-8"))


def _infer_doc_type(pdf_path: Path) -> DocType:
    upper = pdf_path.stem.upper()
    if "ADD" in upper:
        return "ADDENDUM"
    if "TARIFF" in upper or "TRANSIBERIA" in upper:
        return "CARRIER_TARIFF"
    if "ADR" in upper or "ESG" in upper or "CHARTER" in upper:
        return "ADR_ESG_CHARTER"
    return "MSA"


def _manifest_clause_map(
    entry: ContractManifestEntry,
) -> dict[tuple[int, str], ClauseManifestEntry]:
    return {
        (int(clause.page_number), str(clause.clause_id)): clause
        for clause in entry.clauses
    }


def _records_for_pdf(
    pdf_path: Path,
    manifest_map: dict[str, ContractManifestEntry],
) -> list[ChunkRecord]:
    manifest_entry = manifest_map.get(pdf_path.name)
    if manifest_entry is not None:
        pdf_sha256 = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
        if pdf_sha256 != manifest_entry.sha256:
            raise PdfChunkingError(
                f"{pdf_path.name}: SHA-256 mismatch with contracts manifest"
            )
        pdf_id = str(manifest_entry.pdf_id)
        doc_type: DocType = manifest_entry.doc_type
        entity_id = str(manifest_entry.entity_id)
        clause_lookup = _manifest_clause_map(manifest_entry)
    else:
        pdf_id = pdf_path.stem
        doc_type = _infer_doc_type(pdf_path)
        entity_id = "UNKNOWN"
        clause_lookup = {}

    records: list[ChunkRecord] = []
    found_clause_ids: set[str] = set()
    with pymupdf.open(pdf_path) as doc:  # type: ignore[no-untyped-call]
        for page_index in range(doc.page_count):
            page = doc[page_index]
            page_number = page_index + 1
            for extracted in _extract_page_clauses(page, page_number):
                manifest_clause = clause_lookup.get((page_number, extracted.clause_id))
                if clause_lookup and manifest_clause is None:
                    raise PdfChunkingError(
                        f"{pdf_path.name}: clause {extracted.clause_id} on page "
                        f"{page_number} not present in manifest"
                    )
                if manifest_clause is not None:
                    expected_content = normalize_ws(str(manifest_clause.verbatim_quote))
                    if extracted.content != expected_content:
                        raise PdfChunkingError(
                            f"{pdf_path.name}: clause {extracted.clause_id} "
                            "text differs from manifest quote"
                        )
                    section_title = str(manifest_clause.section_title)
                else:
                    section_title = extracted.section_title
                found_clause_ids.add(extracted.clause_id)
                chunk_id = f"{pdf_id}:p{page_number}:{extracted.clause_id}"
                records.append(
                    ChunkRecord(
                        chunk_id=chunk_id,
                        pdf_id=pdf_id,
                        doc_type=doc_type,
                        entity_id=entity_id,
                        page_number=page_number,
                        clause_id=extracted.clause_id,
                        section_title=section_title,
                        content=extracted.content,
                        char_start=extracted.char_start,
                        char_end=extracted.char_end,
                        bbox_json=extracted.bbox_json,
                        embedding=embed_text(f"{section_title} {extracted.content}"),
                    )
                )
    if clause_lookup:
        expected_ids = {clause_id for _, clause_id in clause_lookup}
        missing = sorted(expected_ids - found_clause_ids)
        if missing:
            raise PdfChunkingError(
                f"{pdf_path.name}: manifest clauses not extracted: {missing}"
            )
    return records


def build_chunk_records(
    pdf_dir: Path,
    *,
    manifest_path: Path | None = None,
) -> tuple[ChunkRecord, ...]:
    """Extract and verify all clause chunks from PDFs in ``pdf_dir``.

    Args:
        pdf_dir: Directory containing contract PDFs.
        manifest_path: Optional path to ``contracts_manifest.json``; defaults
            to ``pdf_dir / "contracts_manifest.json"`` when present.

    Returns:
        Deterministically ordered verified chunk records with embeddings.

    Raises:
        PdfChunkingError: If any clause lacks verified text/bbox geometry.
        ValueError: If the directory has no PDFs or duplicate chunk IDs.
    """
    pdf_paths = sorted(pdf_dir.glob("*.pdf"))
    if not pdf_paths:
        raise ValueError(f"No PDF files found in {pdf_dir}")

    manifest = _load_manifest(pdf_dir, manifest_path)
    # Keyed by filename for lookup against PDFs on disk.
    by_filename: dict[str, ContractManifestEntry] = {}
    if manifest is not None:
        by_filename = {entry.filename: entry for entry in manifest.pdfs}

    records: list[ChunkRecord] = []
    for pdf_path in pdf_paths:
        records.extend(_records_for_pdf(pdf_path, by_filename))

    records.sort(
        key=lambda record: (record.pdf_id, record.page_number, record.char_start)
    )
    chunk_ids = [record.chunk_id for record in records]
    if len(chunk_ids) != len(set(chunk_ids)):
        raise ValueError("Duplicate chunk_id produced during PDF ingestion")
    if not records:
        raise PdfChunkingError(f"No contract clauses extracted from {pdf_dir}")
    return tuple(records)


def _write_chunks(
    conn: psycopg.Connection[Any],
    records: tuple[ChunkRecord, ...],
) -> IngestReport:
    ids_by_pdf: dict[str, list[str]] = {}
    for record in records:
        ids_by_pdf.setdefault(record.pdf_id, []).append(record.chunk_id)

    removed = 0
    with conn.cursor() as cursor:
        for pdf_id, chunk_ids in sorted(ids_by_pdf.items()):
            cursor.execute(
                "DELETE FROM rag.contract_chunks "
                "WHERE pdf_id = %s AND NOT (chunk_id = ANY(%s::text[]))",
                (pdf_id, chunk_ids),
            )
            removed += max(cursor.rowcount, 0)
        cursor.executemany(
            _INSERT_SQL,
            [
                (
                    record.chunk_id,
                    record.pdf_id,
                    record.doc_type,
                    record.entity_id,
                    record.page_number,
                    record.clause_id,
                    record.section_title,
                    record.content,
                    record.char_start,
                    record.char_end,
                    json.dumps(list(record.bbox_json)),
                    embedding_literal(record.embedding),
                )
                for record in records
            ],
        )
    return IngestReport(
        pdf_count=len(ids_by_pdf),
        chunk_count=len(records),
        chunk_ids=tuple(record.chunk_id for record in records),
        pdf_ids=tuple(sorted(ids_by_pdf)),
        removed_stale_chunks=removed,
    )


def ingest_directory(
    pdf_dir: Path,
    *,
    manifest_path: Path | None = None,
    conn: psycopg.Connection[Any] | None = None,
    database_url: str | None = None,
) -> IngestReport:
    """Extract, verify and upsert all contract PDF chunks into PostgreSQL.

    When ``conn`` is supplied the caller owns the transaction; otherwise the
    function opens its own connection, applies migrations and commits.

    Args:
        pdf_dir: Directory containing contract PDFs.
        manifest_path: Optional explicit manifest path.
        conn: Existing PostgreSQL connection.
        database_url: Optional PostgreSQL URL override.

    Returns:
        Ingestion summary with indexed chunk IDs and stale row cleanup count.
    """
    records = build_chunk_records(pdf_dir, manifest_path=manifest_path)
    if conn is not None:
        return _write_chunks(conn, records)
    with connect(database_url) as own_conn:
        apply_migrations(own_conn)
        return _write_chunks(own_conn, records)


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint to index synthetic contract PDFs into ``rag``."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--pdf-dir",
        type=Path,
        default=Path("data/contracts"),
        help="Directory containing contract PDFs and contracts_manifest.json.",
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        default=None,
        help="Optional explicit path to contracts_manifest.json.",
    )
    parser.add_argument(
        "--database-url",
        default=None,
        help="Optional PostgreSQL URL override.",
    )
    args = parser.parse_args(argv)
    report = ingest_directory(
        args.pdf_dir,
        manifest_path=args.manifest,
        database_url=args.database_url,
    )
    logger.info(
        "Indexed %s chunks from %s PDFs into rag.contract_chunks (%s stale removed)",
        report.chunk_count,
        report.pdf_count,
        report.removed_stale_chunks,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
