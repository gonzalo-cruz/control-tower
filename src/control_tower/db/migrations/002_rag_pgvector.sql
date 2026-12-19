-- 002_rag_pgvector.sql
-- Forensic contract chunk store: normalized PyMuPDF bboxes, tsvector FTS
-- (GIN) and 384-d embeddings (pgvector HNSW cosine index).
-- Idempotent: safe to re-run against an existing database.

CREATE EXTENSION IF NOT EXISTS vector;

CREATE SCHEMA IF NOT EXISTS rag;

CREATE TABLE IF NOT EXISTS rag.contract_chunks (
    chunk_id TEXT PRIMARY KEY,
    pdf_id TEXT NOT NULL,
    doc_type TEXT NOT NULL
        CHECK (doc_type IN ('MSA', 'ADDENDUM', 'CARRIER_TARIFF', 'ADR_ESG_CHARTER')),
    entity_id TEXT NOT NULL,
    page_number INTEGER NOT NULL CHECK (page_number >= 1),
    clause_id TEXT NOT NULL,
    section_title TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL CHECK (length(btrim(content)) > 0),
    char_start INTEGER NOT NULL CHECK (char_start >= 0),
    char_end INTEGER NOT NULL CHECK (char_end >= char_start),
    bbox_json JSONB NOT NULL CONSTRAINT contract_chunks_bbox_valid CHECK (
        jsonb_typeof(bbox_json) = 'array'
        AND jsonb_array_length(bbox_json) = 4
        AND jsonb_typeof(bbox_json -> 0) = 'number'
        AND jsonb_typeof(bbox_json -> 1) = 'number'
        AND jsonb_typeof(bbox_json -> 2) = 'number'
        AND jsonb_typeof(bbox_json -> 3) = 'number'
        AND (bbox_json ->> 0)::double precision BETWEEN 0.0 AND 1.0
        AND (bbox_json ->> 1)::double precision BETWEEN 0.0 AND 1.0
        AND (bbox_json ->> 2)::double precision BETWEEN 0.0 AND 1.0
        AND (bbox_json ->> 3)::double precision BETWEEN 0.0 AND 1.0
        AND (bbox_json ->> 0)::double precision
            <= (bbox_json ->> 2)::double precision
        AND (bbox_json ->> 1)::double precision
            <= (bbox_json ->> 3)::double precision
    ),
    fts tsvector GENERATED ALWAYS AS (
        to_tsvector(
            'simple',
            coalesce(section_title, '') || ' ' || coalesce(content, '')
        )
    ) STORED,
    embedding vector(384),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS contract_chunks_fts_gin_idx
    ON rag.contract_chunks USING GIN (fts);

CREATE INDEX IF NOT EXISTS contract_chunks_embedding_hnsw_idx
    ON rag.contract_chunks USING hnsw (embedding vector_cosine_ops);

CREATE INDEX IF NOT EXISTS contract_chunks_pdf_page_idx
    ON rag.contract_chunks (pdf_id, page_number);

CREATE INDEX IF NOT EXISTS contract_chunks_entity_id_idx
    ON rag.contract_chunks (entity_id);
