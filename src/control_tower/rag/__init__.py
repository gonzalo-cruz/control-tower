"""Forensic PDF RAG pipeline: ingest, embeddings, hybrid retrieval and rendering."""

from control_tower.rag.embeddings import (
    EMBEDDING_DIM,
    embed_query_literal,
    embed_text,
    embedding_literal,
)
from control_tower.rag.ingest_pdfs import (
    ChunkRecord,
    IngestReport,
    PdfChunkingError,
    build_chunk_records,
    ingest_directory,
)
from control_tower.rag.render_page import (
    DEFAULT_CACHE_DIR,
    DEFAULT_DPI,
    PageRenderError,
    RenderedPage,
    normalized_bbox_to_pixels,
    render_page,
    render_page_bytes,
    render_page_png,
)
from control_tower.rag.retriever import (
    RetrievalHit,
    RetrievalResult,
    hybrid_search,
)

__all__ = [
    "DEFAULT_CACHE_DIR",
    "DEFAULT_DPI",
    "EMBEDDING_DIM",
    "ChunkRecord",
    "IngestReport",
    "PageRenderError",
    "PdfChunkingError",
    "RenderedPage",
    "RetrievalHit",
    "RetrievalResult",
    "build_chunk_records",
    "embed_query_literal",
    "embed_text",
    "embedding_literal",
    "hybrid_search",
    "ingest_directory",
    "normalized_bbox_to_pixels",
    "render_page",
    "render_page_bytes",
    "render_page_png",
]
