-- Migration 003: Create funding_rates table
CREATE TABLE IF NOT EXISTS funding_rates (
    id BIGSERIAL PRIMARY KEY,
    symbol TEXT NOT NULL,
    ts TIMESTAMPTZ NOT NULL, -- funding timestamp
    funding_rate NUMERIC(10, 8) NOT NULL, -- e.g., 0.0001 = 0.01%
    funding_interval_hours INTEGER NOT NULL, -- typically 8
    mark_price NUMERIC(20, 8) NOT NULL,
    index_price NUMERIC(20, 8),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (symbol, ts)
);

CREATE INDEX IF NOT EXISTS idx_funding_rates_symbol_ts ON funding_rates (symbol, ts DESC);