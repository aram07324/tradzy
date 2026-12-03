"""Unit tests for sizing and risk (risk.py)."""

from __future__ import annotations

import asyncio
import os
from decimal import Decimal

import pytest
import pytest_asyncio
from hypothesis import given
from hypothesis import settings as hypothesis_settings
from hypothesis import strategies as st

from trading.config import settings
from trading.data import OrderSide, Position
from trading.db import close_pool, init_pool, run_migrations, transaction
from trading.risk import (
    check_daily_loss_halt,
    check_drawdown_halt,
    check_exposure_cap,
    check_liquidation_distance,
    check_margin_ratio_floor,
    check_position_cap,
    hedge_size,
    liquidation_distance_short,
    load_halt_state,
    margin_top_up,
    persist_halt_state,
)

# --- hedge_size ---


class TestHedgeSize:
    def test_equal_notional_both_legs(self):
        result = hedge_size(
            equity=Decimal("10000"),
            base_leverage=Decimal("2"),
            price=Decimal("50000"),
            lot_size=Decimal("0.001"),
            min_notional=Decimal("10"),
        )
        assert not result.skipped
        assert result.spot_qty == result.perp_qty
        assert result.notional == result.spot_qty * Decimal("50000")

    def test_skipped_below_min_notional(self):
        result = hedge_size(
            equity=Decimal("100"),
            base_leverage=Decimal("2"),
            price=Decimal("50000"),
            lot_size=Decimal("0.001"),
            min_notional=Decimal("10000"),
        )
        assert result.skipped is True
        assert result.notional == Decimal("0")
        assert result.spot_qty == Decimal("0")

    def test_capped_at_max_leverage(self):
        result = hedge_size(
            equity=Decimal("10000"),
            base_leverage=Decimal("100"),
            price=Decimal("50000"),
            lot_size=Decimal("0.001"),
            min_notional=Decimal("10"),
        )
        assert not result.skipped
        assert result.notional <= settings.max_leverage * Decimal("10000")

    def test_floored_to_lot_size(self):
        result = hedge_size(
            equity=Decimal("10000"),
            base_leverage=Decimal("2"),
            price=Decimal("50000"),
            lot_size=Decimal("0.01"),
            min_notional=Decimal("10"),
        )
        assert result.spot_qty == result.perp_qty
        multiple = result.spot_qty / Decimal("0.01")
        assert multiple == multiple.to_integral_value()

    def test_non_positive_input_skipped(self):
        kw = {
            "lot_size": Decimal("0.001"),
            "min_notional": Decimal("10"),
        }
        assert hedge_size(Decimal("0"), Decimal("2"), Decimal("50000"), **kw).skipped
        assert hedge_size(Decimal("10000"), Decimal("0"), Decimal("50000"), **kw).skipped
        assert hedge_size(Decimal("10000"), Decimal("2"), Decimal("0"), **kw).skipped


# --- hypothesis property tests ---


def _hedge_args(
    equity,
    base_leverage,
    price,
    lot_size,
    min_notional,
):
    return hedge_size(equity, base_leverage, price, lot_size, min_notional)


@given(
    equity=st.decimals(min_value=1, max_value=Decimal("1000000"), allow_nan=False),
    base_leverage=st.decimals(min_value=Decimal("0.1"), max_value=Decimal("10"), allow_nan=False),
    price=st.decimals(min_value=1, max_value=Decimal("100000"), allow_nan=False),
    lot_size=st.decimals(min_value=Decimal("0.001"), max_value=Decimal("1"), allow_nan=False),
    min_notional=st.decimals(min_value=Decimal("0"), max_value=Decimal("1000"), allow_nan=False),
)
@hypothesis_settings(max_examples=200, deadline=None)
def test_hedge_size_notional_never_exceeds_cap(  # noqa: PLR0913
    equity,
    base_leverage,
    price,
    lot_size,
    min_notional,
):
    """Executed notional never exceeds equity * max_leverage."""
    result = _hedge_args(equity, base_leverage, price, lot_size, min_notional)
    if not result.skipped:
        assert result.notional <= equity * settings.max_leverage + Decimal("0.01")


