-- WP-4: atomically reserve monthly tenant budget before upstream HTTP calls.
-- Safe to apply repeatedly; never changes the frozen contract schema.
CREATE TABLE IF NOT EXISTS tenant_monthly_budgets (
    tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    month_key CHAR(7) NOT NULL
        CHECK (month_key ~ '^[0-9]{4}-(0[1-9]|1[0-2])$'),
    spent_egp NUMERIC(18, 6) NOT NULL DEFAULT 0 CHECK (spent_egp >= 0),
    warning_emitted BOOLEAN NOT NULL DEFAULT FALSE,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, month_key)
);

CREATE TABLE IF NOT EXISTS budget_reservations (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    month_key CHAR(7) NOT NULL
        CHECK (month_key ~ '^[0-9]{4}-(0[1-9]|1[0-2])$'),
    reserved_egp NUMERIC(18, 6) NOT NULL CHECK (reserved_egp >= 0),
    actual_egp NUMERIC(18, 6) NOT NULL DEFAULT 0 CHECK (actual_egp >= 0),
    status TEXT NOT NULL DEFAULT 'reserved'
        CHECK (status IN ('reserved', 'settled', 'released', 'expired')),
    expires_at TIMESTAMPTZ NOT NULL DEFAULT (now() + INTERVAL '5 minutes'),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    settled_at TIMESTAMPTZ,
    CHECK ((status = 'settled') = (settled_at IS NOT NULL))
);

CREATE INDEX IF NOT EXISTS ix_budget_reservations_tenant_month_status_expiry
    ON budget_reservations (tenant_id, month_key, status, expires_at);
