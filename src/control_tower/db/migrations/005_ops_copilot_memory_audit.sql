-- 005_ops_copilot_memory_audit.sql
-- Ops Copilot pgvector memory (past incidents, accepted decisions, carrier
-- reliability), per-node replay/audit trail and Addendum Watcher proposals.
-- Idempotent: safe to re-run against an existing database.

CREATE EXTENSION IF NOT EXISTS vector;

CREATE SCHEMA IF NOT EXISTS memory;
CREATE SCHEMA IF NOT EXISTS ops;

CREATE TABLE IF NOT EXISTS memory.incidents (
    memory_id TEXT PRIMARY KEY,
    incident_id TEXT NOT NULL,
    scenario_code TEXT NOT NULL DEFAULT '',
    thread_id TEXT NOT NULL,
    branch_id TEXT NOT NULL,
    entity_id TEXT NOT NULL DEFAULT '',
    outcome TEXT NOT NULL,
    summary TEXT NOT NULL,
    payload_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    embedding vector(384) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS memory_incidents_embedding_hnsw_idx
    ON memory.incidents USING hnsw (embedding vector_cosine_ops);

CREATE INDEX IF NOT EXISTS memory_incidents_incident_idx
    ON memory.incidents (incident_id, created_at DESC);

CREATE TABLE IF NOT EXISTS memory.decisions (
    memory_id TEXT PRIMARY KEY,
    incident_id TEXT NOT NULL,
    thread_id TEXT NOT NULL,
    branch_id TEXT NOT NULL,
    decision TEXT NOT NULL CHECK (decision IN ('APPROVED', 'REJECTED')),
    actor TEXT NOT NULL,
    entity_id TEXT NOT NULL DEFAULT '',
    idempotency_key TEXT,
    summary TEXT NOT NULL,
    action_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    embedding vector(384) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS memory_decisions_embedding_hnsw_idx
    ON memory.decisions USING hnsw (embedding vector_cosine_ops);

CREATE INDEX IF NOT EXISTS memory_decisions_incident_idx
    ON memory.decisions (incident_id, created_at DESC);

CREATE TABLE IF NOT EXISTS memory.carrier_reliability (
    memory_id TEXT PRIMARY KEY,
    carrier_id TEXT NOT NULL,
    carrier_name TEXT NOT NULL DEFAULT '',
    mode TEXT NOT NULL DEFAULT 'ALL',
    incident_id TEXT NOT NULL DEFAULT '',
    entity_id TEXT NOT NULL DEFAULT '',
    total_shipments INTEGER NOT NULL CHECK (total_shipments >= 0),
    on_time_shipments INTEGER NOT NULL CHECK (on_time_shipments >= 0),
    delayed_shipments INTEGER NOT NULL CHECK (delayed_shipments >= 0),
    disrupted_shipments INTEGER NOT NULL CHECK (disrupted_shipments >= 0),
    reliability_score DOUBLE PRECISION NOT NULL
        CHECK (reliability_score >= 0.0 AND reliability_score <= 1.0),
    summary TEXT NOT NULL,
    details_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    embedding vector(384) NOT NULL,
    observed_at TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS memory_carrier_embedding_hnsw_idx
    ON memory.carrier_reliability USING hnsw (embedding vector_cosine_ops);

CREATE INDEX IF NOT EXISTS memory_carrier_id_idx
    ON memory.carrier_reliability (carrier_id, observed_at DESC);

CREATE TABLE IF NOT EXISTS audit.node_runs (
    run_id TEXT PRIMARY KEY,
    incident_id TEXT NOT NULL,
    thread_id TEXT NOT NULL,
    branch_id TEXT NOT NULL,
    node_name TEXT NOT NULL,
    status TEXT NOT NULL
        CHECK (status IN ('completed', 'skipped', 'interrupted', 'failed')),
    input_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    output_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    input_sha256 CHAR(64) NOT NULL CHECK (input_sha256 ~ '^[0-9a-f]{64}$'),
    output_sha256 CHAR(64) NOT NULL CHECK (output_sha256 ~ '^[0-9a-f]{64}$'),
    prompt_hash CHAR(64) NOT NULL CHECK (prompt_hash ~ '^[0-9a-f]{64}$'),
    cost_eur DOUBLE PRECISION NOT NULL DEFAULT 0.0 CHECK (cost_eur >= 0.0),
    latency_ms DOUBLE PRECISION NOT NULL DEFAULT 0.0 CHECK (latency_ms >= 0.0),
    llm_calls INTEGER NOT NULL DEFAULT 0 CHECK (llm_calls >= 0),
    cache_hits INTEGER NOT NULL DEFAULT 0 CHECK (cache_hits >= 0),
    fallback_used BOOLEAN NOT NULL DEFAULT false,
    role TEXT NOT NULL DEFAULT '',
    subgraph TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'live',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS audit_node_runs_incident_idx
    ON audit.node_runs (incident_id, thread_id, branch_id, created_at);

CREATE INDEX IF NOT EXISTS audit_node_runs_thread_idx
    ON audit.node_runs (thread_id, branch_id, created_at);

CREATE TABLE IF NOT EXISTS ops.addendum_proposals (
    proposal_id TEXT PRIMARY KEY,
    source_filename TEXT NOT NULL,
    source_sha256 CHAR(64) NOT NULL CHECK (source_sha256 ~ '^[0-9a-f]{64}$'),
    pdf_id TEXT NOT NULL DEFAULT '',
    entity_id TEXT NOT NULL DEFAULT '',
    entity_name TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'approved', 'rejected')),
    proposed_diff_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    diff_sha256 CHAR(64) NOT NULL CHECK (diff_sha256 ~ '^[0-9a-f]{64}$'),
    current_erp_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    proposed_erp_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    citations_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    scan_action TEXT NOT NULL DEFAULT 'new'
        CHECK (scan_action IN ('new', 'modified')),
    actor TEXT,
    reason TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    decided_at TIMESTAMPTZ,
    applied_at TIMESTAMPTZ,
    CONSTRAINT addendum_proposals_source_unique
        UNIQUE (source_filename, source_sha256, entity_id)
);

CREATE INDEX IF NOT EXISTS ops_addendum_proposals_status_idx
    ON ops.addendum_proposals (status, created_at DESC);
