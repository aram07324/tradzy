"""Unit tests for alerts rate limiting and kill switch."""

from __future__ import annotations

import asyncio
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

from trading import alerts as alerts_module
from trading.alerts import alert_info, alert_warning
from trading.exchange import OrderSide, OrderType
from trading.killswitch import KillSwitch

_TWO_CALLS = 2


class TestAlertInfoRateLimiting:
    def test_info_alert_sent_once_then_rate_limited(self) -> None:
        alerts_module._info_rate_limit_state["last"] = 0.0

        with patch(
            "trading.alerts.send_telegram", new=AsyncMock(return_value=True)
        ) as mock_tg, patch(
            "trading.alerts.send_ntfy", new=AsyncMock(return_value=True)
        ) as mock_ntfy:
            asyncio.run(alert_info("first info alert"))
            assert mock_tg.call_count == 1
            assert mock_ntfy.call_count == 1

            # Second INFO alert within 5 min is rate limited
            mock_tg.reset_mock()
            mock_ntfy.reset_mock()
            asyncio.run(alert_info("second info alert"))
            assert mock_tg.call_count == 0
            assert mock_ntfy.call_count == 0

    def test_warning_alert_not_rate_limited(self) -> None:
        with patch(
            "trading.alerts.send_telegram", new=AsyncMock(return_value=True)
        ) as mock_tg, patch(
            "trading.alerts.send_ntfy", new=AsyncMock(return_value=True)
        ) as mock_ntfy:
            asyncio.run(alert_warning("warning one"))
            asyncio.run(alert_warning("warning two"))
            assert mock_tg.call_count == _TWO_CALLS
            assert mock_ntfy.call_count == _TWO_CALLS

    def test_info_after_window_sent(self) -> None:
        alerts_module._info_rate_limit_state["last"] = -600.0

        with patch(
            "trading.alerts.send_telegram", new=AsyncMock(return_value=True)
        ) as mock_tg, patch(
            "trading.alerts.send_ntfy", new=AsyncMock(return_value=True)
        ):
            asyncio.run(alert_info("info after window"))
            assert mock_tg.call_count == 1


class TestKillSwitchFlatten:
    def test_flatten_all_closes_long_and_short(self) -> None:
        ks = KillSwitch()
        exchange = MagicMock()
        long_pos = MagicMock()
        long_pos.is_open = True
        long_pos.size = Decimal("0.1")
        long_pos.side = OrderSide.BUY
        long_pos.symbol = "BTC/USDT"
        short_pos = MagicMock()
        short_pos.is_open = True
        short_pos.size = Decimal("0.2")
        short_pos.side = OrderSide.SELL
        short_pos.symbol = "ETH/USDT"
        closed_pos = MagicMock()
        closed_pos.is_open = False
        closed_pos.size = Decimal("0.5")

        exchange.fetch_positions = AsyncMock(
            return_value=[long_pos, short_pos, closed_pos]
        )
        exchange.place_order = AsyncMock()

        asyncio.run(ks.flatten_all(exchange))

        assert exchange.place_order.call_count == _TWO_CALLS
        long_call = [
            c for c in exchange.place_order.call_args_list
            if c.args[0].symbol == "BTC/USDT"
        ][0]
        assert long_call.args[0].side == OrderSide.SELL
        assert long_call.args[0].reduce_only is True
        assert long_call.args[0].order_type == OrderType.MARKET
        short_call = [
            c for c in exchange.place_order.call_args_list
            if c.args[0].symbol == "ETH/USDT"
        ][0]
        assert short_call.args[0].side == OrderSide.BUY
        assert short_call.args[0].reduce_only is True

    def test_flatten_all_skips_closed_positions(self) -> None:
        ks = KillSwitch()
        exchange = MagicMock()
        closed_pos = MagicMock()
        closed_pos.is_open = False
        closed_pos.size = Decimal("0.5")
        zero_pos = MagicMock()
        zero_pos.is_open = True
        zero_pos.size = Decimal("0")

        exchange.fetch_positions = AsyncMock(return_value=[closed_pos, zero_pos])
        exchange.place_order = AsyncMock()

        asyncio.run(ks.flatten_all(exchange))
        assert exchange.place_order.call_count == 0

    def test_cancel_all_cancels_orders(self) -> None:
        ks = KillSwitch()
        exchange = MagicMock()
        order1 = MagicMock()
        order1.order_id = "oid1"
        order1.symbol = "BTC/USDT"
        order2 = MagicMock()
        order2.order_id = "oid2"
        order2.symbol = "ETH/USDT"
        exchange.fetch_open_orders = AsyncMock(return_value=[order1, order2])
        exchange.cancel_order = AsyncMock(return_value=True)

        asyncio.run(ks.cancel_all(exchange))

        assert exchange.cancel_order.call_count == _TWO_CALLS
        cancel_symbols = [
            c.args[1] for c in exchange.cancel_order.call_args_list
        ]
        assert "BTC/USDT" in cancel_symbols
        assert "ETH/USDT" in cancel_symbols
