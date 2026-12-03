"""Unit tests for feature engineering (features.py) with known vectors."""

from __future__ import annotations

from decimal import Decimal

from trading.features import (
    annualized_funding_mean,
    annualized_realized_volatility,
    mark_index_basis_bps,
)


class TestAnnualizedFundingMean:
    def test_three_rates_8h_interval(self):
        # periods_per_year = 8760 / 8 = 1095
        rates = [Decimal("0.0001"), Decimal("0.0002"), Decimal("0.0003")]
        result = annualized_funding_mean(rates, 8)
        expected = (Decimal("0.0001") + Decimal("0.0002") + Decimal("0.0003")) / Decimal("3")
        expected = expected * (Decimal("8760") / Decimal("8"))
        assert result == expected

    def test_empty(self):
        assert annualized_funding_mean([], 8) == Decimal("0")

    def test_single_rate(self):
        result = annualized_funding_mean([Decimal("0.0001")], 8)
        assert result == Decimal("0.0001") * (Decimal("8760") / Decimal("8"))

    def test_non_positive_interval(self):
        assert annualized_funding_mean([Decimal("0.0001")], 0) == Decimal("0")
        assert annualized_funding_mean([Decimal("0.0001")], -1) == Decimal("0")


class TestAnnualizedRealizedVolatility:
    def test_constant_returns_zero_vol(self):
        assert annualized_realized_volatility([Decimal("0.01")] * 5, 365) == Decimal("0")

    def test_insufficient_data(self):
        assert annualized_realized_volatility([Decimal("0.01")], 365) == Decimal("0")
        assert annualized_realized_volatility([], 365) == Decimal("0")

    def test_two_returns_one_interval_year(self):
        # mean = 0, variance = (0.1^2 + -0.1^2) / 1 = 0.02
        result = annualized_realized_volatility(
            [Decimal("0.1"), Decimal("-0.1")],
            1,
        )
        assert result == (Decimal("0.02")).sqrt()

    def test_non_positive_intervals_per_year(self):
        assert annualized_realized_volatility([Decimal("0.1"), Decimal("-0.1")], 0) == Decimal("0")


class TestMarkIndexBasisBps:
    def test_mark_above_index(self):
        assert mark_index_basis_bps(Decimal("101"), Decimal("100")) == Decimal("100")

    def test_mark_equals_index(self):
        assert mark_index_basis_bps(Decimal("100"), Decimal("100")) == Decimal("0")

    def test_mark_below_index(self):
        assert mark_index_basis_bps(Decimal("99"), Decimal("100")) == Decimal("-100")

    def test_fractional_bps(self):
        # (100.5 - 100) / 100 * 10000 = 50 bps
        assert mark_index_basis_bps(Decimal("100.5"), Decimal("100")) == Decimal("50")

    def test_missing_mark(self):
        assert mark_index_basis_bps(None, Decimal("100")) is None

    def test_missing_index(self):
        assert mark_index_basis_bps(Decimal("100"), None) is None

    def test_zero_index(self):
        assert mark_index_basis_bps(Decimal("100"), Decimal("0")) is None
