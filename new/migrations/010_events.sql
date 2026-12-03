-- Migration 010: Create events table (event sourcing)
CREATE TABLE IF NOT EXISTS events (
    id BIGSERIAL PRIMARY KEY,
    event_type TEXT NOT NULL, -- 'order_placed', 'order_filled', 'position_opened', 'position_closed', 'funding_received', 'halt_triggered', 'reconciliation', 'error'
    aggregate_id TEXT NOT NULL, -- position_id, order_id, etc.
    aggregate_type TEXT NOT NULL, -- 'position', 'order', 'account'
    payload JSONB NOT NULL,
    metadata JSONB,
    sequence_number BIGINT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (aggregate_type, aggregate_id, sequence_number)
);

CREATE INDEX IF NOT EXISTS idx_events_aggregate ON events (aggregate_type, aggregate_id, sequence_number);
CREATE INDEX IF NOT EXISTS idx_events_type_created ON events (event_type, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_events_created_at ON events (created_at DESC);