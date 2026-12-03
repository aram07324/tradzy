-- Migration 007: Create positions table
CREATE TABLE IF NOT EXISTS positions (
    id BIGSERIAL PRIMARY KEY,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL, -- 'long' or 'short'
    size NUMERIC(30, 8) NOT NULL,
    entry_price NUMERIC(20, 8) NOT NULL,
    mark_price NUMERIC(20, 8) NOT NULL,
    unrealized_pnl NUMERIC(30, 8) NOT NULL DEFAULT 0,
    realized_pnl NUMERIC(30, 8) NOT NULL DEFAULT 0,
    leverage NUMERIC(10, 2) NOT NULL DEFAULT 1,
    liquidation_price NUMERIC(20, 8),
    margin_used NUMERIC(30, 8) NOT NULL DEFAULT 0,
    is_open BOOLEAN NOT NULL DEFAULT TRUE,
    opened_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    closed_at TIMESTAMPTZ,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (symbol, side) -- one position per symbol per side
);

CREATE INDEX IF NOT EXISTS idx_positions_symbol_is_open ON positions (symbol, is_open);