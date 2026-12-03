# 10 Trading Safety Rules

Mandatory safety standard for the delta-neutral funding rate harvester before any
live capital is deployed. Each rule is a hard requirement; a live deployment is
blocked until every rule passes with a code location proving it.

## 1. API keys are trade-only (no withdrawals)

Exchange API keys must be created with withdrawal permissions disabled and must
never be used to request withdrawals from within the bot. The bot only places
and cancels orders and reads account/market data.

## 2. IP allowlist configured

API keys must be restricted to the production egress IP(s) of the host running
the bot. Any request from a non-allowlisted IP is rejected by the exchange.

## 3. Live mode requires explicit `--confirm-live`

The entry point must refuse to start in `MODE=live` unless an explicit
`--confirm-live` flag is supplied at invocation. Default is paper; `testnet`
requires no flag but never touches live funds.

## 4. First live order size is capped by `live_first_notional`

The first live order must be bounded by a dedicated config value
`live_first_notional` (e.g. $500), independent of `max_total_exposure`. Subsequent
orders respect normal sizing only after a time-based scale gate.

## 5. Halt state survives restart

The halt state (reason, message, timestamp) must be persisted to the database
and restored on startup. A process restart must not silently clear a halt.

## 6. DB backup job runs on a schedule

A recurring job dumps the PostgreSQL trading database to object storage or a
mounted volume, with retention and a restore procedure documented.

## 7. Log retention policy applied

Structured JSON logs are rotated and retained for a defined period (e.g. 30
days) so incidents can be investigated without unbounded disk growth.

## 8. Multi-arch image builds including ARM64

The Docker image builds and runs on `linux/amd64` and `linux/arm64` (production
runs on Ubuntu ARM64 under systemd). CI verifies both.

## 9. systemd unit uses `Restart=always` and `RestartSec`

The production systemd service must use `Restart=always` with a positive
`RestartSec` so the loop recovers from transient crashes and host reboots.

## 10. No naked leg after any failure

Every exception path, order partial-fill path, and shutdown path must leave the
book delta-neutral: either both legs are open/closed together, or the filled leg
is unwound. `kill_switch.flatten_all` closes every position as a last resort.
