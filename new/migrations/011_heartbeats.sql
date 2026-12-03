-- Migration 011: Create heartbeats table
CREATE TABLE IF NOT EXISTS heartbeats (
    id BIGSERIAL PRIMARY KEY,
    component TEXT NOT NULL, -- 'main_loop', 'reconciliation', 'funding_capture', 'risk_check'
    status TEXT NOT NULL, -- 'healthy', 'degraded', 'unhealthy'
    message TEXT,
    metadata JSONB,
    ts TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_heartbeats_component_ts ON heartbeats (component, ts DESC);
CREATE INDEX IF NOT EXISTS idx_heartbeats_status_ts ON heartbeats (status, ts DESC);