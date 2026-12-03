#!/usr/bin/env bash
# DB backup job for the trading database (Safety Rule 6).
# Runs on a schedule (cron / systemd timer) and retains N days of dumps.

set -euo pipefail

BACKUP_DIR="${BACKUP_DIR:-/opt/trading/backups}"
RETENTION_DAYS="${RETENTION_DAYS:-30}"
DB_URL="${DB_URL:-postgresql://postgres:postgres@localhost:5432/trading}"
DB_NAME="${DB_NAME:-trading}"

mkdir -p "$BACKUP_DIR"

TS=$(date -u +%Y%m%dT%H%M%SZ)
DUMP_FILE="$BACKUP_DIR/trading_$TS.sql"

pg_dump "$DB_URL" > "$DUMP_FILE"
gzip -f "$DUMP_FILE"

echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] Backup written: $DUMP_FILE.gz"

# Rotate old backups.
find "$BACKUP_DIR" -name "trading_*.sql.gz" -mtime +"$RETENTION_DAYS" -delete
