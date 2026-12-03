-- Migration 005: Create orders table
CREATE TABLE IF NOT EXISTS orders (
    id BIGSERIAL PRIMARY KEY,
    client_order_id TEXT NOT NULL UNIQUE,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL, -- 'buy' or 'sell'
    order_type TEXT NOT NULL, -- 'market', 'limit'
    qty NUMERIC(30, 8) NOT NULL,
    price NUMERIC(20, 8),
    time_in_force TEXT NOT NULL, -- 'GTC', 'IOC', 'FOK', 'POST_ONLY'
    reduce_only BOOLEAN NOT NULL DEFAULT FALSE,
    post_only BOOLEAN NOT NULL DEFAULT FALSE,
    status TEXT NOT NULL DEFAULT 'pending', -- 'pending', 'open', 'filled', 'partial', 'cancelled', 'rejected'
    filled_qty NUMERIC(30, 8) NOT NULL DEFAULT 0,
    avg_price NUMERIC(20, 8),
    exchange_order_id TEXT,
    exchange_response JSONB,
    error_message TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    filled_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_orders_symbol_status ON orders (symbol, status);
CREATE INDEX IF NOT EXISTS idx_orders_client_order_id ON orders (client_order_id);
CREATE INDEX IF NOT EXISTS idx_orders_created_at ON orders (created_at DESC);