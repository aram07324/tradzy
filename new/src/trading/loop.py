"""Main trading loop and scheduler."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from trading.alerts import alert_critical, alert_info
from trading.config import settings
from trading.data import MarketData, calculate_mid, calculate_spread_bps
from trading.db import (
    HaltStateRepo,
    HeartbeatsRepo,
    close_pool,
    init_pool,
    transaction,
)
from trading.exchange import create_exchange
from trading.execution import close_hedge
from trading.killswitch import HaltReason, HaltState, kill_switch
from trading.logging import get_logger
from trading.portfolio import Portfolio, manage_position, open_position
from trading.risk import (
    check_daily_loss_halt,
    check_drawdown_halt,
    check_margin_ratio_floor,
    check_market_data_quality,
)
from trading.screener import SymbolState, entry_signal, screen_symbols

logger = get_logger(__name__)

_HEARTBEAT_STALE_SECONDS = 5 * 60
_HEARTBEAT_INTERVAL_SECONDS = 60
_HOURS_PER_DAY = 24


class TradingLoop:
    """Main trading loop with heartbeat monitoring and exception safety."""

    def __init__(self) -> None:
        self.exchange = create_exchange()
        self.portfolio = Portfolio()
        self._running = False
        self._tick_interval = 30  # seconds
        self._last_heartbeat: datetime | None = None

    async def start(self) -> None:
        """Start the trading loop."""
        logger.info("trading_loop_starting", mode=settings.mode.value)

        await init_pool()
        await self.exchange.connect()

        # Restore persisted halt state so a halt survives restart (Safety Rule 5).
        async with transaction() as conn:
            row = await HaltStateRepo.get(conn)
        if row is not None and row.halted:
            kill_switch._state = HaltState(  # noqa: SLF001
                halted=True,
                reason=HaltReason(row.reason) if row.reason else None,
                message=row.message or "",
                triggered_at=row.triggered_at,
                metadata=row.metadata or {},
            )
            logger.warning(
                "halt_state_restored",
                reason=kill_switch._state.reason.value if kill_switch._state.reason else None,
                message=kill_switch._state.message,
            )

        # Initial reconciliation
        await self.reconcile()

        self._running = True
        await alert_info(f"Trading loop started in {settings.mode.value} mode")

        try:
            await self._run_loop()
        finally:
            await self.stop()

    async def stop(self) -> None:
        """Stop the trading loop."""
        logger.info("trading_loop_stopping")
        self._running = False
        await self.exchange.disconnect()
        await close_pool()
        await alert_info("Trading loop stopped")

    def _time_to_next_funding_boundary(self, now: datetime) -> int:
        """Seconds until the next 8-hour funding boundary (00:00, 08:00, 16:00 UTC)."""
        hour = now.hour
        boundary_hour = ((hour // 8) + 1) * 8
        if boundary_hour >= _HOURS_PER_DAY:
            next_boundary = (
                now.replace(hour=0, minute=0, second=0, microsecond=0)
                + timedelta(days=1)
            )
        else:
            next_boundary = now.replace(hour=boundary_hour, minute=0, second=0, microsecond=0)
        return max(0, int((next_boundary - now).total_seconds()))

    async def _run_loop(self) -> None:
        """Main loop iterations on funding boundaries plus a 60s heartbeat."""
        while self._running and not kill_switch.is_halted:
            start = datetime.now(UTC)

            try:
                await self._tick()
            except Exception as e:
                logger.error("tick_failed", error=str(e), exc_info=True)
                await alert_critical(
                    f"Unhandled exception in trading tick: {e}",
                    component="trading_loop",
                )
                # Attempt graceful unwind: flatten all open legs so no naked leg remains.
                await self._unwind_all_positions()
                await kill_switch.trigger(
                    HaltReason.EXCEPTION,
                    f"Unhandled exception in tick: {e}",
                )
                break

            # Record heartbeat and check staleness
            now = datetime.now(UTC)
            self._last_heartbeat = now
            if (now - start).total_seconds() > _HEARTBEAT_STALE_SECONDS:
                await alert_critical(
                    "Heartbeat missed: loop tick exceeded stale threshold",
                    component="trading_loop",
                )

            # Sleep until next funding boundary, with a 60s heartbeat check.
            sleep_seconds = min(
                self._time_to_next_funding_boundary(now), _HEARTBEAT_INTERVAL_SECONDS
            )
            await asyncio.sleep(sleep_seconds)

    async def _tick(self) -> None:
        """Single tick iteration: heartbeat → data → validate → halts → manage → screener → open."""
        now = datetime.now(UTC)

        # 1. Record heartbeat
        async with transaction() as conn:
            await HeartbeatsRepo.record(conn, "main_loop", "healthy")
            self._last_heartbeat = now

        # 2. Data refresh
        tickers = await self.exchange.fetch_tickers(settings.symbols)
        markets = {
            symbol: MarketData(
                symbol=ticker.symbol,
                timestamp=int(datetime.now(UTC).timestamp() * 1000),
                bid=ticker.bid,
                ask=ticker.ask,
                mid=calculate_mid(ticker.bid, ticker.ask),
                spread_bps=calculate_spread_bps(ticker.bid, ticker.ask),
                funding_rate=ticker.funding_rate,
                mark_price=ticker.last,
                index_price=ticker.last,
                funding_interval_hours=8,
                basis_bps=Decimal("0"),
            )
            for symbol, ticker in tickers.items()
        }

        # 3. Validate
        await self._validate_markets(markets)

        # 4. Check halts
        await self._check_halts()
        if kill_switch.is_halted:
            return

        # 5. Manage open positions
        await self._manage_positions(markets)
        if kill_switch.is_halted:
            return

        # 6. Screener → open new
        eligible = await screen_symbols(markets)
        if not eligible:
            logger.debug("no_eligible_symbols")
            return

        for symbol in eligible:
            if kill_switch.is_halted:
                break
            market = markets[symbol]
            pos = self.portfolio.get_position(symbol)
            if pos.is_open:
                continue
            state = SymbolState(
                symbol=symbol,
                mean_annualized_funding_3d=market.funding_rate
                * Decimal("1095")
                if market.funding_rate
                else Decimal("0"),
                mark_index_basis=Decimal("0.0002"),
                liq_distance=Decimal("0.20"),
                has_position=pos.is_open,
                position_count=self.portfolio.open_position_count(),
                halt_active=kill_switch.is_halted,
            )
            if entry_signal(state):
                await open_position(
                    symbol=symbol,
                    notional=Decimal("10000"),
                    exchange=self.exchange,
                    spot_price=market.mid,
                    perp_price=market.mid,
                    portfolio=self.portfolio,
                )

    async def _validate_markets(self, markets: dict[str, MarketData]) -> None:
        """Validate market data quality for all symbols."""
        for symbol, market in markets.items():
            if not check_market_data_quality(market, Decimal("10")).passed:
                logger.warning("market_data_invalid", symbol=symbol)

    async def _check_halts(self) -> None:
        """Check all halt conditions."""
        if not check_daily_loss_halt(self.portfolio.daily_pnl, self.portfolio.equity).passed:
            await kill_switch.trigger(
                HaltReason.DAILY_LOSS,
                f"Daily loss limit breached: {self.portfolio.daily_pnl}",
                daily_pnl=float(self.portfolio.daily_pnl),
                equity=float(self.portfolio.equity),
            )

        if not check_drawdown_halt(self.portfolio.equity, self.portfolio.peak_equity).passed:
            await kill_switch.trigger(
                HaltReason.DRAWDOWN,
                f"Drawdown limit breached: {self.portfolio.max_drawdown:.2%}",
                drawdown=float(self.portfolio.max_drawdown),
                peak_equity=float(self.portfolio.peak_equity),
            )

    async def _manage_positions(self, markets: dict[str, MarketData]) -> None:
        """Manage all open positions: margin top-up, rebalance, exit."""
        for symbol, market in markets.items():
            if kill_switch.is_halted:
                break
            pos = self.portfolio.get_position(symbol)
            if not pos.is_open:
                continue

            # Margin top-up check
            margin_check = check_margin_ratio_floor(
                self.portfolio.equity, self.portfolio.used_margin
            )
            if not margin_check.passed:
                await alert_critical(
                    f"Margin ratio below floor for {symbol}; top-up needed",
                    symbol=symbol,
                )

            result = await manage_position(
                symbol=symbol,
                market=market,
                exchange=self.exchange,
                portfolio=self.portfolio,
            )
            if result.get("closed"):
                logger.info("position_closed", symbol=symbol, reason=result.get("exit_reason"))

    async def _unwind_all_positions(self) -> None:
        """Flatten all open positions so no naked leg remains."""
        try:
            positions = await self.exchange.fetch_positions(settings.symbols)
        except Exception as e:  # noqa: BLE001
            logger.exception("unwind_fetch_positions_failed", error=str(e))
            return

        for pos in positions:
            if not pos.is_open or pos.size == 0:
                continue
            try:
                await close_hedge(
                    symbol=pos.symbol,
                    spot_qty=pos.size if pos.side == "long" else Decimal("0"),
                    perp_qty=pos.size if pos.side == "short" else Decimal("0"),
                    exchange=self.exchange,
                    spot_price=pos.mark_price,
                    perp_price=pos.mark_price,
                )
            except Exception as e:  # noqa: BLE001
                logger.exception(
                    "unwind_position_failed", symbol=pos.symbol, error=str(e)
                )

    async def reconcile(self) -> None:
        """Reconcile local state with exchange."""
        logger.info("reconciliation_started")

        async with transaction() as conn:
            await HeartbeatsRepo.record(conn, "reconciliation", "healthy")

        ex_positions = await self.exchange.fetch_positions(settings.symbols)
        ex_orders = await self.exchange.fetch_open_orders()

        logger.info(
            "reconciliation_completed",
            positions=len(ex_positions),
            open_orders=len(ex_orders),
        )


async def run() -> None:
    """Entry point for the trading loop."""
    loop = TradingLoop()
    await loop.start()
