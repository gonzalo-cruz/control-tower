"""Hybrid forensic RAG retriever over ``rag.contract_chunks`` (D3, D18).

Combines PostgreSQL full-text BM25 ranking (``tsvector`` + GIN) with
``pgvector`` cosine similarity over deterministic 384-d embeddings, fused with
Reciprocal Rank Fusion (RRF, ``k = 60``). Every hit retains its normalized
PyMuPDF bbox so callers can emit verbatim, bbox-grounded citations.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Final, Literal

import psycopg
from pydantic import BaseModel, ConfigDict, Field

from control_tower.db.postgres import connect
from control_tower.rag.embeddings import (
    embed_text,
    embedding_literal,
    expand_domain_query,
)
from control_tower.synthetic.pdf_factory import ClauseCitation

logger = logging.getLogger(__name__)

DocType = Literal["MSA", "ADDENDUM", "CARRIER_TARIFF", "ADR_ESG_CHARTER"]
BBox = tuple[float, float, float, float]

DEFAULT_RRF_K: Final[int] = 60
DEFAULT_CANDIDATE_LIMIT: Final[int] = 50

_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)

_COLUMNS: Final[str] = (
    "chunk_id, pdf_id, doc_type, entity_id, page_number, clause_id, "
    "section_title, content, char_start, char_end, bbox_json"
)


class RetrievalHit(BaseModel):
    """One fused retrieval hit with full chunk metadata and bbox citation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    chunk_id: str
    pdf_id: str
    doc_type: DocType
    entity_id: str
    page_number: int = Field(ge=1)
    clause_id: str
    section_title: str
    content: str
    char_start: int = Field(ge=0)
    char_end: int = Field(ge=0)
    bbox_json: BBox
    bm25_rank: int | None = Field(default=None, ge=1)
    bm25_score: float | None = None
    vector_rank: int | None = Field(default=None, ge=1)
    vector_score: float | None = None
    rrf_score: float

    @property
    def citation(self) -> ClauseCitation:
        """Return the bbox-grounded verbatim citation for this chunk."""
        return ClauseCitation(
            pdf_id=self.pdf_id,
            doc_type=self.doc_type,
            entity_id=self.entity_id,
            clause_id=self.clause_id,
            page_number=self.page_number,
            bbox_json=self.bbox_json,
            verbatim_quote=self.content,
        )


