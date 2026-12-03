"""Unit tests for market data validators (data.py)."""

from __future__ import annotations

from decimal import Decimal

import pytest

from trading.data import (
    DataError,
    timeframe_to_ms,
    validate_funding_history,
    validate_funding_interval,
    validate_mark_index_basis,
    validate_no_gaps,
    validate_ohlcv,
    validate_order_book_top,
    validate_positive_price,
    validate_ticker,
    validate_timestamps_monotonic,
    validate_volume_positive,
)


class TestValidateFundingInterval:
    def test_valid_hours(self):
        assert validate_funding_interval(8) == 8

    def test_valid_milliseconds_normalized_to_hours(self):
        # 8 hours in ms
        assert validate_funding_interval(28_800_000) == 8

    def test_missing(self):
        with pytest.raises(DataError) as exc:
            validate_funding_interval(None)
        assert exc.value.code == "missing_funding_interval"

    def test_zero(self):
        with pytest.raises(DataError) as exc:
            validate_funding_interval(0)
        assert exc.value.code == "invalid_funding_interval"

    def test_negative(self):
        with pytest.raises(DataError) as exc:
            validate_funding_interval(-1)
        assert exc.value.code == "invalid_funding_interval"

    def test_unparseable(self):
        with pytest.raises(DataError) as exc:
            validate_funding_interval("not-a-number")
        assert exc.value.code == "invalid_funding_interval"


class TestValidateTimestampsMonotonic:
    def test_increasing_ok(self):
        validate_timestamps_monotonic([0, 1000, 2000])

    def test_single_ok(self):
        validate_timestamps_monotonic([42])

    def test_empty_ok(self):
        validate_timestamps_monotonic([])

    def test_equal_timestamps_rejected(self):
        with pytest.raises(DataError) as exc:
            validate_timestamps_monotonic([1000, 1000])
        assert exc.value.code == "non_monotonic_timestamps"

    def test_decreasing_rejected(self):
        with pytest.raises(DataError) as exc:
            validate_timestamps_monotonic([2000, 1000])
        assert exc.value.code == "non_monotonic_timestamps"


class TestValidateNoGaps:
    interval_ms = 28_800_000  # 8 hours

    def test_exact_interval_ok(self):
        validate_no_gaps([0, self.interval_ms, 2 * self.interval_ms], self.interval_ms)

    def test_single_ok(self):
        validate_no_gaps([0], self.interval_ms)

    def test_gap_beyond_interval_rejected(self):
        with pytest.raises(DataError) as exc:
            validate_no_gaps([0, 2 * self.interval_ms], self.interval_ms)
        assert exc.value.code == "timestamp_gap"


class TestValidatePositivePrice:
    def test_positive_ok(self):
        validate_positive_price(Decimal("50000"), "price")

    def test_zero_rejected(self):
        with pytest.raises(DataError) as exc:
            validate_positive_price(Decimal("0"), "price")
        assert exc.value.code == "non_positive_price"

    def test_negative_rejected(self):
        with pytest.raises(DataError) as exc:
            validate_positive_price(Decimal("-1"), "price")
        assert exc.value.code == "non_positive_price"

    def test_none_rejected(self):
        with pytest.raises(DataError) as exc:
            validate_positive_price(None, "price")
        assert exc.value.code == "non_positive_price"


class TestValidateMarkIndexBasis:
    def test_both_present_ok(self):
        validate_mark_index_basis(Decimal("50100"), Decimal("50000"))

    def test_missing_mark_rejected(self):
        with pytest.raises(DataError) as exc:
            validate_mark_index_basis(None, Decimal("50000"))
        assert exc.value.code == "missing_mark_price"

    def test_missing_index_rejected(self):
        with pytest.raises(DataError) as exc:
            validate_mark_index_basis(Decimal("50100"), None)
        assert exc.value.code == "missing_index_price"

    def test_zero_index_rejected(self):
        with pytest.raises(DataError) as exc:
            validate_mark_index_basis(Decimal("50100"), Decimal("0"))
        assert exc.value.code == "non_positive_price"


class TestValidateVolumePositive:
    def test_positive_ok(self):
        validate_volume_positive(Decimal("10"))

    def test_zero_rejected(self):
        with pytest.raises(DataError) as exc:
            validate_volume_positive(Decimal("0"))
        assert exc.value.code == "non_positive_volume"

    def test_none_rejected(self):
        with pytest.raises(DataError) as exc:
            validate_volume_positive(None)
        assert exc.value.code == "non_positive_volume"