@given(
    equity=st.decimals(min_value=1, max_value=Decimal("1000000"), allow_nan=False),
    base_leverage=st.decimals(min_value=Decimal("0.1"), max_value=Decimal("10"), allow_nan=False),
    price=st.decimals(min_value=1, max_value=Decimal("100000"), allow_nan=False),
    lot_size=st.decimals(min_value=Decimal("0.001"), max_value=Decimal("1"), allow_nan=False),
    min_notional=st.decimals(min_value=Decimal("0"), max_value=Decimal("1000"), allow_nan=False),
)
@hypothesis_settings(max_examples=200, deadline=None)
def test_hedge_size_lot_rounding_never_exceeds_notional(  # noqa: PLR0913
    equity,
    base_leverage,
    price,
    lot_size,
    min_notional,
):
    """Floored quantity times price never exceeds the capped target notional."""
    result = _hedge_args(equity, base_leverage, price, lot_size, min_notional)
    if not result.skipped:
        executed = result.spot_qty * price
        cap = min(equity * base_leverage, equity * settings.max_leverage)
        assert executed <= cap + Decimal("0.01")


@given(
    e1=st.decimals(min_value=1, max_value=Decimal("1000000"), allow_nan=False),
    e2=st.decimals(min_value=1, max_value=Decimal("1000000"), allow_nan=False),
    base_leverage=st.decimals(min_value=Decimal("0.1"), max_value=Decimal("10"), allow_nan=False),
    price=st.decimals(min_value=1, max_value=Decimal("100000"), allow_nan=False),
    lot_size=st.decimals(min_value=Decimal("0.001"), max_value=Decimal("1"), allow_nan=False),
    min_notional=st.decimals(min_value=Decimal("0"), max_value=Decimal("100"), allow_nan=False),
)
@hypothesis_settings(max_examples=200, deadline=None)
def test_hedge_size_monotonic_in_equity(  # noqa: PLR0913,PLR0917
    e1,
    e2,
    base_leverage,
    price,
    lot_size,
    min_notional,
):
    """Notional is monotonic non-decreasing in equity."""
    if e1 > e2:
        e1, e2 = e2, e1
    r1 = _hedge_args(e1, base_leverage, price, lot_size, min_notional)
    r2 = _hedge_args(e2, base_leverage, price, lot_size, min_notional)
    if not r1.skipped and not r2.skipped:
        assert r2.notional >= r1.notional


# --- liquidation_distance_short ---


class TestLiquidationDistanceShort:
    def test_short_leg_distance(self):
        distance = liquidation_distance_short(Decimal("50000"), Decimal("55000"))
        assert distance == Decimal("0.10")

    def test_liq_at_mark(self):
        distance = liquidation_distance_short(Decimal("50000"), Decimal("50000"))
        assert distance == Decimal("0")

    def test_zero_mark(self):
        distance = liquidation_distance_short(Decimal("0"), Decimal("55000"))
        assert distance == Decimal("0")


# --- margin_top_up ---


class TestMarginTopUp:
    def test_at_floor_no_top_up(self):
        # equity/used_margin = 10 >= floor 0.10 -> no top up
        top_up = margin_top_up(Decimal("10000"), Decimal("1000"), Decimal("0.10"))
        assert top_up == Decimal("0")

    def test_top_up_below_floor(self):
        # equity/used_margin = 0.05 < floor 0.10 -> top_up = 10000
        top_up = margin_top_up(Decimal("10000"), Decimal("200000"), Decimal("0.10"))
        assert top_up == Decimal("10000")

    def test_zero_equity(self):
        top_up = margin_top_up(Decimal("0"), Decimal("100"), Decimal("0.10"))
        assert top_up == Decimal("0")


# --- risk checks ---


class TestExposureCap:
    def test_at_cap_fails(self):
        result = check_exposure_cap(settings.max_total_exposure)
        assert result.passed is False
        assert result.reason == "exposure_cap"

    def test_above_cap_fails(self):
        result = check_exposure_cap(settings.max_total_exposure + Decimal("1"))
        assert result.passed is False

    def test_below_cap_passes(self):
        result = check_exposure_cap(settings.max_total_exposure - Decimal("1"))
        assert result.passed is True


class TestPositionCap:
    def test_at_cap_fails(self):
        result = check_position_cap(settings.max_positions)
        assert result.passed is False
        assert result.reason == "position_cap"

    def test_above_cap_fails(self):
        result = check_position_cap(settings.max_positions + 1)
        assert result.passed is False

    def test_below_cap_passes(self):
        result = check_position_cap(settings.max_positions - 1)
        assert result.passed is True


