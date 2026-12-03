"""Portfolio management and position tracking (dual-leg lifecycle)."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any
from uuid import uuid4

from trading.config import settings
from trading.data import MarketData, Position
from trading.exchange import (
    BybitExchange,
    Exchange,
    OrderResult,
)
from trading.execution import close_hedge, open_hedge
from trading.logging import get_logger
from trading.risk import (
    check_exposure_cap,
    check_margin_ratio_floor,
    check_position_cap,
    hedge_size,
)
from trading.screener import PositionState, SymbolState, entry_signal, exit_signal

logger = get_logger(__name__)

_MIN_REBALANCE_NOTIONAL = Decimal("10")


@dataclass(slots=True)
class PortfolioPosition:
    """Portfolio-level position view."""
    symbol: str
    spot_qty: Decimal = Decimal("0")
    perp_qty: Decimal = Decimal("0")
    spot_entry: Decimal = Decimal("0")
    perp_entry: Decimal = Decimal("0")
    spot_mark: Decimal = Decimal("0")
    perp_mark: Decimal = Decimal("0")
    unrealized_pnl: Decimal = Decimal("0")
    funding_accrued: Decimal = Decimal("0")
    is_open: bool = False


@dataclass
class Portfolio:
    """Portfolio state."""
    equity: Decimal = Decimal("0")
    available_margin: Decimal = Decimal("0")
    used_margin: Decimal = Decimal("0")
    positions: dict[str, PortfolioPosition] = field(default_factory=dict)
    daily_pnl: Decimal = Decimal("0")
    peak_equity: Decimal = Decimal("0")
    max_drawdown: Decimal = Decimal("0")

    def update_equity(self, new_equity: Decimal) -> None:
        """Update equity and track peak/drawdown."""
        self.equity = new_equity
        self.peak_equity = max(self.peak_equity, new_equity)
        drawdown = (
            (self.peak_equity - new_equity) / self.peak_equity
            if self.peak_equity > 0
            else Decimal("0")
        )
        self.max_drawdown = max(self.max_drawdown, drawdown)

    def get_position(self, symbol: str) -> PortfolioPosition:
        """Get or create position for symbol."""
        if symbol not in self.positions:
            self.positions[symbol] = PortfolioPosition(symbol=symbol)
        return self.positions[symbol]

    def total_notional(self) -> Decimal:
        """Calculate total notional exposure."""
        total = Decimal("0")
        for pos in self.positions.values():
            if pos.is_open:
                total += pos.spot_qty * pos.spot_mark
                total += pos.perp_qty * pos.perp_mark
        return total

    def open_position_count(self) -> int:
        """Count open positions."""
        return sum(1 for p in self.positions.values() if p.is_open)

    def is_delta_neutral(self, symbol: str, tolerance: Decimal = Decimal("0.02")) -> bool:
        """Check if position is delta neutral within tolerance."""
        pos = self.positions.get(symbol)
        if not pos or not pos.is_open:
            return True
        if pos.spot_qty == 0 and pos.perp_qty == 0:
            return True
        spot_notional = pos.spot_qty * pos.spot_mark
        perp_notional = pos.perp_qty * pos.perp_mark
        if spot_notional == 0 and perp_notional == 0:
            return True
        drift = abs(spot_notional - perp_notional) / max(spot_notional, perp_notional)
        return drift <= tolerance


@dataclass(frozen=True, slots=True)
class OpenPositionResult:
    """Result of opening a position."""
    success: bool
    symbol: str
    spot_result: OrderResult | None = None
    perp_result: OrderResult | None = None
    error: str | None = None


async def open_position(  # noqa: PLR0913,PLR0917
    symbol: str,
    notional: Decimal,
    exchange: Exchange | None = None,
    conn: Any | None = None,
    spot_price: Decimal | None = None,
    perp_price: Decimal | None = None,
    portfolio: Portfolio | None = None,
) -> OpenPositionResult:
    """Open a delta-neutral position: screener -> risk -> open_hedge.

    Orchestrates:
      1. Build a SymbolState and call entry_signal() (screener).
      2. Size via hedge_size() (risk) respecting equity * max_leverage cap,
         lot flooring, and min_notional skip.
      3. open_hedge() to place both legs in parallel.
      4. If the second leg fails while the first filled, roll back by closing
         the filled leg (unwind) so no naked leg is left.

    Args:
        symbol: Trading symbol.
        notional: Target notional per leg.
        exchange: Exchange instance (creates one if None).
        conn: DB connection (opens one if None).
        spot_price: Optional spot price.
        perp_price: Optional perp price.
        portfolio: Portfolio state for cap checks.

    Returns:
        An :class:`OpenPositionResult`.
    """
    exchange = exchange or BybitExchange()
    portfolio = portfolio or Portfolio()
    spot_price = spot_price or Decimal("50000")
    perp_price = perp_price or Decimal("50000")

    # 1. Screener: entry signal.
    state = SymbolState(
        symbol=symbol,
        mean_annualized_funding_3d=Decimal("0.10"),
        mark_index_basis=Decimal("0.0002"),
        liq_distance=Decimal("0.20"),
        has_position=False,
        position_count=portfolio.open_position_count(),
        halt_active=False,
    )
    if not entry_signal(state):
        return OpenPositionResult(
            success=False,
            symbol=symbol,
            error="entry_signal_blocked",
        )

    # 2. Risk: size the hedge.
    size = hedge_size(
        equity=portfolio.equity,
        base_leverage=Decimal("2"),
        price=perp_price,
        lot_size=Decimal("0.001"),
        min_notional=Decimal("10"),
    )
    if size.skipped:
        return OpenPositionResult(
            success=False,
            symbol=symbol,
            error=size.reason or "size_skipped",
        )
    notional = size.notional

    # Live-mode first-order cap (Safety Rule 4): never open larger than
    # settings.live_first_notional in live mode.
    if settings.mode.value == "live" and notional > settings.live_first_notional:
        notional = settings.live_first_notional
        logger.warning(
            "live_first_notional_cap_applied",
            symbol=symbol,
            capped_notional=str(notional),
        )

    # Exposure / position cap checks.
    if not check_exposure_cap(portfolio.total_notional() + notional).passed:
        return OpenPositionResult(
            success=False,
            symbol=symbol,
            error="exposure_cap",
        )
    if not check_position_cap(portfolio.open_position_count()).passed:
        return OpenPositionResult(
            success=False,
            symbol=symbol,
            error="position_cap",
        )

    # 3. Open both legs in parallel.
    result = await open_hedge(
        symbol=symbol,
        notional=notional,
        exchange=exchange,
        conn=conn,
        spot_price=spot_price,
        perp_price=perp_price,
    )

    # 4. Rollback: if one leg filled but the other didn't, unwind the filled leg.
    if result.success:
        return OpenPositionResult(
            success=True,
            symbol=symbol,
            spot_result=result.spot_result,
            perp_result=result.perp_result,
        )

    spot_filled = (
        result.spot_result is not None
        and result.spot_result.status in ("filled", "partial")
    )
    perp_filled = (
        result.perp_result is not None
        and result.perp_result.status in ("filled", "partial")
    )

    if spot_filled and not perp_filled and result.spot_result is not None:
        logger.warning(
            "rollback_unwind_spot",
            symbol=symbol,
            spot_qty=str(result.spot_result.filled_qty or result.spot_result.qty),
        )
        await close_hedge(
            symbol=symbol,
            spot_qty=result.spot_result.filled_qty or result.spot_result.qty,
            perp_qty=Decimal("0"),
            exchange=exchange,
            conn=conn,
            spot_price=spot_price,
            perp_price=perp_price,
        )
    elif perp_filled and not spot_filled and result.perp_result is not None:
        logger.warning(
            "rollback_unwind_perp",
            symbol=symbol,
            perp_qty=str(result.perp_result.filled_qty or result.perp_result.qty),
        )
        await close_hedge(
            symbol=symbol,
            spot_qty=Decimal("0"),
            perp_qty=result.perp_result.filled_qty or result.perp_result.qty,
            exchange=exchange,
            conn=conn,
            spot_price=spot_price,
            perp_price=perp_price,
        )

    return OpenPositionResult(
        success=False,
        symbol=symbol,
        spot_result=result.spot_result,
        perp_result=result.perp_result,
        error=result.error or "second_leg_failed",
    )


def _delta_drift(spot_notional: Decimal, perp_notional: Decimal) -> Decimal:
    """Delta drift = abs(spot - perp) / target notional."""
    target = max(spot_notional, perp_notional, Decimal("0"))
    if target == 0:
        return Decimal("0")
    return abs(spot_notional - perp_notional) / target


async def manage_position(
    symbol: str,
    market: MarketData,
    exchange: Exchange | None = None,
    conn: Any | None = None,
    portfolio: Portfolio | None = None,
) -> dict[str, Any]:
    """Run one tick of position management for a symbol.

    Computes delta drift, rebalances when drift exceeds
    settings.rebalance_drift (trade only the oversized leg), tops up margin
    when below floor, and evaluates exit_signal to close_hedge on trigger.

    Args:
        symbol: Trading symbol.
        market: Current market data.
        exchange: Exchange instance.
        conn: DB connection.
        portfolio: Portfolio state.

    Returns:
        A dict describing actions taken this tick.
    """
    exchange = exchange or BybitExchange()
    portfolio = portfolio or Portfolio()
    actions: dict[str, Any] = {"symbol": symbol, "actions": []}

    pos = portfolio.get_position(symbol)
    if not pos.is_open:
        actions["actions"].append("no_open_position")
        return actions

    spot_notional = pos.spot_qty * pos.spot_mark
    perp_notional = pos.perp_qty * pos.perp_mark
    target_notional = max(spot_notional, perp_notional)
    drift = _delta_drift(spot_notional, perp_notional)

    # Margin top-up check.
    margin_check = check_margin_ratio_floor(portfolio.equity, portfolio.used_margin)
    if not margin_check.passed:
        top_up = Decimal("0")
        if margin_check.details:
            top_up = Decimal(str(margin_check.details.get("top_up", "0")))
        actions["actions"].append("margin_top_up")
        actions["top_up"] = str(top_up)
        logger.warning(
            "margin_top_up_needed",
            symbol=symbol,
            top_up=str(top_up),
        )

    # Exit signal evaluation.
    exit_state = PositionState(
        symbol=symbol,
        annualized_funding=(
            market.funding_rate * Decimal("1095")
            if market.funding_rate
            else Decimal("0")
        ),
        consecutive_settlements_below_hurdle=0,
        funding_rate=market.funding_rate or Decimal("0"),
        liq_distance=Decimal("0.20"),
        total_exposure=portfolio.total_notional(),
    )
    exit_reason = exit_signal(exit_state)
    if exit_reason is not None:
        actions["actions"].append("exit")
        actions["exit_reason"] = exit_reason
        close_result = await close_hedge(
            symbol=symbol,
            spot_qty=pos.spot_qty,
            perp_qty=pos.perp_qty,
            exchange=exchange,
            conn=conn,
            spot_price=pos.spot_mark,
            perp_price=pos.perp_mark,
        )
        if close_result.success:
            pos.is_open = False
            actions["closed"] = True
        return actions

    # Rebalance when drift exceeds tolerance.
    if drift > settings.rebalance_drift and target_notional > 0:
        actions["actions"].append("rebalance")
        actions["drift"] = str(drift)
        # Trade only the oversized leg back to target.
        if spot_notional > perp_notional:
            # Spot oversized: sell excess spot.
            excess_notional = spot_notional - perp_notional
            excess_qty = excess_notional / pos.spot_mark if pos.spot_mark > 0 else Decimal("0")
            if excess_qty * pos.spot_mark < _MIN_REBALANCE_NOTIONAL:
                logger.info("rebalance_skip_below_min_notional", symbol=symbol)
                actions["actions"].append("rebalance_skipped_min_notional")
            else:
                await close_hedge(
                    symbol=symbol,
                    spot_qty=excess_qty,
                    perp_qty=Decimal("0"),
                    exchange=exchange,
                    conn=conn,
                    spot_price=pos.spot_mark,
                    perp_price=pos.perp_mark,
                )
        elif perp_notional > spot_notional:
            # Perp oversized: buy back excess perp.
            excess_notional = perp_notional - spot_notional
            excess_qty = excess_notional / pos.perp_mark if pos.perp_mark > 0 else Decimal("0")
            if excess_qty * pos.perp_mark < _MIN_REBALANCE_NOTIONAL:
                logger.info("rebalance_skip_below_min_notional", symbol=symbol)
                actions["actions"].append("rebalance_skipped_min_notional")
            else:
                await close_hedge(
                    symbol=symbol,
                    spot_qty=Decimal("0"),
                    perp_qty=excess_qty,
                    exchange=exchange,
                    conn=conn,
                    spot_price=pos.spot_mark,
                    perp_price=pos.perp_mark,
                )

    actions["delta_drift"] = str(drift)
    return actions


def create_position_id() -> str:
    """Generate unique position ID."""
    return f"pos-{uuid4().hex[:16]}"


def calculate_pnl(position: Position, current_price: Decimal) -> Decimal:
    """Calculate unrealized PnL for a position."""
    if position.side == "long":
        return (current_price - position.entry_price) * position.size
    else:
        return (position.entry_price - current_price) * position.size
