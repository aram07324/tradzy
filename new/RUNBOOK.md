# RUNBOOK — Delta-Neutral Funding Rate Harvester

Operating procedures for the unattended delta-neutral funding harvester
(paper / testnet / live). All commands run from the project root
(`new/`). Default is **paper mode**; live mode requires an explicit flag.

## Contents
1. [Start](#start)
2. [Stop](#stop)
3. [Graceful flatten (emergency close all)](#graceful-flatten)
4. [Key rotation](#key-rotation)
5. [Host migration](#host-migration)
6. [Rollback](#rollback)
7. [Clearing halts](#clearing-halts)
8. [Responding to CRITICAL alerts](#responding-to-critical-alerts)
9. [Exchange down](#exchange-down)
10. [Health checks](#health-checks)
11. [Live bring-up procedure](#live-bring-up-procedure)

---

## Start

### Local (paper)
```bash
# 0. Copy env
cp .env.example .env
# 1. Ensure PostgreSQL is running on localhost:5432
# 2. Run migrations
.venv\Scripts\python.exe -m trading.cli migrate
# 3. Start the loop (paper)
.venv\Scripts\python.exe -m trading.cli run
```

### Local (testnet / live)
```bash
MODE=testnet .venv\Scripts\python.exe -m trading.cli run
# or
MODE=live .venv\Scripts\python.exe -m trading.cli run   # REAL MONEY
```

### Docker (all services incl. Prometheus + Grafana)
```bash
docker compose up -d
docker compose logs -f app
```

### What to verify on start
- Log line: `trading_loop_starting` then `trading_loop_started`
- Reconciliation completed against exchange
- `:9090/metrics` returns `ticks_total`, `equity`, `open_positions`
- Heartbeat appearing in `heartbeats` table every ≤60s

---

## Stop

### Graceful (Ctrl+C)
The loop catches `KeyboardInterrupt`, calls `stop()`:
- Disconnects exchange
- Closes DB pool
- Logs `trading_loop_stopped`

```bash
# in the running terminal: Ctrl+C
# or, if systemd:
sudo systemctl stop trading
```

### Verify clean stop
- No `tick_failed` / `unhandled_exception` in logs after shutdown
- DB pool closed (no lingering connections)

---

## Graceful Flatten (Close All Positions)

Use when you must exit every position immediately (emergency, suspected bug, exchange anomaly).

```bash
.venv\Scripts\python.exe -m trading.cli flatten
```

What it does:
1. Connects to exchange (testnet-safe)
2. Calls `kill_switch.flatten_all(exchange)` — closes every open long/short with `reduce_only` market orders
3. Sends `alert_critical("KILL SWITCH FLATTENED ALL POSITIONS")`
4. Disconnects

Verify after:
- `open_positions` gauge = 0
- `closes_total` incremented
- No open positions in exchange account
- No naked leg (spot qty == perp qty per symbol)

---

## Key Rotation

Bybit API keys live in `.env` (`BYBIT_API_KEY`, `BYBIT_API_SECRET`) and are loaded by `settings` (pydantic-settings). They are **never logged** (redacted by `logging.redact_secrets`).

### Rotate keys
1. Generate new key pair on Bybit (testnet or live, matching `MODE`).
2. Edit `.env`: replace `BYBIT_API_KEY` and `BYBIT_API_SECRET`.
3. Restart the process (stop, then start) so `settings` re-reads env.
4. Verify: `test-exchange` succeeds, then a single tick runs without auth errors.

```bash
.venv\Scripts\python.exe -m trading.cli test-exchange
```

Never commit `.env` to git (it is gitignored). Rotate immediately if a key is suspected compromised.

---

## Host Migration

State is in PostgreSQL; config is in `.env`. Migrating hosts:

1. **Stop** the process on the old host (`Ctrl+C` / `systemctl stop`).
2. **Dump** the database:
   ```bash
   pg_dump -U postgres -d trading > trading_dump.sql
   ```
3. **Copy** `.env`, `trading_dump.sql`, and the repo to the new host.
4. **Restore** on new host:
   ```bash
   createdb -U postgres trading
   psql -U postgres -d trading < trading_dump.sql
   .venv\Scripts\python.exe -m trading.cli migrate   # idempotent
   ```
5. **Start** on new host:
   ```bash
   .venv\Scripts\python.exe -m trading.cli run
   ```
6. **Reconcile** against exchange to confirm local state matches:
   ```bash
   .venv\Scripts\python.exe -m trading.cli reconcile
   ```

---

## Rollback

### Code rollback
```bash
git log --oneline -5          # find the good commit
git checkout <good-commit>    # or git revert <bad-commit>
.venv\Scripts\python.exe -m trading.cli migrate  # idempotent; down-migrations exist per migration
.venv\Scripts\python.exe -m trading.cli run
```

Every migration has a matching `*_down.sql` rollback in `migrations/`. `db.py` excludes `*_down.sql` from discovery so rollbacks must be applied manually:
```bash
psql -U postgres -d trading -f migrations/012_market_data_raw_down.sql
```

### State rollback (halted in a bad state)
1. `clear-halt` (below) if a halt blocks restart.
2. `flatten` if any position is suspect.
3. `reconcile` to resync with exchange.
4. Restart the loop.

---

## Clearing Halts

The loop halts on: daily loss, drawdown, unhandled exception (tick), or manual `halt`. While halted, no new entries are opened.

### Inspect halt state
Check logs for `kill_switch.trigger` with the `HaltReason`.

### Clear a halt (manual intervention only)
```bash
.venv\Scripts\python.exe -m trading.cli clear-halt
```
This calls `kill_switch.reset(...)`. Only do this after you've resolved the underlying cause (e.g. reduced exposure, fixed the bug, restored exchange connectivity).

### Halt causes and prerequisites before clearing
| Halt reason | Resolve before clearing |
|-------------|-------------------------|
| `DAILY_LOSS` | Daily loss limit breached — wait for next UTC day or reduce size |
| `DRAWDOWN` | Equity recovered or drawdown within limit |
| `EXCEPTION` | Bug fixed / code redeployed |
| `MANUAL` | Operator confirmed safe to resume |

---

## Responding to CRITICAL Alerts

CRITICAL alerts are sent via Telegram + ntfy and are **never rate-limited**. Each maps to a log line.

| Alert / log | Meaning | Response |
|-------------|---------|----------|
| `Unhandled exception in trading tick` + `tick_failed` | Loop tick threw; unwind attempted, halt set | 1. Inspect logs for the exception. 2. Fix/redeploy. 3. `flatten` if any naked leg remains. 4. `clear-halt`. 5. Restart loop. |
| `Heartbeat missed: loop tick exceeded stale threshold` | Tick took >5min or loop stuck | 1. Check CPU/memory, DB connectivity. 2. Restart loop if unresponsive. 3. `reconcile`. |
| `KILL SWITCH FLATTENED ALL POSITIONS` | Emergency flatten executed | 1. Confirm all positions closed on exchange. 2. Investigate trigger. 3. `clear-halt` only after root cause known. |
| `KILL SWITCH CANCELED ALL OPEN ORDERS` | All open orders canceled | 1. Confirm no open orders remain. 2. Re-check position state. |
| `Margin ratio below floor for {symbol}; top-up needed` | Margin ratio < floor | 1. Deposit margin or reduce position size. 2. `reconcile`. 3. Monitor `margin_ratio` gauge. |

### General CRITICAL response
1. Read the alert message and matching log line (`alert_sent`, level=critical).
2. If positions may be open, `flatten` to eliminate naked-leg risk.
3. Diagnose from logs (`structlog` JSON, UTC timestamps).
4. Fix, redeploy, `clear-halt` if needed, restart loop.

---

## Exchange Down

If Bybit API is unreachable:
- Ticks fail with `tick_failed` → `errors_total{component="exchange"}` increments.
- Loop catches the exception, sends CRITICAL, unwinds all positions (no naked leg), halts.
- `heartbeat_age_seconds` grows past 300s → CRITICAL "Heartbeat missed".

Response:
1. Confirm exchange status (Bybit status page / API).
2. Do **not** force `clear-halt` while exchange is down (can't flatten/reconcile safely).
3. Once exchange is back: `reconcile`, verify positions, `clear-halt`, restart loop.
4. If prolonged outage: `flatten` once connectivity returns to flat the book.

---

## Health Checks

- `test-exchange`: verifies API connectivity and auth.
- `reconcile`: compares local DB positions/orders vs exchange.
- `:9090/metrics`: Prometheus scrape target (equity, exposure, open positions, errors, heartbeat age).
- Grafana dashboard: `funding-harvester` (port 3000).

---

## Safety Invariants

1. Spot and perp legs opened together; rollback unwinds any filled leg if the other fails.
2. All exits are `reduce_only`; entries are non-reduce-only.
3. Boot reconciliation against exchange on every start.
4. Liquidation distance checked before every entry/rebalance.
5. Daily loss / drawdown halts block new entries.
6. Default mode is paper; live requires explicit flag.
7. Every unhandled exception → CRITICAL alert → graceful unwind → halt.

---

## Live Bring-up Procedure

Phased rollout with hard gates. Do not skip a phase.

### Prerequisites (all phases)
- API keys: trade-only, withdrawals disabled, IP allowlisted to the host egress IP (`10-trading-safety.md` Rules 1–2)
- `.env` set: `MODE`, `BYBIT_API_KEY`, `BYBIT_API_SECRET`, `BYBIT_TESTNET`, `DB_URL`
- Migrations applied: `uv run python -m trading.cli migrate`
- `:9090/metrics` reachable; Grafana dashboard imported

### Phase 1 — Testnet pass (minimum 7 days)
Run in `MODE=testnet` with real test funds. Criteria to exit:
- No unhandled exceptions / no `tick_failed` in 7 days
- No naked leg after any tick (equity curve monotonic within fees/funding)
- Every scheduled CRITICAL alert fired correctly (heartbeat stale >5min)
- Reconcile matches exchange at end of each day

```bash
MODE=testnet uv run python -m trading.cli run
```

### Phase 2 — $500 live (minimum 3 days)
Switch to `MODE=live` with `--confirm-live`. `live_first_notional` caps the first order at $500
(`src/trading/config.py:65`). Criteria to exit Phase 2:
- 3 consecutive days with no unhandled exception
- Realized PnL within backtest expectation (within ±2σ)
- No position left open unintentionally

```bash
MODE=live uv run python -m trading.cli run --confirm-live
```

### Phase 3 — 14-day minimum size (minimum 14 days)
Keep `live_first_notional` cap ($500) for a minimum of 14 live trading days.
Monitor: funding captured vs fees paid, max drawdown, time in market.

### Phase 4 — Scale gate
Only after 14 days with zero unhandled exceptions and drawdown within `drawdown_halt`:
- Increase `live_first_notional` / normal sizing in steps
- Each step requires 7 clean days before the next increase
- Halt immediately on any `daily_loss` or `drawdown` breach

### Rollback at any phase
1. `flatten` to close all positions
2. `clear-halt` only after root cause resolved
3. Redeploy previous commit (`git checkout <good-commit>`)
4. `migrate` (idempotent) and restart
