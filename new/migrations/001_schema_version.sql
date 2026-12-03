-- Migration 001: Create schema_version table for migration tracking
CREATE TABLE IF NOT EXISTS schema_version (
    version INTEGER PRIMARY KEY,
    applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    description TEXT NOT NULL
);

-- Insert initial version
INSERT INTO schema_version (version, description) VALUES (0, 'Initial schema') ON CONFLICT DO NOTHING;