-- Migration 006: Create fills table
CREATE TABLE IF NOT EXISTS fills (
    id BIGSERIAL PRIMARY KEY,
    order_id BIGINT NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    client_order_id TEXT NOT NULL,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL, -- 'buy' or 'sell'
    qty NUMERIC(30, 8) NOT NULL,
    price NUMERIC(20, 8) NOT NULL,
    fee NUMERIC(30, 8) NOT NULL DEFAULT 0,
    fee_currency TEXT NOT NULL DEFAULT 'USDT',
    trade_id TEXT NOT NULL, -- exchange trade ID
    trade_time TIMESTAMPTZ NOT NULL,
    is_maker BOOLEAN NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (trade_id)
);

CREATE INDEX IF NOT EXISTS idx_fills_order_id ON fills (order_id);
CREATE INDEX IF NOT EXISTS idx_fills_client_order_id ON fills (client_order_id);
CREATE INDEX IF NOT EXISTS idx_fills_symbol_trade_time ON fills (symbol, trade_time DESC);