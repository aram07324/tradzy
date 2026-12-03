"""Entry and exit scoring for the delta-neutral funding strategy.

All functions are pure: they take state, consult :data:`trading.config.settings`,
and return a decision. They perform no I/O.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from trading.config import settings
from trading.data import MarketData


def annualize_funding(rate: Decimal, interval_hours: int) -> Decimal:
    """Annualize a funding rate.

    APR = rate * (hours_per_year / interval_hours), where hours_per_year = 8760.

    Args:
        rate: Per-interval funding rate (e.g. 0.0001 = 0.01%).
        interval_hours: Funding interval in hours (e.g. 8 for 8-hourly funding).

    Returns:
        Annualized funding rate as a decimal (e.g. 0.05 = 5% APR).
    """
    if interval_hours <= 0:
        return Decimal("0")
    periods_per_year = Decimal("8760") / Decimal(str(interval_hours))
    return rate * periods_per_year


def net_hurdle(
    gross_apr: Decimal,
    fee_round_trip_pct: Decimal,
    expected_hold_days: int,
) -> Decimal:
    """Net annualized fee-imposed hurdle.

    The round-trip fee is amortized over the expected holding period, giving an
    annualized fee cost of:

        fee_apr = fee_round_trip_pct * (365 / expected_hold_days)

    Because this cost declines as the holding period lengthens (the fixed
    round-trip fee is spread over more days), the net hurdle is monotonically
    *decreasing* in ``expected_hold_days``.

    Callers compare the gross funding APR against
    ``settings.funding_hurdle_apr + net_hurdle(...)`` to decide whether the
    net funding clears the hurdle.

    Args:
        gross_apr: Gross annualized funding APR being evaluated. Returned
            unchanged when the holding period is not positive (no
            amortization is possible).
        fee_round_trip_pct: Round-trip fee as a decimal (e.g. 0.001 = 0.1%).
        expected_hold_days: Expected holding period in days.

    Returns:
        The annualized fee-imposed hurdle as a decimal.
    """
    if expected_hold_days <= 0:
        return gross_apr
    return fee_round_trip_pct * (Decimal("365") / Decimal(str(expected_hold_days)))


@dataclass(frozen=True, slots=True)
class SymbolState:
    """State snapshot used to evaluate an entry signal for a symbol."""

    symbol: str
    mean_annualized_funding_3d: Decimal
    mark_index_basis: Decimal
    liq_distance: Decimal
    has_position: bool
    position_count: int
    halt_active: bool


@dataclass(frozen=True, slots=True)
class PositionState:
    """State snapshot used to evaluate an exit signal for a position."""

    symbol: str
    annualized_funding: Decimal
    consecutive_settlements_below_hurdle: int
    funding_rate: Decimal
    liq_distance: Decimal
    total_exposure: Decimal


def entry_signal(state: SymbolState) -> bool:
    """Decide whether to enter a delta-neutral position for a symbol.

    Entry is taken only when *all* of the following hold:

    * the 3-day mean annualized funding, net of amortized round-trip fees,
      exceeds ``settings.funding_hurdle_apr``;
    * the mark-index basis is strictly positive (mark above index);
    * the liquidation distance is strictly above
      ``settings.min_liq_distance``;
    * there is no existing position for the symbol;
    * the open position count is below ``settings.max_positions``;
    * no halt is active.

    Every threshold is sourced from config; there are no literals.

    Args:
        state: Current symbol state.

    Returns:
        True when all entry conditions are satisfied.
    """
    if state.halt_active or state.has_position:
        return False
    if state.position_count >= settings.max_positions:
        return False
    if state.mark_index_basis <= Decimal("0"):
        return False
    if state.liq_distance <= settings.min_liq_distance:
        return False

    fee_hurdle = net_hurdle(
        state.mean_annualized_funding_3d,
        settings.fee_round_trip_pct,
        settings.expected_hold_days,
    )
    net_funding = state.mean_annualized_funding_3d - fee_hurdle
    return net_funding > settings.funding_hurdle_apr


def exit_signal(state: PositionState) -> str | None:
    """Decide whether to exit a position, returning a reason or None.

    Exit is triggered on the first matching condition, in this priority order:

    * funding is negative (we would pay) -> ``"funding_negative"``
    * annualized funding below the hurdle for 2 consecutive settlements ->
      ``"funding_below_hurdle"``
    * liquidation distance below ``settings.min_liq_distance`` ->
      ``"liquidation_risk"``
    * total exposure at or above ``settings.max_total_exposure`` ->
      ``"exposure_cap"``

    Returns:
        A reason string when an exit condition is met, otherwise None.
    """
    if state.funding_rate < Decimal("0"):
        return "funding_negative"
    if state.consecutive_settlements_below_hurdle >= settings.consecutive_settlements_below_hurdle:
        return "funding_below_hurdle"
    if state.liq_distance < settings.min_liq_distance:
        return "liquidation_risk"
    if state.total_exposure >= settings.max_total_exposure:
        return "exposure_cap"
    return None


# --- Legacy screening helpers retained for existing callers ---


async def screen_symbols(markets: dict[str, MarketData]) -> list[str]:
    """Screen symbols for trading eligibility."""
    eligible = []
    for symbol in settings.symbols:
        market = markets.get(symbol)
        if not market:
            continue
        if market.spread_bps > Decimal("10"):  # max 10 bps spread
            continue
        if market.funding_rate is not None and market.funding_rate < Decimal("0"):
            continue  # negative funding = we'd pay
        eligible.append(symbol)
    return eligible


async def rank_symbols(markets: dict[str, MarketData]) -> list[tuple[str, Decimal]]:
    """Rank symbols by funding opportunity."""
    ranked = []
    for symbol, market in markets.items():
        if market.funding_rate is None:
            continue
        apr = annualize_funding(market.funding_rate, 8)
        ranked.append((symbol, apr))
    ranked.sort(key=lambda x: x[1], reverse=True)
    return ranked


def validate_universe(symbols: list[str]) -> bool:
    """Validate symbol universe configuration."""
    return len(symbols) > 0 and len(symbols) <= settings.max_positions
