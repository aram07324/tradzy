-- Migration 008: Create legs table
CREATE TABLE IF NOT EXISTS legs (
    id BIGSERIAL PRIMARY KEY,
    position_id BIGINT NOT NULL REFERENCES positions(id) ON DELETE CASCADE,
    leg_type TEXT NOT NULL, -- 'spot_long' or 'perp_short'
    symbol TEXT NOT NULL,
    side TEXT NOT NULL, -- 'buy' or 'sell'
    qty NUMERIC(30, 8) NOT NULL,
    entry_price NUMERIC(20, 8) NOT NULL,
    current_price NUMERIC(20, 8) NOT NULL,
    unrealized_pnl NUMERIC(30, 8) NOT NULL DEFAULT 0,
    funding_accrued NUMERIC(30, 8) NOT NULL DEFAULT 0,
    order_id BIGINT REFERENCES orders(id) ON DELETE SET NULL,
    is_open BOOLEAN NOT NULL DEFAULT TRUE,
    opened_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    closed_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (position_id, leg_type)
);

CREATE INDEX IF NOT EXISTS idx_legs_position_id ON legs (position_id);
CREATE INDEX IF NOT EXISTS idx_legs_symbol_is_open ON legs (symbol, is_open);