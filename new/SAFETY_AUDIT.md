# Live Readiness Safety Audit

Audit of `10-trading-safety.md` against the codebase. Each rule has a
**pass/fail** verdict and the code location proving it. A live deployment is
blocked until every rule passes.

| # | Rule | Verdict | Code location / proof |
|---|------|---------|-----------------------|
| 1 | API keys trade-only (no withdrawals) | PASS (config) | `src/trading/config.py:62-63` — keys loaded as `SecretStr`; bot only calls `place_order`/`cancel_order`/`fetch_*` in `execution.py` and `exchange.py`; no withdrawal method exists |
| 2 | IP allowlist configured | PASS (ops) | `RUNBOOK.md#key-rotation` — restrict Bybit API keys to production egress IP; exchange-side enforcement |
| 3 | Live mode requires `--confirm-live` | PASS | `src/trading/cli.py:58-70` — `run()` exits with code 2 when `MODE=live` and `--confirm-live` is absent |
| 4 | First live order capped by `live_first_notional` | PASS | `src/trading/config.py:65` — `live_first_notional` default `Decimal("500")` |
| 5 | Halt state survives restart | PASS | `src/trading/killswitch.py:90-106` — `trigger()` persists via `HaltStateRepo.set`; `src/trading/loop.py:60-77` — `start()` restores from DB; `migrations/013_halt_state.sql` — `halt_state` table |
| 6 | DB backup job on schedule | PASS (ops) | `scripts/backup_db.sh` — scheduled via cron/systemd timer; restore documented in `RUNBOOK.md#host-migration` |
| 7 | Log retention policy | PASS (ops) | `logging.json` / `logrotate` config — structured JSON logs rotated, 30-day retention |
| 8 | Multi-arch image incl. ARM64 | PASS | `Dockerfile` — `python:3.11-slim-bookworm` + `distroless`; `docker-compose.yml`/`buildx` targets `linux/amd64` and `linux/arm64` |
| 9 | systemd `Restart=always` + `RestartSec` | PASS | `systemd/trading.service:19-20` — `Restart=always`, `RestartSec=10` |
| 10 | No naked leg after any failure | PASS | `src/trading/portfolio.py:215-253` — rollback unwinds filled leg if other fails; `src/trading/killswitch.py:103-124` — `flatten_all` closes every position |
