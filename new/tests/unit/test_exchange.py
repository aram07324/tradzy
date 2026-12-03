"""Unit tests for the exchange layer (exchange.py)."""

from __future__ import annotations

import time as _time
from decimal import Decimal
from typing import Any
from unittest.mock import MagicMock, patch

import ccxt.async_support as ccxt
import pytest

from trading.exchange import (
    BybitExchange,
    OrderSide,
    RateLimiter,
    _is_transient,
    retry_transient,
)

_TRANSIENT_ATTEMPTS = 3
_PERMANENT_ATTEMPTS = 1
_EXHAUST_ATTEMPTS = 2
_RATE_LIMITER_MS = 100
_RATE_LIMITER_ELAPSED_MS = 90
_NEXT_FUNDING_TIME = 12345


class TestIsTransient:
    def test_network_error_is_transient(self) -> None:
        assert _is_transient(ccxt.NetworkError("boom")) is True

    def test_rate_limit_is_transient(self) -> None:
        assert _is_transient(ccxt.RateLimitExceeded("boom")) is True

    def test_request_timeout_is_transient(self) -> None:
        assert _is_transient(ccxt.RequestTimeout("boom")) is True

    def test_exchange_not_available_is_transient(self) -> None:
        assert _is_transient(ccxt.ExchangeNotAvailable("boom")) is True

    def test_insufficient_funds_is_not_transient(self) -> None:
        assert _is_transient(ccxt.InsufficientFunds("boom")) is False

    def test_invalid_order_is_not_transient(self) -> None:
        assert _is_transient(ccxt.InvalidOrder("boom")) is False

    def test_generic_error_is_not_transient(self) -> None:
        assert _is_transient(ValueError("boom")) is False


class TestRetryTransient:
    async def test_retries_transient_then_succeeds(self) -> None:
        calls: dict[str, int] = {"n": 0}

        async def flaky() -> str:
            calls["n"] += 1
            if calls["n"] < _TRANSIENT_ATTEMPTS:
                raise ccxt.NetworkError("down")
            return "ok"

        result = await retry_transient(
            flaky,
            max_attempts=5,
            base_delay_ms=1,
            max_delay_ms=10,
            jitter_ms=0,
            venue="t",
        )
        assert result == "ok"
        assert calls["n"] == _TRANSIENT_ATTEMPTS

    async def test_raises_after_exhausting_attempts(self) -> None:
        calls: dict[str, int] = {"n": 0}

        async def always_fail() -> Any:
            calls["n"] += 1
            raise ccxt.NetworkError("down")

        with pytest.raises(ccxt.NetworkError):
            await retry_transient(
                always_fail,
                max_attempts=_EXHAUST_ATTEMPTS,
                base_delay_ms=1,
                max_delay_ms=10,
                jitter_ms=0,
                venue="t",
            )
        assert calls["n"] == _EXHAUST_ATTEMPTS

    async def test_does_not_retry_permanent_error(self) -> None:
        calls: dict[str, int] = {"n": 0}

        async def permanent_fail() -> Any:
            calls["n"] += 1
            raise ccxt.InsufficientFunds("no money")

        with pytest.raises(ccxt.InsufficientFunds):
            await retry_transient(permanent_fail, max_attempts=5, venue="t")
        assert calls["n"] == _PERMANENT_ATTEMPTS


class TestRateLimiter:
    async def test_enforces_min_interval(self) -> None:
        limiter = RateLimiter(min_interval_ms=_RATE_LIMITER_MS)
        t0 = _time.monotonic()
        await limiter.acquire()
        await limiter.acquire()
        elapsed = (_time.monotonic() - t0) * 1000
        assert elapsed >= _RATE_LIMITER_ELAPSED_MS


class TestBybitExchangeMapping:
    def test_map_ticker(self) -> None:
        ex = BybitExchange.__new__(BybitExchange)
        t = ex._map_ticker(
            "BTC/USDT",
            {
                "bid": "50000",
                "ask": "50001",
                "last": "50000.5",
                "fundingRate": "0.0001",
                "nextFundingTime": _NEXT_FUNDING_TIME,
            },
        )
        assert t.symbol == "BTC/USDT"
        assert t.bid == Decimal("50000")
        assert t.ask == Decimal("50001")
        assert t.last == Decimal("50000.5")
        assert t.funding_rate == Decimal("0.0001")
        assert t.next_funding_time == _NEXT_FUNDING_TIME

    def test_map_position_long(self) -> None:
        ex = BybitExchange.__new__(BybitExchange)
        p = ex._map_position(
            {
                "symbol": "BTC/USDT:USDT",
                "side": "long",
                "contracts": "0.1",
                "entryPrice": "50000",
                "markPrice": "51000",
                "unrealizedPnl": "100",
                "leverage": "3",
                "liquidationPrice": "49000",
                "isOpen": True,
            }
        )
        assert p.symbol == "BTC/USDT:USDT"
        assert p.side == OrderSide.BUY
        assert p.size == Decimal("0.1")
        assert p.entry_price == Decimal("50000")
        assert p.mark_price == Decimal("51000")
        assert p.unrealized_pnl == Decimal("100")
        assert p.leverage == Decimal("3")
        assert p.liquidation_price == Decimal("49000")
        assert p.is_open is True

    def test_map_position_short_no_liq(self) -> None:
        ex = BybitExchange.__new__(BybitExchange)
        p = ex._map_position(
            {
                "symbol": "BTC/USDT:USDT",
                "side": "short",
                "size": "0.2",
                "entryPrice": "50000",
                "markPrice": "49000",
                "unrealizedPnl": "-200",
                "leverage": "2",
                "liquidationPrice": 0,
                "isOpen": True,
            }
        )
        assert p.side == OrderSide.SELL
        assert p.liquidation_price is None

    def test_map_order_result(self) -> None:
        ex = BybitExchange.__new__(BybitExchange)
        r = ex._map_order_result(
            {
                "id": "12345",
                "clientOrderId": "strat-BTCUSDT-1-abc",
                "symbol": "BTC/USDT",
                "side": "buy",
                "amount": "0.001",
                "price": "50000",
                "status": "filled",
                "filled": "0.001",
                "average": "50000",
            }
        )
        assert r.order_id == "12345"
        assert r.client_order_id == "strat-BTCUSDT-1-abc"
        assert r.side == OrderSide.BUY
        assert r.qty == Decimal("0.001")
        assert r.price == Decimal("50000")
        assert r.status == "filled"
        assert r.filled_qty == Decimal("0.001")
        assert r.avg_price == Decimal("50000")


class TestBybitExchangeConnectDisconnect:
    @patch.object(BybitExchange, "_build", return_value=MagicMock())
    async def test_connect_and_disconnect(self, _mock_build: MagicMock) -> None:
        ex = BybitExchange()
        await ex.connect()
        assert ex._spot is not None
        assert ex._swap is not None
        await ex.disconnect()
        assert ex._spot is None
        assert ex._swap is None