class TestValidateFundingHistory:
    base = [
        {
            "timestamp": 0,
            "fundingRate": "0.0001",
            "markPrice": "50000",
            "fundingInterval": 8,
        },
        {
            "timestamp": 28_800_000,
            "fundingRate": "0.0002",
            "markPrice": "50100",
            "fundingInterval": 8,
        },
    ]

    def test_valid_history(self):
        points = validate_funding_history(self.base, "BTC/USDT")
        assert len(points) == 2
        assert points[0].funding_interval_hours == 8
        assert points[0].funding_rate == Decimal("0.0001")
        assert points[0].mark_price == Decimal("50000")

    def test_empty_history(self):
        assert validate_funding_history([], "BTC/USDT") == []

    def test_non_monotonic_rejected(self):
        bad = [
            dict(self.base[0], timestamp=28_800_000),
            dict(self.base[1], timestamp=0),
        ]
        with pytest.raises(DataError) as exc:
            validate_funding_history(bad, "BTC/USDT")
        assert exc.value.code == "non_monotonic_timestamps"

    def test_gap_beyond_interval_rejected(self):
        bad = [
            dict(self.base[0], timestamp=0),
            dict(self.base[1], timestamp=57_600_000),  # 16h gap > 8h interval
        ]
        with pytest.raises(DataError) as exc:
            validate_funding_history(bad, "BTC/USDT")
        assert exc.value.code == "timestamp_gap"

    def test_missing_interval_rejected(self):
        bad = [
            dict(self.base[0], fundingInterval=None),
            dict(self.base[1]),
        ]
        with pytest.raises(DataError) as exc:
            validate_funding_history(bad, "BTC/USDT")
        assert exc.value.code == "missing_funding_interval"


class TestValidateTicker:
    raw = {
        "timestamp": 1000,
        "bid": "50000",
        "ask": "50001",
        "last": "50000.5",
        "markPrice": "50000",
        "indexPrice": "49990",
        "fundingRate": "0.0001",
        "fundingInterval": 8,
    }

    def test_valid_ticker(self):
        ticker = validate_ticker(self.raw, "BTC/USDT")
        assert ticker.symbol == "BTC/USDT"
        assert ticker.mark_price == Decimal("50000")
        assert ticker.index_price == Decimal("49990")
        assert ticker.bid == Decimal("50000")
        assert ticker.ask == Decimal("50001")

    def test_missing_mark_rejected(self):
        bad = dict(self.raw, markPrice=None)
        with pytest.raises(DataError) as exc:
            validate_ticker(bad, "BTC/USDT")
        assert exc.value.code == "missing_mark_price"

    def test_missing_index_rejected(self):
        bad = dict(self.raw, indexPrice=None)
        with pytest.raises(DataError) as exc:
            validate_ticker(bad, "BTC/USDT")
        assert exc.value.code == "missing_index_price"

    def test_non_positive_bid_rejected(self):
        bad = dict(self.raw, bid="0")
        with pytest.raises(DataError) as exc:
            validate_ticker(bad, "BTC/USDT")
        assert exc.value.code == "non_positive_price"


class TestValidateOrderBookTop:
    raw = {"timestamp": 1000, "bids": [["50000", "1"]], "asks": [["50001", "1"]]}

    def test_valid_order_book(self):
        top = validate_order_book_top(self.raw, "BTC/USDT")
        assert top.bid == Decimal("50000")
        assert top.ask == Decimal("50001")

    def test_empty_order_book_rejected(self):
        with pytest.raises(DataError) as exc:
            validate_order_book_top({"timestamp": 1000, "bids": [], "asks": []}, "BTC/USDT")
        assert exc.value.code == "empty_order_book"


class TestValidateOHLCV:
    def _candle(self, ts, close="50000", volume="10"):
        return [ts, "49900", "50100", "49800", close, volume]

    def test_valid_ohlcv(self):
        candles = validate_ohlcv(
            [self._candle(0), self._candle(60_000)],
            "BTC/USDT",
            "1m",
        )
        assert len(candles) == 2
        assert candles[0].close == Decimal("50000")
        assert candles[1].volume == Decimal("10")

    def test_non_positive_close_rejected(self):
        with pytest.raises(DataError) as exc:
            validate_ohlcv([self._candle(0, close="0")], "BTC/USDT", "1m")
        assert exc.value.code == "non_positive_price"

    def test_zero_volume_rejected(self):
        with pytest.raises(DataError) as exc:
            validate_ohlcv([self._candle(0, volume="0")], "BTC/USDT", "1m")
        assert exc.value.code == "non_positive_volume"

    def test_gap_rejected(self):
        # interval 1m = 60000ms; gap of 120000 > 60000
        with pytest.raises(DataError) as exc:
            validate_ohlcv([self._candle(0), self._candle(120_000)], "BTC/USDT", "1m")
        assert exc.value.code == "timestamp_gap"


class TestTimeframeToMs:
    def test_minute(self):
        assert timeframe_to_ms("1m") == 60_000

    def test_hour(self):
        assert timeframe_to_ms("1h") == 3_600_000

    def test_day(self):
        assert timeframe_to_ms("1d") == 86_400_000

    def test_invalid_rejected(self):
        with pytest.raises(DataError) as exc:
            timeframe_to_ms("1x")
        assert exc.value.code == "invalid_timeframe"