class TestMarginRatioFloor:
    def test_at_floor_passes(self):
        result = check_margin_ratio_floor(Decimal("10000"), Decimal("1000"))
        assert result.passed is True

    def test_below_floor_fails(self):
        # equity/used_margin = 0.05 < floor 0.10 -> fail
        result = check_margin_ratio_floor(Decimal("10000"), Decimal("200000"))
        assert result.passed is False
        assert result.reason == "margin_ratio_floor"
        assert "top_up" in (result.details or {})

    def test_zero_equity_fails(self):
        result = check_margin_ratio_floor(Decimal("0"), Decimal("100"))
        assert result.passed is False

    def test_zero_used_margin_passes(self):
        result = check_margin_ratio_floor(Decimal("10000"), Decimal("0"))
        assert result.passed is True


class TestDailyLossHalt:
    def test_at_limit_fails(self):
        equity = Decimal("100000")
        loss = -equity * settings.daily_loss_halt
        result = check_daily_loss_halt(loss, equity)
        assert result.passed is False
        assert result.reason == "daily_loss_halt"

    def test_below_limit_passes(self):
        equity = Decimal("100000")
        loss = -equity * settings.daily_loss_halt / Decimal("2")
        assert check_daily_loss_halt(loss, equity).passed is True


class TestDrawdownHalt:
    def test_at_limit_fails(self):
        peak = Decimal("100000")
        current = peak * (Decimal("1") - settings.drawdown_halt)
        result = check_drawdown_halt(current, peak)
        assert result.passed is False
        assert result.reason == "drawdown_halt"

    def test_below_limit_passes(self):
        peak = Decimal("100000")
        current = peak * (Decimal("1") - settings.drawdown_halt / Decimal("2"))
        assert check_drawdown_halt(current, peak).passed is True


class TestLiquidationDistanceCheck:
    def _position(self, liq_price, side="short"):
        return Position(
            symbol="BTC/USDT",
            side=OrderSide.SELL if side == "short" else OrderSide.BUY,
            size=Decimal("0.1"),
            entry_price=Decimal("50000"),
            mark_price=Decimal("50000"),
            unrealized_pnl=Decimal("0"),
            leverage=Decimal("3"),
            liquidation_price=liq_price,
        )

    def test_liq_distance_below_min_fails(self):
        pos = self._position(Decimal("55000"))
        result = check_liquidation_distance(pos, Decimal("50000"))
        assert result.passed is False
        assert result.reason == "liquidation_too_close"

    def test_liq_distance_above_min_passes(self):
        pos = self._position(Decimal("60000"))
        result = check_liquidation_distance(pos, Decimal("50000"))
        assert result.passed is True

    def test_no_liq_price_fails(self):
        pos = self._position(None)
        result = check_liquidation_distance(pos, Decimal("50000"))
        assert result.passed is False
        assert result.reason == "no_liquidation_price"


# --- halt persistence ---


@pytest_asyncio.fixture(scope="session")
def event_loop():
    loop = asyncio.get_event_loop_policy().new_event_loop()
    yield loop
    loop.close()


@pytest_asyncio.fixture(scope="session")
async def setup_database():
    os.environ["DB_URL"] = "postgresql://postgres:postgres@localhost:5432/trading_test"
    await init_pool()
    await run_migrations()
    yield
    await close_pool()


@pytest_asyncio.fixture
async def clean_db():
    async with transaction() as conn:
        await conn.execute("DELETE FROM heartbeats")
    yield


@pytest.mark.usefixtures("setup_database", "clean_db")
class TestHaltPersistence:
    async def test_persist_and_load_halt_state(self):
        async with transaction() as conn:
            await persist_halt_state(conn, True, "daily_loss", "daily limit breached")
            halted, reason, message = await load_halt_state(conn)
            assert halted is True
            assert reason == "daily_loss"
            assert message == "daily limit breached"

    async def test_load_halt_state_cleared(self):
        async with transaction() as conn:
            await persist_halt_state(conn, True, "drawdown", "drawdown breached")
            await persist_halt_state(conn, False, None, "manual clear")
            halted, reason, message = await load_halt_state(conn)
            assert halted is False
            assert reason is None
            assert message == "manual clear"

    async def test_load_halt_state_none_when_never_recorded(self):
        async with transaction() as conn:
            halted, reason, message = await load_halt_state(conn)
            assert halted is False
            assert reason is None
            assert message is None
