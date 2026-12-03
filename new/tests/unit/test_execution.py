"""Unit tests for the execution layer (execution.py)."""

from __future__ import annotations

from decimal import Decimal
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock, patch

import ccxt.async_support as ccxt
import pytest

from trading.db import OrdersRepo, PositionsRepo
from trading.exchange import (
    Exchange,
    OrderParams,
    OrderResult,
    OrderSide,
    OrderType,
)
from trading.execution import (
    _place_single,
    build_client_order_id,
    build_entry_orders,
    build_exit_orders,
    close_hedge,
    open_hedge,
    reconcile,
)

_CLIENT_ORDER_ID_PARTS = 4
_UUID_HEX_LEN = 32


class TestBuildClientOrderId:
    def test_format_strategy_symbol_ts_uuid(self) -> None:
        cid = build_client_order_id("BTC/USDT")
        assert cid.startswith("strat-BTCUSDT-")
        parts = cid.split("-")
        # strat, BTCUSDT, ts_ms, uuid
        assert len(parts) == _CLIENT_ORDER_ID_PARTS
        assert parts[2].isdigit()
        assert len(parts[3]) == _UUID_HEX_LEN  # uuid4 hex

    def test_uniqueness(self) -> None:
        assert build_client_order_id("BTC/USDT") != build_client_order_id("BTC/USDT")

    def test_symbol_slash_removed(self) -> None:
        assert build_client_order_id("BTC/USDT").startswith("strat-BTCUSDT-")
        assert build_client_order_id("BTC:USDT").startswith("strat-BTCUSDT-")


class TestBuildOrders:
    def test_entry_orders_market_reduce_only_false(self) -> None:
        plan = build_entry_orders(
            "BTC/USDT", Decimal("10000"), Decimal("50000"), Decimal("50100")
        )
        assert plan.spot_order.side == OrderSide.BUY
        assert plan.spot_order.order_type == OrderType.MARKET
        assert plan.spot_order.reduce_only is False
        assert plan.spot_order.post_only is False
        assert plan.perp_order.side == OrderSide.SELL
        assert plan.perp_order.order_type == OrderType.MARKET
        assert plan.perp_order.reduce_only is False
        assert cast(str, plan.spot_order.client_order_id).endswith("-spot")
        assert cast(str, plan.perp_order.client_order_id).endswith("-perp")

    def test_exit_orders_reduce_only_true(self) -> None:
        plan = build_exit_orders("BTC/USDT", Decimal("0.1"), Decimal("0.1"))
        assert plan.spot_order.side == OrderSide.SELL
        assert plan.spot_order.order_type == OrderType.MARKET
        assert plan.spot_order.reduce_only is True
        assert plan.perp_order.side == OrderSide.BUY
        assert plan.perp_order.order_type == OrderType.MARKET
        assert plan.perp_order.reduce_only is True


class TestPlaceSingle:
    async def test_insufficient_margin_rejected(self) -> None:
        conn: Any = MagicMock()

        with patch.object(OrdersRepo, "get_by_client_order_id", return_value=None), patch.object(
            OrdersRepo, "create", return_value=MagicMock()
        ), patch.object(OrdersRepo, "update_status", return_value=MagicMock()):
            exchange: Any = MagicMock(spec=Exchange)
            exchange.place_order = AsyncMock(side_effect=ccxt.InsufficientFunds("no money"))

            params = OrderParams(
                symbol="BTC/USDT",
                side=OrderSide.BUY,
                order_type=OrderType.MARKET,
                qty=Decimal("0.1"),
                client_order_id="cid-1",
            )
            result = await _place_single(exchange, conn, params)

        assert result.status == "rejected"

    async def test_network_error_raised(self) -> None:
        conn: Any = MagicMock()

        with patch.object(OrdersRepo, "get_by_client_order_id", return_value=None), patch.object(
            OrdersRepo, "create", return_value=MagicMock()
        ), patch.object(OrdersRepo, "update_status", return_value=MagicMock()):
            exchange: Any = MagicMock(spec=Exchange)
            exchange.place_order = AsyncMock(side_effect=ccxt.NetworkError("down"))

            params = OrderParams(
                symbol="BTC/USDT",
                side=OrderSide.BUY,
                order_type=OrderType.MARKET,
                qty=Decimal("0.1"),
                client_order_id="cid-1",
            )
            with pytest.raises(ccxt.NetworkError):
                await _place_single(exchange, conn, params)

    async def test_successful_fill_recorded(self) -> None:
        conn: Any = MagicMock()

        with patch.object(OrdersRepo, "get_by_client_order_id", return_value=None), patch.object(
            OrdersRepo, "create", return_value=MagicMock()
        ), patch.object(OrdersRepo, "update_status", return_value=MagicMock()):
            exchange: Any = MagicMock(spec=Exchange)
            exchange.place_order = AsyncMock(
                return_value=OrderResult(
                    order_id="oid-1",
                    client_order_id="cid-1",
                    symbol="BTC/USDT",
                    side=OrderSide.BUY,
                    qty=Decimal("0.1"),
                    price=Decimal("50000"),
                    status="filled",
                    filled_qty=Decimal("0.1"),
                    avg_price=Decimal("50000"),
                )
            )

            params = OrderParams(
                symbol="BTC/USDT",
                side=OrderSide.BUY,
                order_type=OrderType.MARKET,
                qty=Decimal("0.1"),
                client_order_id="cid-1",
            )
            result = await _place_single(exchange, conn, params)

        assert result.status == "filled"
        assert result.filled_qty == Decimal("0.1")


