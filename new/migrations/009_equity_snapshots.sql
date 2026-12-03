-- Migration 009: Create equity_snapshots table
CREATE TABLE IF NOT EXISTS equity_snapshots (
    id BIGSERIAL PRIMARY KEY,
    total_equity NUMERIC(30, 8) NOT NULL,
    available_margin NUMERIC(30, 8) NOT NULL,
    used_margin NUMERIC(30, 8) NOT NULL,
    total_unrealized_pnl NUMERIC(30, 8) NOT NULL DEFAULT 0,
    total_realized_pnl NUMERIC(30, 8) NOT NULL DEFAULT 0,
    daily_pnl NUMERIC(30, 8) NOT NULL DEFAULT 0,
    max_drawdown NUMERIC(10, 4) NOT NULL DEFAULT 0,
    peak_equity NUMERIC(30, 8) NOT NULL,
    positions_count INTEGER NOT NULL DEFAULT 0,
    ts TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_equity_snapshots_ts ON equity_snapshots (ts DESC);