-- 003_audit.sql
-- Append-only operational audit trail for agent events and HITL decisions.
-- Idempotent: safe to re-run against an existing database.

CREATE SCHEMA IF NOT EXISTS audit;

CREATE TABLE IF NOT EXISTS audit.events (
    event_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    incident_id TEXT,
    thread_id TEXT,
    branch_id TEXT,
    node_name TEXT,
    event_type TEXT NOT NULL,
    actor TEXT NOT NULL DEFAULT 'system',
    payload_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS audit_events_incident_idx
    ON audit.events (incident_id, created_at DESC);

CREATE TABLE IF NOT EXISTS audit.hitl_decisions (
    decision_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    incident_id TEXT NOT NULL,
    thread_id TEXT NOT NULL,
    branch_id TEXT NOT NULL,
    decision TEXT NOT NULL CHECK (decision IN ('APPROVED', 'REJECTED')),
    decided_by TEXT NOT NULL,
    idempotency_key TEXT,
    notes TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS audit_hitl_decisions_incident_idx
    ON audit.hitl_decisions (incident_id, created_at DESC);
