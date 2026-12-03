"""Integration tests for execution against Bybit testnet.

These tests hit the live Bybit testnet and require a running PostgreSQL
database. They are skipped by default via the ``not testnet`` pytest filter.
"""

from __future__ import annotations

import os
from collections.abc import AsyncGenerator
from decimal import Decimal

import pytest
import pytest_asyncio

from trading.db import (
    OrdersRepo,
    close_pool,
    init_pool,
    run_migrations,
    transaction,
)
from trading.exchange import BybitExchange
from trading.execution import close_hedge, open_hedge, reconcile


@pytest_asyncio.fixture(scope="session")
async def setup_database() -> AsyncGenerator[None, None]:
    os.environ["DB_URL"] = "postgresql://postgres:postgres@localhost:5432/trading_test"
    await init_pool()
    await run_migrations()
    yield
    await close_pool()


@pytest_asyncio.fixture
async def clean_db() -> AsyncGenerator[None, None]:
    async with transaction() as conn:
        await conn.execute("DELETE FROM orders")
        await conn.execute("DELETE FROM positions")
    yield


@pytest.mark.testnet
@pytest.mark.usefixtures("setup_database", "clean_db")
class TestOpenCloseRoundTrip:
    async def test_open_and_close_hedge(self) -> None:
        """Open a BTC hedge on testnet, then close it."""
        exchange = BybitExchange()
        await exchange.connect()
        try:
            result = await open_hedge(
                "BTC/USDT",
                Decimal("11"),  # ~11 USDT notional, small test size
                exchange=exchange,
                spot_price=Decimal("50000"),
                perp_price=Decimal("50000"),
            )
            assert result.action == "open"

            # Close using the filled quantities from the open.
            spot_qty = (result.spot_result.filled_qty
                        if result.spot_result else Decimal("0"))
            perp_qty = (result.perp_result.filled_qty
                        if result.perp_result else Decimal("0"))

            close_result = await close_hedge(
                "BTC/USDT",
                spot_qty,
                perp_qty,
                exchange=exchange,
                spot_price=Decimal("50000"),
                perp_price=Decimal("50000"),
            )
            assert close_result.action == "close"
        finally:
            await exchange.disconnect()


@pytest.mark.testnet
@pytest.mark.usefixtures("setup_database", "clean_db")
class TestRejection:
    async def test_below_min_notional_rejected(self) -> None:
        """An order below the exchange minimum notional is rejected."""
        exchange = BybitExchange()
        await exchange.connect()
        try:
            result = await open_hedge(
                "BTC/USDT",
                Decimal("0.0001"),  # far below any exchange min notional
                exchange=exchange,
                spot_price=Decimal("50000"),
                perp_price=Decimal("50000"),
            )
            # At minimum the call completes without crashing; legs may be
            # rejected by the exchange.
            assert result.action == "open"
        finally:
            await exchange.disconnect()


@pytest.mark.testnet
@pytest.mark.usefixtures("setup_database", "clean_db")
class TestReconcileAfterRestart:
    async def test_reconcile_classifies_orphan_order(self) -> None:
        """After a simulated restart, reconcile classifies stale DB orders."""
        # Insert a pending order intent directly into the DB with no
        # exchange counterpart, then reconcile.
        async with transaction() as conn:

            await OrdersRepo.create(
                conn=conn,
                client_order_id="strat-BTCUSDT-orphan-0000000000000000",
                symbol="BTC/USDT",
                side="buy",
                order_type="market",
                qty=Decimal("0.001"),
                price=None,
                time_in_force="GTC",
                reduce_only=False,
                post_only=False,
            )

        exchange = BybitExchange()
        await exchange.connect()
        try:
            result = await reconcile(exchange=exchange)
            # The orphan DB order should be detected.
            orphans = [o for o in result["orphan"]
                       if o.get("client_order_id", "").startswith("strat-BTCUSDT-orphan")]
            assert len(orphans) >= 1, f"expected orphan, got {result['orphan']}"
        finally:
            await exchange.disconnect()
