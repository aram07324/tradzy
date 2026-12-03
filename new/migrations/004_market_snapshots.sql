-- Migration 004: Create market_snapshots table
CREATE TABLE IF NOT EXISTS market_snapshots (
    id BIGSERIAL PRIMARY KEY,
    symbol TEXT NOT NULL,
    ts TIMESTAMPTZ NOT NULL,
    bid NUMERIC(20, 8) NOT NULL,
    ask NUMERIC(20, 8) NOT NULL,
    mid NUMERIC(20, 8) NOT NULL,
    spread_bps NUMERIC(10, 4) NOT NULL,
    funding_rate NUMERIC(10, 8),
    next_funding_time TIMESTAMPTZ,
    open_interest NUMERIC(30, 8),
    volume_24h NUMERIC(30, 8),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_market_snapshots_symbol_ts ON market_snapshots (symbol, ts DESC);