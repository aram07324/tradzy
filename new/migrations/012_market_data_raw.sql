-- Migration 012: Create market_data_raw table for raw exchange payloads
CREATE TABLE IF NOT EXISTS market_data_raw (
    id BIGSERIAL PRIMARY KEY,
    symbol TEXT NOT NULL,
    source TEXT NOT NULL, -- 'funding_rate', 'funding_history', 'ticker', 'order_book', 'ohlcv'
    payload JSONB NOT NULL,
    fetched_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_market_data_raw_symbol_fetched ON market_data_raw (symbol, fetched_at DESC);