class TestOpenCloseHedge:
    async def test_open_hedge_parallel(self) -> None:
        conn: Any = MagicMock()

        with patch.object(OrdersRepo, "get_by_client_order_id", return_value=None), patch.object(
            OrdersRepo, "create", return_value=MagicMock()
        ), patch.object(OrdersRepo, "update_status", return_value=MagicMock()):
            exchange: Any = MagicMock(spec=Exchange)

            def make_result(side: OrderSide, status: str = "filled") -> OrderResult:
                return OrderResult(
                    order_id=f"oid-{side}",
                    client_order_id=f"cid-{side}",
                    symbol="BTC/USDT",
                    side=side,
                    qty=Decimal("0.1"),
                    price=Decimal("50000"),
                    status=status,
                    filled_qty=Decimal("0.1"),
                    avg_price=Decimal("50000"),
                )

            exchange.place_order = AsyncMock(
                side_effect=[
                    make_result(OrderSide.BUY),
                    make_result(OrderSide.SELL),
                ]
            )

            result = await open_hedge(
                "BTC/USDT", Decimal("10000"), exchange=exchange, conn=conn
            )

        assert result.action == "open"
        assert result.success is True
        assert result.spot_result is not None
        assert result.perp_result is not None

    async def test_close_hedge_reduce_only(self) -> None:
        conn: Any = MagicMock()

        with patch.object(OrdersRepo, "get_by_client_order_id", return_value=None), patch.object(
            OrdersRepo, "create", return_value=MagicMock()
        ), patch.object(OrdersRepo, "update_status", return_value=MagicMock()):
            exchange: Any = MagicMock(spec=Exchange)
            exchange.place_order = AsyncMock(
                side_effect=[
                    OrderResult(
                        order_id="oid-spot",
                        client_order_id="cid-spot",
                        symbol="BTC/USDT",
                        side=OrderSide.SELL,
                        qty=Decimal("0.1"),
                        price=Decimal("50000"),
                        status="filled",
                        filled_qty=Decimal("0.1"),
                        avg_price=Decimal("50000"),
                    ),
                    OrderResult(
                        order_id="oid-perp",
                        client_order_id="cid-perp",
                        symbol="BTC/USDT",
                        side=OrderSide.BUY,
                        qty=Decimal("0.1"),
                        price=Decimal("50000"),
                        status="filled",
                        filled_qty=Decimal("0.1"),
                        avg_price=Decimal("50000"),
                    ),
                ]
            )

            result = await close_hedge(
                "BTC/USDT", Decimal("0.1"), Decimal("0.1"), exchange=exchange, conn=conn
            )

        assert result.action == "close"
        assert result.success is True
        spot_call = exchange.place_order.call_args_list[0]
        perp_call = exchange.place_order.call_args_list[1]
        assert spot_call.args[0].reduce_only is True
        assert perp_call.args[0].reduce_only is True


class TestReconcile:
    async def test_adopt_flatten_orphan(self) -> None:
        conn: Any = MagicMock()

        db_positions = [
            MagicMock(
                symbol="BTC/USDT:USDT",
                side="long",
                size=Decimal("0.1"),
                entry_price=Decimal("50000"),
                mark_price=Decimal("50000"),
            )
        ]
        db_orders = [
            MagicMock(
                symbol="BTC/USDT",
                client_order_id="cid-orphan",
                side="buy",
                qty=Decimal("0.1"),
            )
        ]
        ex_positions = [
            MagicMock(
                symbol="ETH/USDT:USDT",
                side="short",
                size=Decimal("0.2"),
                entry_price=Decimal("3000"),
                mark_price=Decimal("3000"),
            )
        ]
        ex_orders: list[Any] = []

        with patch.object(PositionsRepo, "get_open", return_value=db_positions), patch.object(
            OrdersRepo, "get_open_orders", return_value=db_orders
        ):
            exchange: Any = MagicMock(spec=Exchange)
            exchange.fetch_positions = AsyncMock(return_value=ex_positions)
            exchange.fetch_open_orders = AsyncMock(return_value=ex_orders)

            result = await reconcile(exchange=exchange, conn=conn)

        assert len(result["adopt"]) == 1
        assert result["adopt"][0]["symbol"] == "ETH/USDT:USDT"
        assert len(result["flatten"]) == 1
        assert result["flatten"][0]["symbol"] == "BTC/USDT:USDT"
        assert len(result["orphan"]) == 1
        assert result["orphan"][0]["client_order_id"] == "cid-orphan"
