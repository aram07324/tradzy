-- Migration 013 down: Halt state persistence rollback
DROP TABLE IF EXISTS halt_state;
