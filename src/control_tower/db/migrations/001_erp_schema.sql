-- 001_erp_schema.sql
-- Operational ERP tables mutated only by atomic, ledger-guarded writes.
-- Idempotent: safe to re-run against an existing database.

CREATE SCHEMA IF NOT EXISTS erp;

CREATE TABLE IF NOT EXISTS erp.customers (
    customer_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    tier TEXT NOT NULL CHECK (tier IN ('VIP', 'STANDARD', 'SPOT')),
    city TEXT NOT NULL DEFAULT '',
    latitude DOUBLE PRECISION,
    longitude DOUBLE PRECISION,
    sla_penalty_eur_per_hour NUMERIC(12, 2) NOT NULL DEFAULT 0
        CHECK (sla_penalty_eur_per_hour >= 0),
    stoppage_cliff_eur NUMERIC(12, 2) NOT NULL DEFAULT 0
        CHECK (stoppage_cliff_eur >= 0),
    stoppage_threshold_hours INTEGER NOT NULL DEFAULT 24
        CHECK (stoppage_threshold_hours > 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS erp.orders (
    order_id TEXT PRIMARY KEY,
    customer_id TEXT NOT NULL
        REFERENCES erp.customers (customer_id) ON DELETE RESTRICT,
    sku_id TEXT NOT NULL,
    quantity_t NUMERIC(12, 3) NOT NULL CHECK (quantity_t > 0),
    due_at TIMESTAMPTZ NOT NULL,
    status TEXT NOT NULL DEFAULT 'OPEN',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS orders_customer_id_idx
    ON erp.orders (customer_id);

CREATE TABLE IF NOT EXISTS erp.shipments (
    shipment_id TEXT PRIMARY KEY,
    order_id TEXT NOT NULL REFERENCES erp.orders (order_id) ON DELETE RESTRICT,
    origin_node_id TEXT NOT NULL,
    destination_node_id TEXT NOT NULL,
    mode TEXT NOT NULL CHECK (mode IN ('TRUCK', 'RAIL', 'SEA')),
    sku_id TEXT NOT NULL,
    quantity_t NUMERIC(12, 3) NOT NULL CHECK (quantity_t > 0),
    depart_at TIMESTAMPTZ,
    eta_at TIMESTAMPTZ,
    status TEXT NOT NULL DEFAULT 'PLANNED',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS shipments_order_id_idx
    ON erp.shipments (order_id);

CREATE TABLE IF NOT EXISTS erp.allocations (
    allocation_id TEXT PRIMARY KEY,
    order_id TEXT NOT NULL REFERENCES erp.orders (order_id) ON DELETE RESTRICT,
    shipment_id TEXT REFERENCES erp.shipments (shipment_id) ON DELETE SET NULL,
    node_id TEXT NOT NULL,
    sku_id TEXT NOT NULL,
    quantity_t NUMERIC(12, 3) NOT NULL CHECK (quantity_t > 0),
    status TEXT NOT NULL DEFAULT 'PLANNED',
    allocated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS allocations_order_id_idx
    ON erp.allocations (order_id);

CREATE TABLE IF NOT EXISTS erp.inventory (
    node_id TEXT NOT NULL,
    sku_id TEXT NOT NULL,
    quantity_t NUMERIC(12, 3) NOT NULL CHECK (quantity_t >= 0),
    reserved_t NUMERIC(12, 3) NOT NULL DEFAULT 0 CHECK (reserved_t >= 0),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (node_id, sku_id)
);

CREATE TABLE IF NOT EXISTS erp.execution_ledger (
    idempotency_key TEXT PRIMARY KEY,
    incident_id TEXT NOT NULL,
    thread_id TEXT NOT NULL,
    branch_id TEXT NOT NULL,
    selected_plan TEXT NOT NULL,
    diff_sha256 CHAR(64) NOT NULL
        CHECK (diff_sha256 ~ '^[0-9a-f]{64}$'),
    legal_notice_sha256 CHAR(64) NOT NULL
        CHECK (legal_notice_sha256 ~ '^[0-9a-f]{64}$'),
    rows_affected INTEGER NOT NULL CHECK (rows_affected >= 0),
    executed_by TEXT NOT NULL,
    executed_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS execution_ledger_incident_idx
    ON erp.execution_ledger (incident_id, branch_id);
