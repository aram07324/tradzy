"""Risk management and position sizing."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import asyncpg

from trading.config import settings
from trading.data import MarketData, Position
from trading.db import HeartbeatsRepo


@dataclass(frozen=True, slots=True)
class RiskCheck:
    """Result of a risk check."""
    passed: bool
    reason: str | None = None
    details: dict[str, Any] | None = None


def check_daily_loss_halt(daily_pnl: Decimal, equity: Decimal) -> RiskCheck:
    """Check if daily loss limit is breached."""
    if equity <= 0:
        return RiskCheck(False, "equity_zero")
    loss_pct = abs(min(daily_pnl, Decimal("0"))) / equity
    if loss_pct >= settings.daily_loss_halt:
        return RiskCheck(
            False,
            "daily_loss_halt",
            {"loss_pct": float(loss_pct), "limit": float(settings.daily_loss_halt)},
        )
    return RiskCheck(True)


def check_drawdown_halt(current_equity: Decimal, peak_equity: Decimal) -> RiskCheck:
    """Check if drawdown limit is breached."""
    if peak_equity <= 0:
        return RiskCheck(False, "peak_equity_zero")
    drawdown = (peak_equity - current_equity) / peak_equity
    if drawdown >= settings.drawdown_halt:
        return RiskCheck(
            False,
            "drawdown_halt",
            {"drawdown": float(drawdown), "limit": float(settings.drawdown_halt)},
        )
    return RiskCheck(True)


def check_liquidation_distance(position: Position, mark_price: Decimal) -> RiskCheck:
    """Check if position is too close to liquidation."""
    if position.liquidation_price is None:
        return RiskCheck(False, "no_liquidation_price")

    if position.side == "long":
        distance = (mark_price - position.liquidation_price) / mark_price
    else:
        distance = (position.liquidation_price - mark_price) / mark_price

    if distance < settings.min_liq_distance:
        return RiskCheck(
            False,
            "liquidation_too_close",
            {
                "distance": float(distance),
                "min_distance": float(settings.min_liq_distance),
                "liquidation_price": float(position.liquidation_price),
                "mark_price": float(mark_price),
            },
        )
    return RiskCheck(True)


def check_market_data_quality(market: MarketData, max_spread_bps: Decimal) -> RiskCheck:
    """Validate market data quality."""
    if market.bid <= 0 or market.ask <= 0:
        return RiskCheck(False, "invalid_bid_ask")
    if market.ask <= market.bid:
        return RiskCheck(False, "crossed_spread")
    if market.spread_bps > max_spread_bps:
        return RiskCheck(
            False,
            "spread_too_wide",
            {"spread_bps": float(market.spread_bps), "max": float(max_spread_bps)},
        )
    return RiskCheck(True)


def calculate_position_size(
    equity: Decimal,
    funding_rate: Decimal,
    funding_interval_hours: int,
    max_leverage: Decimal = Decimal("2"),
) -> Decimal:
    """Calculate target position size based on funding opportunity."""
    # Simple sizing: use max leverage * equity * funding attractiveness
    # This is a stub - real implementation would be more sophisticated
    apr = funding_rate * Decimal(str(8760 / funding_interval_hours))
    if apr <= 0:
        return Decimal("0")

    # Scale by funding APR relative to hurdle
    scale = min(apr / settings.funding_hurdle_apr, Decimal("1"))
    notional = equity * max_leverage * scale * Decimal("0.5")  # conservative
    return notional.quantize(Decimal("0.01"))


def check_rebalance_drift(current_notional: Decimal, target_notional: Decimal) -> bool:
    """Check if position needs rebalancing."""
    if target_notional == 0:
        return True
    drift = abs(current_notional - target_notional) / target_notional
    return drift >= settings.rebalance_drift


@dataclass(frozen=True, slots=True)
class HedgeSize:
    """Result of sizing a delta-neutral hedge pair."""

    spot_qty: Decimal
    perp_qty: Decimal
    notional: Decimal
    skipped: bool
    reason: str | None = None


def hedge_size(
    equity: Decimal,
    base_leverage: Decimal,
    price: Decimal,
    lot_size: Decimal,
    min_notional: Decimal,
) -> HedgeSize:
    """Size an equal-notional spot-long / perp-short hedge pair.

    The target notional is ``equity * base_leverage``, capped at
    ``equity * max_leverage``. The quantity is then floored to the lot size
    and the notional recomputed from the floored quantity, so the executed
    notional never exceeds the capped target.

    If the capped notional falls below ``min_notional`` (or any input is
    non-positive), the hedge is skipped and a zero-size result is returned.

    Args:
        equity: Account equity in quote currency.
        base_leverage: Target leverage applied to equity.
        price: Current mark price (same for both legs).
        lot_size: Quantity step size; quantity is floored down to a multiple.
        min_notional: Minimum notional below which the trade is skipped.

    Returns:
        A :class:`HedgeSize` with equal ``spot_qty`` and ``perp_qty`` and the
        executed notional for each leg.
    """
    if equity <= 0 or base_leverage <= 0 or price <= 0 or lot_size <= 0:
        return HedgeSize(
            Decimal("0"), Decimal("0"), Decimal("0"), True, "non_positive_input"
        )

    target_notional = equity * base_leverage
    cap_notional = equity * settings.max_leverage
    notional = min(target_notional, cap_notional)

    if notional <= 0 or notional < min_notional:
        return HedgeSize(
            Decimal("0"), Decimal("0"), Decimal("0"), True, "below_min_notional"
        )

    qty = (notional / price // lot_size) * lot_size
    if qty <= 0:
        return HedgeSize(
            Decimal("0"), Decimal("0"), Decimal("0"), True, "lot_too_large"
        )

    notional = qty * price
    return HedgeSize(spot_qty=qty, perp_qty=qty, notional=notional, skipped=False)


def liquidation_distance_short(mark: Decimal, liq: Decimal) -> Decimal:
    """Liquidation distance for the short (perp) leg.

    For a short, the liquidation price sits above the mark, so the distance
    is ``(liq - mark) / mark``.

    Args:
        mark: Current mark price.
        liq: Short liquidation price.

    Returns:
        Distance as a decimal fraction of mark (e.g. 0.10 = 10%).
    """
    if mark <= 0:
        return Decimal("0")
    return (liq - mark) / mark


def margin_top_up(
    equity: Decimal, used_margin: Decimal, margin_ratio_floor: Decimal
) -> Decimal:
    """Top-up required to restore the margin ratio to the floor.

    The margin ratio is ``equity / used_margin`` (higher = safer). When it
    falls below ``margin_ratio_floor``, additional equity is needed so that::

        (equity + top_up) / used_margin = margin_ratio_floor

    hence ``top_up = used_margin * floor - equity``.

    Args:
        equity: Current account equity.
        used_margin: Margin currently in use.
        margin_ratio_floor: Minimum allowed margin ratio.

    Returns:
        The top-up amount in quote currency (zero when already at/above floor).
    """
    if equity <= 0 or used_margin <= 0 or margin_ratio_floor <= 0:
        return Decimal("0")
    if equity / used_margin >= margin_ratio_floor:
        return Decimal("0")
    return used_margin * margin_ratio_floor - equity


def check_exposure_cap(total_exposure: Decimal) -> RiskCheck:
    """Check total notional exposure against the cap."""
    if total_exposure >= settings.max_total_exposure:
        return RiskCheck(
            False,
            "exposure_cap",
            {
                "exposure": float(total_exposure),
                "cap": float(settings.max_total_exposure),
            },
        )
    return RiskCheck(True)


def check_position_cap(position_count: int) -> RiskCheck:
    """Check open position count against the cap."""
    if position_count >= settings.max_positions:
        return RiskCheck(
            False,
            "position_cap",
            {
                "position_count": position_count,
                "cap": settings.max_positions,
            },
        )
    return RiskCheck(True)


def check_margin_ratio_floor(
    equity: Decimal, used_margin: Decimal
) -> RiskCheck:
    """Check the margin ratio against the floor.

    The margin ratio is ``equity / used_margin`` (higher = safer). Fails when
    it falls below ``settings.margin_ratio_floor``.
    """
    if equity <= 0:
        return RiskCheck(False, "equity_zero")
    if used_margin <= 0:
        return RiskCheck(True)
    ratio = equity / used_margin
    if ratio < settings.margin_ratio_floor:
        return RiskCheck(
            False,
            "margin_ratio_floor",
            {
                "ratio": float(ratio),
                "floor": float(settings.margin_ratio_floor),
                "top_up": float(
                    margin_top_up(equity, used_margin, settings.margin_ratio_floor)
                ),
            },
        )
    return RiskCheck(True)


# --- Halt state persistence ---


async def persist_halt_state(
    conn: asyncpg.Connection,
    halted: bool,
    reason: str | None,
    message: str,
) -> None:
    """Persist halt state so it survives a restart.

    The latest ``component="halt"`` heartbeat is treated as the source of
    truth; clearing requires a manual ``halted=False`` record.
    """
    await HeartbeatsRepo.record(
        conn,
        component="halt",
        status="halted" if halted else "cleared",
        message=message,
        metadata={"reason": reason} if reason else None,
    )


async def load_halt_state(
    conn: asyncpg.Connection,
) -> tuple[bool, str | None, str | None]:
    """Load the most recent persisted halt state.

    Returns:
        ``(halted, reason, message)`` from the latest ``halt`` heartbeat, or
        ``(False, None, None)`` when none has ever been recorded.
    """
    row = await HeartbeatsRepo.get_latest(conn, "halt")
    if row is None:
        return False, None, None
    return row.status == "halted", row.metadata.get("reason") if row.metadata else None, row.message
