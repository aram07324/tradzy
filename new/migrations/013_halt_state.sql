-- Migration 013: Halt state persistence
-- Stores kill-switch halt state so it survives process restarts (Safety Rule 5).
CREATE TABLE IF NOT EXISTS halt_state (
    id INTEGER PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    halted BOOLEAN NOT NULL DEFAULT FALSE,
    reason TEXT,
    message TEXT,
    triggered_at TIMESTAMPTZ,
    metadata JSONB,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

INSERT INTO halt_state (halted, reason, message, triggered_at, metadata, updated_at)
VALUES (FALSE, NULL, NULL, NULL, NULL, NOW())
ON CONFLICT (id) DO NOTHING;

CREATE INDEX IF NOT EXISTS idx_halt_state_halted ON halt_state (halted);

-- Migration 013 down
-- DROP TABLE halt_state;
