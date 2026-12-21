-- 004_watchdog.sql
-- Persistent proactive watchdog state: EWMA baselines, deduped/cooldown
-- queue and typed Recommendation Cards with traceable decisions.
-- Idempotent: safe to re-run against an existing database.

CREATE SCHEMA IF NOT EXISTS watchdog;

CREATE TABLE IF NOT EXISTS watchdog.ewma_state (
    source TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    metric TEXT NOT NULL,
    ewma_value DOUBLE PRECISION NOT NULL,
    sample_count INTEGER NOT NULL CHECK (sample_count >= 1),
    last_observed_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (source, entity_id, metric)
);

CREATE TABLE IF NOT EXISTS watchdog.queue_items (
    queue_id BIGSERIAL PRIMARY KEY,
    dedupe_key TEXT NOT NULL,
    source TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    metric TEXT NOT NULL,
    severity TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'recommended', 'approved', 'rejected', 'expired')),
    alert_json JSONB NOT NULL,
    alert_sha256 CHAR(64) NOT NULL
        CHECK (alert_sha256 ~ '^[0-9a-f]{64}$'),
    occurrences INTEGER NOT NULL DEFAULT 1 CHECK (occurrences >= 1),
    first_detected_at TIMESTAMPTZ NOT NULL,
    last_detected_at TIMESTAMPTZ NOT NULL,
    cooldown_until TIMESTAMPTZ NOT NULL,
    recommendation_id TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS watchdog_queue_items_dedupe_idx
    ON watchdog.queue_items (dedupe_key, queue_id DESC);

CREATE INDEX IF NOT EXISTS watchdog_queue_items_status_idx
    ON watchdog.queue_items (status, queue_id DESC);

CREATE TABLE IF NOT EXISTS watchdog.recommendations (
    recommendation_id TEXT PRIMARY KEY,
    queue_id BIGINT NOT NULL
        REFERENCES watchdog.queue_items (queue_id) ON DELETE CASCADE,
    dedupe_key TEXT NOT NULL,
    incident_id TEXT NOT NULL,
    thread_id TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'approved', 'rejected')),
    card_json JSONB NOT NULL,
    card_sha256 CHAR(64) NOT NULL
        CHECK (card_sha256 ~ '^[0-9a-f]{64}$'),
    actor TEXT,
    reason TEXT,
    branch_id TEXT,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    decided_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS watchdog_recommendations_status_idx
    ON watchdog.recommendations (status, created_at DESC);

CREATE INDEX IF NOT EXISTS watchdog_recommendations_queue_idx
    ON watchdog.recommendations (queue_id);
