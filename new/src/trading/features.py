"""Feature engineering (pure functions)."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from trading.data import MarketData, annualize_funding


def annualized_funding_mean(rates: list[Decimal], interval_hours: int) -> Decimal:
    """Rolling mean of annualized funding: mean(rate * intervals_per_year).

    intervals_per_year = 8760 / interval_hours.
    """
    if not rates:
        return Decimal("0")
    if interval_hours <= 0:
        return Decimal("0")
    periods_per_year = Decimal("8760") / Decimal(str(interval_hours))
    annualized = [rate * periods_per_year for rate in rates]
    return sum(annualized) / Decimal(len(annualized))


def annualized_realized_volatility(
    returns: list[Decimal],
    intervals_per_year: int,
) -> Decimal:
    """Annualized realized volatility from per-interval returns.

    sample standard deviation * sqrt(intervals_per_year).
    """
    if len(returns) < 2:
        return Decimal("0")
    if intervals_per_year <= 0:
        return Decimal("0")
    mean = sum(returns) / Decimal(len(returns))
    variance = sum((r - mean) ** 2 for r in returns) / Decimal(len(returns) - 1)
    if variance < 0:
        return Decimal("0")
    return variance.sqrt() * (Decimal(str(intervals_per_year)) ** Decimal("0.5"))


def mark_index_basis_bps(
    mark_price: Decimal | None,
    index_price: Decimal | None,
) -> Decimal | None:
    """Mark-index basis in basis points: (mark - index) / index * 10000."""
    if mark_price is None or index_price is None or index_price == 0:
        return None
    return ((mark_price - index_price) / index_price) * Decimal("10000")


def annualized_funding_from_market(market: MarketData) -> Decimal | None:
    """Annualized funding rate from a MarketData snapshot."""
    if market.funding_rate is None or market.funding_interval_hours is None:
        return None
    return annualize_funding(market.funding_rate, market.funding_interval_hours)


# --- Legacy helpers retained for callers ---


def compute_funding_basis(market: MarketData, _spot_mid: Decimal) -> Decimal | None:
    """Compute annualized funding basis vs spot."""
    if market.funding_rate is None:
        return None
    # Annualize assuming 8h intervals (3 per day, ~1095 per year)
    return market.funding_rate * Decimal("1095")


def compute_spread_bps(market: MarketData) -> Decimal:
    """Return spread in basis points."""
    return market.spread_bps


def compute_oi_change(
    current_oi: Decimal | None,
    previous_oi: Decimal | None,
) -> Decimal | None:
    """Compute open interest change."""
    if current_oi is None or previous_oi is None or previous_oi == 0:
        return None
    return (current_oi - previous_oi) / previous_oi * Decimal("100")


def generate_signal(
    market: MarketData,
    spot_mid: Decimal,
    hurdle_apr: Decimal,
) -> dict[str, Any] | None:
    """Generate trading signal."""
    basis = compute_funding_basis(market, spot_mid)
    if basis is None or basis < hurdle_apr:
        return None
    return {
        "symbol": market.symbol,
        "action": "enter",
        "basis_apr": float(basis),
        "spread_bps": float(market.spread_bps),
        "timestamp": market.timestamp,
    }
