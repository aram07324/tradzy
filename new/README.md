# Delta-Neutral Funding Rate Harvester

Unattended delta-neutral funding rate harvester for Bybit BTC/USDT and ETH/USDT.
Spot long vs perpetual short, same venue. Python 3.11+, ccxt, asyncpg, Postgres.
Runs headless in Docker on Ubuntu ARM64 under systemd.

## Quick Start

### Prerequisites
- Python 3.11+
- PostgreSQL 15+
- Docker (for containerized deployment)

### Development Setup

```bash
# Clone and enter directory
cd trading

# Install uv (fast Python package manager)
pip install uv

# Install dependencies
uv sync --frozen --group dev

# Copy environment template
cp .env.example .env
# Edit .env with your settings

# Run database migrations
uv run python -m trading.cli migrate

# Run tests
uv run pytest

# Run type checking
uv run mypy --strict src/trading

# Run linting
uv run ruff check .
uv run ruff format --check .
```

### Configuration

All configuration via environment variables (`.env`) or YAML (`config.yaml`):

```bash
# Required
MODE=paper                    # paper | testnet | live
BYBIT_API_KEY=your_key
BYBIT_API_SECRET=your_secret
DB_URL=postgresql://user:pass@host:5432/db

# Optional
SYMBOLS=BTC/USDT,ETH/USDT
MAX_TOTAL_EXPOSURE=100000
FUNDING_HURDLE_APR=0.05
DAILY_LOSS_HALT=0.02
DRAWDOWN_HALT=0.10
```

### Running

```bash
# Paper trading (simulation)
uv run python -m trading.cli run

# Testnet (real orders, test funds)
MODE=testnet uv run python -m trading.cli run

# Live (REAL MONEY - requires explicit confirmation)
MODE=live uv run python -m trading.cli run

# Other commands
uv run python -m trading.cli migrate      # Run migrations
uv run python -m trading.cli reconcile    # Reconcile with exchange
uv run python -m trading.cli status       # Show config status
uv run python -m trading.cli test-exchange # Test exchange connectivity
```

### Docker Deployment

```bash
# Build image
docker compose build

# Run with docker-compose
docker compose up -d

# View logs
docker compose logs -f app

# Stop
docker compose down
```

### Systemd Service (Production)

```bash
# Copy service file
sudo cp systemd/trading.service /etc/systemd/system/

# Create user and directory
sudo useradd -r -s /bin/false trading
sudo mkdir -p /opt/trading
sudo cp -r . /opt/trading/
sudo chown -R trading:trading /opt/trading

# Enable and start
sudo systemctl daemon-reload
sudo systemctl enable trading
sudo systemctl start trading

# Check status
sudo systemctl status trading
```

## Architecture

```
src/trading/
├── config.py          # pydantic-settings configuration
├── logging.py         # structlog JSON logging with redaction
├── db.py              # asyncpg pool, migrations, repositories
├── exchange.py        # ccxt Bybit wrapper
├── data.py            # Market data structures
├── features.py        # Signal generation
├── screener.py        # Symbol screening
├── risk.py            # Risk checks & position sizing
├── execution.py       # Order execution & pair management
├── portfolio.py       # Portfolio state tracking (dual-leg lifecycle)
├── alerts.py          # Telegram & ntfy alerts (INFO rate-limited)
├── killswitch.py      # Emergency halt & flatten mechanisms
├── loop.py            # Main trading loop (heartbeat → data → validate → halts → manage → screener → open)
├── metrics.py         # Prometheus counters/gauges
├── metrics_server.py  # /metrics HTTP endpoint on 127.0.0.1:9090
├── cli.py             # Typer CLI (run, flatten, status, reconcile, clear-halt, backtest, migrate, test-exchange)
├── backtest.py        # Deterministic funding replay harness (config-driven, byte-identical reruns)
└── __init__.py        # Public exports
```

## Database Schema

Migrations in `migrations/`:
- `candles` - OHLCV data
- `funding_rates` - Funding rate history
- `market_snapshots` - Order book snapshots
- `orders` - Order intents (idempotency via client_order_id)
- `fills` - Execution fills
- `positions` - Net positions
- `legs` - Individual legs (spot_long, perp_short)
- `equity_snapshots` - Portfolio equity over time
- `events` - Event sourcing log
- `heartbeats` - Component health checks

## Safety Invariants

1. **Leg synchronization**: Spot and perp legs opened within 30s, never naked
2. **Idempotent orders**: Client order ID persisted before exchange call
3. **Boot reconciliation**: Always reconcile against exchange on startup
4. **Reduce-only exits**: All exits use reduceOnly, entries use postOnly
5. **Funding interval**: Read from market metadata, never hardcoded
6. **Liquidation check**: Verify distance before every entry/rebalance
7. **Market validation**: Skip tick on invalid data, never trade
8. **Daily loss halt**: Check before any new entry
9. **Explicit live mode**: Default is paper, live requires flag
10. **Exception handling**: CRITICAL log, alert, graceful unwind, halt

## Testing

```bash
# Unit tests
uv run pytest tests/unit -v

# Integration tests (requires PostgreSQL)
uv run pytest tests/integration -v

# Property-based tests
uv run pytest tests/property -v

# All tests with coverage
uv run pytest --cov=src/trading --cov-report=html
```

## Monitoring

- **Prometheus metrics**: `:9090/metrics`
- **Structured logs**: JSON to stdout (UTC, redacted)
- **Alerts**: Telegram + ntfy.sh webhooks

## License

Proprietary - Internal Use Only

## Honest Risk

This is an unattended, delta-neutral funding-rate harvester. It is **not** risk-free.

- **Exchange risk**: Bybit API outages, liquidations, or adverse price moves on the short leg can cause losses. A liquidation check runs on every entry/rebalance using `min_liq_distance`, but extreme wicks can gap past it.
- **Leg-execution risk**: If one leg fills and the other fails, the loop attempts rollback (unwind the filled leg). A second failure leaves a naked leg until the next tick; killswitch `flatten` eliminates residual exposure.
- **Funding can turn negative**: Positions are exited when funding goes negative or falls below `funding_hurdle_apr`, but you may pay funding between entry and exit.
- **Fees and slippage**: Taker fees (both legs) and slippage (3bps spot / 5bps perp default) erode funding capture, especially on short hold periods. The entry hurdle nets amortized fees against `expected_hold_days`.
- **Config-driven halts**: Daily-loss and drawdown halts stop new entries; a halt does not close open positions — use `flatten` to exit.
- **Paper soak is not a guarantee**: 72h paper validation catches regressions but does not predict live fill quality, API rate limits, or adverse selection. Start small in testnet before live.
- **Secret handling**: API keys are loaded from `.env` (gitignored) and redacted from logs. Rotate immediately if compromised; never commit keys.

See RUNBOOK.md for incident response (halts, CRITICAL alerts, exchange down, graceful flatten, key rotation, host migration, rollback).