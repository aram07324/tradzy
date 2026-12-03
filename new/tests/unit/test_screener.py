"""Unit tests for entry/exit scoring (screener.py)."""

from __future__ import annotations

from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from trading.config import settings
from trading.screener import (
    PositionState,
    SymbolState,
    entry_signal,
    exit_signal,
    net_hurdle,
)


def _state(**overrides) -> SymbolState:
    base = {
        "symbol": "BTC/USDT",
        "mean_annualized_funding_3d": Decimal("0.50"),
        "mark_index_basis": Decimal("0.0002"),
        "liq_distance": Decimal("0.20"),
        "has_position": False,
        "position_count": 0,
        "halt_active": False,
    }
    base.update(overrides)
    return SymbolState(**base)


def _pos_state(**overrides) -> PositionState:
    base = {
        "symbol": "BTC/USDT",
        "annualized_funding": Decimal("0.08"),
        "consecutive_settlements_below_hurdle": 0,
        "funding_rate": Decimal("0.0001"),
        "liq_distance": Decimal("0.20"),
        "total_exposure": Decimal("50000"),
    }
    base.update(overrides)
    return PositionState(**base)


class TestEntrySignal:
    @pytest.mark.parametrize(
        "override,expected",
        [
            # All conditions satisfied -> enter.
            ({}, True),
            # Halt active -> block.
            ({"halt_active": True}, False),
            # Existing position -> block.
            ({"has_position": True}, False),
            # Position count at max -> block.
            ({"position_count": 2}, False),
            # Mark-index basis not positive -> block.
            ({"mark_index_basis": Decimal("0")}, False),
            ({"mark_index_basis": Decimal("-0.0001")}, False),
            # Liquidation distance at/below min -> block.
            ({"liq_distance": Decimal("0.15")}, False),
            ({"liq_distance": Decimal("0.10")}, False),
            # Net funding below hurdle -> block.
            ({"mean_annualized_funding_3d": Decimal("0.40")}, False),
        ],
    )
    def test_entry_signal_table(self, override, expected):
        assert entry_signal(_state(**override)) is expected

    def test_entry_signal_net_funding_uses_config(self):
        """Verify entry uses funding_hurdle_apr from config (no literals)."""
        state = _state(mean_annualized_funding_3d=Decimal("0.50"))
        fee_hurdle = net_hurdle(
            state.mean_annualized_funding_3d,
            settings.fee_round_trip_pct,
            settings.expected_hold_days,
        )
        net = state.mean_annualized_funding_3d - fee_hurdle
        assert entry_signal(state) is (net > settings.funding_hurdle_apr)


class TestExitSignal:
    @pytest.mark.parametrize(
        "override,expected",
        [
            # No exit condition -> None.
            ({}, None),
            # Negative funding -> funding_negative.
            ({"funding_rate": Decimal("-0.0001")}, "funding_negative"),
            # 2 consecutive settlements below hurdle -> funding_below_hurdle.
            ({"consecutive_settlements_below_hurdle": 2}, "funding_below_hurdle"),
            ({"consecutive_settlements_below_hurdle": 5}, "funding_below_hurdle"),
            # Liquidation distance below min -> liquidation_risk.
            ({"liq_distance": Decimal("0.10")}, "liquidation_risk"),
            ({"liq_distance": Decimal("0.149999")}, "liquidation_risk"),
            # Exposure at cap -> exposure_cap.
            ({"total_exposure": settings.max_total_exposure}, "exposure_cap"),
            ({"total_exposure": Decimal("200000")}, "exposure_cap"),
            # Priority: funding_negative wins over below_hurdle.
            (
                {
                    "funding_rate": Decimal("-0.0001"),
                    "consecutive_settlements_below_hurdle": 2,
                },
                "funding_negative",
            ),
        ],
    )
    def test_exit_signal_table(self, override, expected):
        assert exit_signal(_pos_state(**override)) == expected


class TestNetHurdle:
    def test_positive_values(self):
        assert net_hurdle(Decimal("0.10"), Decimal("0.001"), 1) > Decimal("0")

    def test_hold_days_zero_returns_gross(self):
        assert net_hurdle(Decimal("0.10"), Decimal("0.001"), 0) == Decimal("0.10")
        assert net_hurdle(Decimal("0.10"), Decimal("0.001"), -5) == Decimal("0.10")

    @given(
        gross=st.decimals(min_value=0, max_value=Decimal("1"), allow_nan=False),
        fee=st.decimals(min_value=0, max_value=Decimal("0.01"), allow_nan=False),
        days1=st.integers(min_value=1, max_value=30),
        days2=st.integers(min_value=1, max_value=30),
    )
    def test_monotonically_decreasing_in_hold_days(self, gross, fee, days1, days2):
        """net_hurdle is monotonically decreasing in expected_hold_days."""
        if days1 < days2:
            assert net_hurdle(gross, fee, days1) >= net_hurdle(gross, fee, days2)
        elif days1 > days2:
            assert net_hurdle(gross, fee, days1) <= net_hurdle(gross, fee, days2)

    def test_explicit_decreasing_sequence(self):
        gross = Decimal("0.10")
        fee = Decimal("0.002")
        days = [1, 2, 3, 7, 14, 30, 90, 365]
        values = [net_hurdle(gross, fee, d) for d in days]
        assert all(values[i] >= values[i + 1] for i in range(len(values) - 1))
        # Strictly decreases while hold days grow.
        assert all(values[i] > values[i + 1] for i in range(len(values) - 1))