class RetrievalResult(BaseModel):
    """Result envelope for a hybrid search query."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    query: str
    hits: tuple[RetrievalHit, ...]
    bm25_candidate_count: int = Field(ge=0)
    vector_candidate_count: int = Field(ge=0)


@dataclass(frozen=True, slots=True)
class _ChunkRow:
    chunk_id: str
    pdf_id: str
    doc_type: DocType
    entity_id: str
    page_number: int
    clause_id: str
    section_title: str
    content: str
    char_start: int
    char_end: int
    bbox_json: BBox


def _row_to_chunk(row: tuple[Any, ...]) -> _ChunkRow:
    raw_bbox = row[10]
    if not isinstance(raw_bbox, list | tuple) or len(raw_bbox) != 4:
        raise ValueError(f"Invalid bbox_json stored for chunk {row[0]!r}")
    bbox: BBox = (
        float(raw_bbox[0]),
        float(raw_bbox[1]),
        float(raw_bbox[2]),
        float(raw_bbox[3]),
    )
    return _ChunkRow(
        chunk_id=str(row[0]),
        pdf_id=str(row[1]),
        doc_type=row[2],
        entity_id=str(row[3]),
        page_number=int(row[4]),
        clause_id=str(row[5]),
        section_title=str(row[6]),
        content=str(row[7]),
        char_start=int(row[8]),
        char_end=int(row[9]),
        bbox_json=bbox,
    )


def _build_filter_clause(
    doc_types: Sequence[DocType] | None,
    entity_ids: Sequence[str] | None,
    params: list[Any],
) -> str:
    clauses: list[str] = []
    if doc_types:
        params.append(list(doc_types))
        clauses.append("doc_type = ANY(%s::text[])")
    if entity_ids:
        params.append(list(entity_ids))
        clauses.append("entity_id = ANY(%s::text[])")
    return "".join(f" AND {clause}" for clause in clauses)


def _tsquery_text(query: str) -> str:
    tokens = list(dict.fromkeys(_TOKEN_RE.findall(query.lower())))
    return " | ".join(tokens)


def _bm25_search(
    conn: psycopg.Connection[Any],
    query: str,
    *,
    candidate_limit: int,
    doc_types: Sequence[DocType] | None,
    entity_ids: Sequence[str] | None,
) -> list[tuple[_ChunkRow, float]]:
    tsquery = _tsquery_text(expand_domain_query(query))
    if not tsquery:
        return []
    filter_params: list[Any] = []
    filters = _build_filter_clause(doc_types, entity_ids, filter_params)
    sql = (
        f"SELECT {_COLUMNS}, "  # noqa: S608 - static columns/filter whitelist
        "ts_rank_cd(fts, to_tsquery('simple', %s))::float8 AS score "
        "FROM rag.contract_chunks "
        f"WHERE fts @@ to_tsquery('simple', %s){filters} "
        "ORDER BY score DESC, chunk_id ASC "
        "LIMIT %s"
    )
    rows = conn.execute(
        sql, [tsquery, tsquery, *filter_params, candidate_limit]
    ).fetchall()
    return [(_row_to_chunk(tuple(row)), float(row[11])) for row in rows]


def _vector_search(
    conn: psycopg.Connection[Any],
    query: str,
    *,
    candidate_limit: int,
    doc_types: Sequence[DocType] | None,
    entity_ids: Sequence[str] | None,
) -> list[tuple[_ChunkRow, float]]:
    if not _TOKEN_RE.findall(query):
        return []
    literal = embedding_literal(embed_text(expand_domain_query(query)))
    filter_params: list[Any] = []
    filters = _build_filter_clause(doc_types, entity_ids, filter_params)
    sql = (
        f"SELECT {_COLUMNS}, "  # noqa: S608 - static columns/filter whitelist
        "(1.0 - (embedding <=> %s::vector))::float8 AS similarity "
        "FROM rag.contract_chunks "
        f"WHERE embedding IS NOT NULL{filters} "
        "ORDER BY embedding <=> %s::vector ASC, chunk_id ASC "
        "LIMIT %s"
    )
    rows = conn.execute(
        sql, [literal, *filter_params, literal, candidate_limit]
    ).fetchall()
    return [(_row_to_chunk(tuple(row)), float(row[11])) for row in rows]


def _fuse(
    query: str,
    bm25_hits: list[tuple[_ChunkRow, float]],
    vector_hits: list[tuple[_ChunkRow, float]],
    *,
    top_k: int,
    rrf_k: int,
) -> RetrievalResult:
    rows: dict[str, _ChunkRow] = {}
    bm25_rank: dict[str, int] = {}
    bm25_score: dict[str, float] = {}
    vector_rank: dict[str, int] = {}
    vector_score: dict[str, float] = {}

    for rank, (chunk, score) in enumerate(bm25_hits, start=1):
        rows.setdefault(chunk.chunk_id, chunk)
        bm25_rank[chunk.chunk_id] = rank
        bm25_score[chunk.chunk_id] = score
    for rank, (chunk, score) in enumerate(vector_hits, start=1):
        rows.setdefault(chunk.chunk_id, chunk)
        vector_rank[chunk.chunk_id] = rank
        vector_score[chunk.chunk_id] = score

    fused: list[RetrievalHit] = []
    for chunk_id, chunk in rows.items():
        score = 0.0
        if chunk_id in bm25_rank:
            score += 1.0 / (rrf_k + bm25_rank[chunk_id])
        if chunk_id in vector_rank:
            score += 1.0 / (rrf_k + vector_rank[chunk_id])
        fused.append(
            RetrievalHit(
                chunk_id=chunk.chunk_id,
                pdf_id=chunk.pdf_id,
                doc_type=chunk.doc_type,
                entity_id=chunk.entity_id,
                page_number=chunk.page_number,
                clause_id=chunk.clause_id,
                section_title=chunk.section_title,
                content=chunk.content,
                char_start=chunk.char_start,
                char_end=chunk.char_end,
                bbox_json=chunk.bbox_json,
                bm25_rank=bm25_rank.get(chunk_id),
                bm25_score=bm25_score.get(chunk_id),
                vector_rank=vector_rank.get(chunk_id),
                vector_score=vector_score.get(chunk_id),
                rrf_score=score,
            )
        )
    fused.sort(
        key=lambda hit: (
            -hit.rrf_score,
            hit.bm25_rank if hit.bm25_rank is not None else 10**9,
            hit.vector_rank if hit.vector_rank is not None else 10**9,
            hit.chunk_id,
        )
    )
    return RetrievalResult(
        query=query,
        hits=tuple(fused[:top_k]),
        bm25_candidate_count=len(bm25_hits),
        vector_candidate_count=len(vector_hits),
    )


def hybrid_search(
    query: str,
    *,
    top_k: int = 5,
    rrf_k: int = DEFAULT_RRF_K,
    candidate_limit: int = DEFAULT_CANDIDATE_LIMIT,
    doc_types: Sequence[DocType] | None = None,
    entity_ids: Sequence[str] | None = None,
    conn: psycopg.Connection[Any] | None = None,
    database_url: str | None = None,
) -> RetrievalResult:
    """Run hybrid BM25 + pgvector cosine retrieval fused with RRF.

    Args:
        query: Natural-language or keyword query.
        top_k: Number of fused hits to return.
        rrf_k: Reciprocal Rank Fusion smoothing constant.
        candidate_limit: Per-modality candidate list size before fusion.
        doc_types: Optional document-type filter list.
        entity_ids: Optional entity-id filter list.
        conn: Existing PostgreSQL connection; caller owns the transaction.
        database_url: Optional PostgreSQL URL override.

    Returns:
        Retrieval result with fused, deterministically ordered hits.

    Raises:
        ValueError: If ``top_k``, ``rrf_k`` or ``candidate_limit`` is invalid.
    """
    if top_k < 1:
        raise ValueError(f"top_k must be >= 1, got {top_k}")
    if rrf_k < 0:
        raise ValueError(f"rrf_k must be >= 0, got {rrf_k}")
    if candidate_limit < top_k:
        raise ValueError(
            f"candidate_limit ({candidate_limit}) must be >= top_k ({top_k})"
        )
    if not query.strip():
        return RetrievalResult(
            query=query,
            hits=(),
            bm25_candidate_count=0,
            vector_candidate_count=0,
        )

    if conn is not None:
        bm25_hits = _bm25_search(
            conn,
            query,
            candidate_limit=candidate_limit,
            doc_types=doc_types,
            entity_ids=entity_ids,
        )
        vector_hits = _vector_search(
            conn,
            query,
            candidate_limit=candidate_limit,
            doc_types=doc_types,
            entity_ids=entity_ids,
        )
        return _fuse(query, bm25_hits, vector_hits, top_k=top_k, rrf_k=rrf_k)

    with connect(database_url) as own_conn:
        bm25_hits = _bm25_search(
            own_conn,
            query,
            candidate_limit=candidate_limit,
            doc_types=doc_types,
            entity_ids=entity_ids,
        )
        vector_hits = _vector_search(
            own_conn,
            query,
            candidate_limit=candidate_limit,
            doc_types=doc_types,
            entity_ids=entity_ids,
        )
    return _fuse(query, bm25_hits, vector_hits, top_k=top_k, rrf_k=rrf_k)
