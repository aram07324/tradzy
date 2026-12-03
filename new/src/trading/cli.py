"""Command line interface."""

from __future__ import annotations

import asyncio
import logging
import sys
from datetime import UTC, datetime, timedelta
from typing import Annotated

import typer
from rich.console import Console

from trading.backtest import BacktestConfig, run_backtest
from trading.config import Mode, settings
from trading.db import close_pool, init_pool, run_migrations
from trading.exchange import create_exchange
from trading.killswitch import kill_switch
from trading.logging import configure_logging, get_logger
from trading.loop import TradingLoop
from trading.loop import run as run_loop

app = typer.Typer(
    name="trading",
    help="Delta-neutral funding rate harvester",
    add_completion=False,
)
console = Console()
logger = get_logger(__name__)


@app.callback()
def callback(
    verbose: Annotated[
        bool,
        typer.Option("--verbose", "-v", help="Enable verbose logging"),
    ] = False,
) -> None:
    """Configure logging."""
    configure_logging()
    if verbose:
        logging.getLogger().setLevel(logging.DEBUG)


@app.command()
def migrate() -> None:
    """Run database migrations."""
    async def _migrate() -> None:
        await init_pool()
        await run_migrations()
        await close_pool()
        console.print("[green]Migrations completed[/green]")

    asyncio.run(_migrate())


@app.command()
def run(
    confirm_live: Annotated[
        bool,
        typer.Option(
            "--confirm-live",
            help="Explicitly confirm starting in LIVE mode (REAL MONEY). Required when MODE=live.",
        ),
    ] = False,
) -> None:
    """Run the trading loop."""
    if settings.mode is Mode.LIVE and not confirm_live:
        console.print(
            "[red]Refusing to start in LIVE mode without --confirm-live.[/red]"
        )
        console.print(
            "Re-run with: .venv\\Scripts\\python.exe -m trading.cli run --confirm-live"
        )
        sys.exit(2)

    console.print(f"[bold]Starting trading loop in {settings.mode.value} mode[/bold]")
    console.print(f"Symbols: {', '.join(settings.symbols)}")

    try:
        asyncio.run(run_loop())
    except KeyboardInterrupt:
        console.print("\n[yellow]Shutdown requested[/yellow]")
    except Exception as e:
        console.print(f"[red]Error: {e}[/red]")
        sys.exit(1)


@app.command()
def reconcile() -> None:
    """Reconcile local state with exchange."""

    async def _reconcile() -> None:
        await init_pool()
        loop = TradingLoop()
        await loop.exchange.connect()
        await loop.reconcile()
        await loop.exchange.disconnect()
        await close_pool()
        console.print("[green]Reconciliation completed[/green]")

    asyncio.run(_reconcile())


@app.command()
def status() -> None:
    """Show current status."""
    console.print(f"Mode: {settings.mode.value}")
    console.print(f"Symbols: {', '.join(settings.symbols)}")
    console.print(f"Max exposure: {settings.max_total_exposure}")
    console.print(f"Max positions: {settings.max_positions}")
    console.print(f"Funding hurdle: {settings.funding_hurdle_apr:.2%}")
    console.print(f"Daily loss halt: {settings.daily_loss_halt:.2%}")
    console.print(f"Drawdown halt: {settings.drawdown_halt:.2%}")


@app.command()
def flatten() -> None:
    """Flatten all open positions (emergency)."""

    async def _flatten() -> None:
        exchange = create_exchange()
        await exchange.connect()
        await kill_switch.flatten_all(exchange)
        await exchange.disconnect()
        console.print("[green]All positions flattened[/green]")

    asyncio.run(_flatten())


@app.command()
def clear_halt() -> None:
    """Clear the trading halt (manual intervention)."""

    async def _clear() -> None:
        await kill_switch.reset("Manual clear-halt via CLI")
        console.print("[green]Halt cleared[/green]")

    asyncio.run(_clear())


@app.command()
def test_exchange() -> None:
    """Test exchange connectivity."""

    async def _test() -> None:
        exchange = create_exchange()
        await exchange.connect()
        console.print("[green]Exchange connected[/green]")

        # Test fetch ticker
        try:
            ticker = await exchange.fetch_ticker(settings.symbols[0])
            console.print(f"Ticker: {ticker}")
        except NotImplementedError:
            console.print("[yellow]Exchange methods not implemented (stub)[/yellow]")

        await exchange.disconnect()

    asyncio.run(_test())


@app.command()
def backtest() -> None:
    """Run a backtest over the configured symbol universe."""
    config = BacktestConfig(
        start_date=datetime.now(UTC) - timedelta(days=30),
        end_date=datetime.now(UTC),
        symbols=list(settings.symbols),
    )
    result = asyncio.run(run_backtest(config))
    console.print(f"[green]Backtest complete[/green]\n{result}")


if __name__ == "__main__":
    app()
