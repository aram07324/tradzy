"""Integration tests for database repositories."""

from __future__ import annotations

import asyncio
from decimal import Decimal

import pytest_asyncio

from trading.db import (
    EquityRepo,
    FillsRepo,
    LegsRepo,
    OrdersRepo,
    PositionsRepo,
    close_pool,
    init_pool,
    transaction,
)


@pytest_asyncio.fixture(scope="session")
def event_loop():
    """Create event loop for async tests."""
    loop = asyncio.get_event_loop_policy().new_event_loop()
    yield loop
    loop.close()


@pytest_asyncio.fixture(scope="session", autouse=True)
async def setup_database():
    """Initialize database pool and run migrations."""
    # Override settings for test database
    import os
    os.environ["DB_URL"] = "postgresql://postgres:postgres@localhost:5432/trading_test"

    await init_pool()
    # Run migrations
    from trading.db import run_migrations
    await run_migrations()
    yield
    await close_pool()


@pytest_asyncio.fixture
async def clean_db():
    """Clean database before each test."""
    async with transaction() as conn:
        # Delete in reverse dependency order
        await conn.execute("DELETE FROM fills")
        await conn.execute("DELETE FROM legs")
        await conn.execute("DELETE FROM positions")
        await conn.execute("DELETE FROM orders")
        await conn.execute("DELETE FROM equity_snapshots")
        await conn.execute("DELETE FROM events")
        await conn.execute("DELETE FROM heartbeats")
    yield


class TestOrdersRepo:
    """Tests for OrdersRepo."""

    async def test_create_and_get_order(self, clean_db):
        """Test creating and retrieving an order."""
        async with transaction() as conn:
            order = await OrdersRepo.create(
                conn,
                client_order_id="test-order-123",
                symbol="BTC/USDT",
                side="buy",
                order_type="limit",
                qty=Decimal("0.1"),
                price=Decimal("50000"),
                time_in_force="GTC",
                reduce_only=False,
                post_only=True,
            )

            assert order.client_order_id == "test-order-123"
            assert order.symbol == "BTC/USDT"
            assert order.side == "buy"
            assert order.qty == Decimal("0.1")
            assert order.status == "pending"

            # Retrieve by client_order_id
            retrieved = await OrdersRepo.get_by_client_order_id(conn, "test-order-123")
            assert retrieved is not None
            assert retrieved.id == order.id
            assert retrieved.client_order_id == "test-order-123"

    async def test_update_order_status(self, clean_db):
        """Test updating order status."""
        async with transaction() as conn:
            await OrdersRepo.create(
                conn,
                client_order_id="test-order-456",
                symbol="ETH/USDT",
                side="sell",
                order_type="market",
                qty=Decimal("1.0"),
                price=None,
                time_in_force="IOC",
                reduce_only=True,
                post_only=False,
            )

            updated = await OrdersRepo.update_status(
                conn,
                client_order_id="test-order-456",
                status="filled",
                filled_qty=Decimal("1.0"),
                avg_price=Decimal("3000"),
                exchange_order_id="exch-123",
            )

            assert updated is not None
            assert updated.status == "filled"
            assert updated.filled_qty == Decimal("1.0")
            assert updated.avg_price == Decimal("3000")
            assert updated.exchange_order_id == "exch-123"
            assert updated.filled_at is not None

    async def test_get_open_orders(self, clean_db):
        """Test retrieving open orders."""
        async with transaction() as conn:
            await OrdersRepo.create(
                conn, "open-1", "BTC/USDT", "buy", "limit", Decimal("0.1"), Decimal("50000"),
                "GTC", False, True
            )
            await OrdersRepo.create(
                conn, "open-2", "BTC/USDT", "sell", "limit", Decimal("0.1"), Decimal("51000"),
                "GTC", False, True
            )
            # Create a filled order (should not appear in open)
            await OrdersRepo.create(
                conn, "filled-1", "BTC/USDT", "buy", "limit", Decimal("0.1"), Decimal("49000"),
                "GTC", False, True
            )
            await OrdersRepo.update_status(conn, "filled-1", "filled", filled_qty=Decimal("0.1"))

            open_orders = await OrdersRepo.get_open_orders(conn, "BTC/USDT")
            assert len(open_orders) == 2
            assert all(o.status in ("pending", "open", "partial") for o in open_orders)


class TestFillsRepo:
    """Tests for FillsRepo."""

    async def test_create_fill(self, clean_db):
        """Test creating a fill record."""
        async with transaction() as conn:
            # First create an order
            order = await OrdersRepo.create(
                conn, "fill-test-1", "BTC/USDT", "buy", "limit", Decimal("0.1"), Decimal("50000"),
                "GTC", False, True
            )

            fill = await FillsRepo.create(
                conn,
                order_id=order.id,
                client_order_id="fill-test-1",
                symbol="BTC/USDT",
                side="buy",
                qty=Decimal("0.1"),
                price=Decimal("50000"),
                fee=Decimal("5"),
                fee_currency="USDT",
                trade_id="trade-123",
                trade_time=asyncio.get_event_loop().time(),
                is_maker=True,
            )

            assert fill.order_id == order.id
            assert fill.trade_id == "trade-123"
            assert fill.is_maker is True

    async def test_get_fills_by_order(self, clean_db):
        """Test retrieving fills for an order."""
        async with transaction() as conn:
            order = await OrdersRepo.create(
                conn, "fill-test-2", "BTC/USDT", "buy", "limit", Decimal("0.2"), Decimal("50000"),
                "GTC", False, True
            )

            await FillsRepo.create(
                conn, order.id, "fill-test-2", "BTC/USDT", "buy",
                Decimal("0.1"), Decimal("50000"), Decimal("5"), "USDT",
                "trade-1", 1234567890, True
            )
            await FillsRepo.create(
                conn, order.id, "fill-test-2", "BTC/USDT", "buy",
                Decimal("0.1"), Decimal("50001"), Decimal("5"), "USDT",
                "trade-2", 1234567891, False
            )

            fills = await FillsRepo.get_by_order_id(conn, order.id)
            assert len(fills) == 2
            assert sum(f.qty for f in fills) == Decimal("0.2")


class TestPositionsRepo:
    """Tests for PositionsRepo."""

    async def test_upsert_position(self, clean_db):
        """Test creating and updating a position."""
        async with transaction() as conn:
            # Create position
            pos = await PositionsRepo.upsert(
                conn,
                symbol="BTC/USDT",
                side="long",
                size=Decimal("0.5"),
                entry_price=Decimal("50000"),
                mark_price=Decimal("51000"),
                unrealized_pnl=Decimal("500"),
                realized_pnl=Decimal("0"),
                leverage=Decimal("2"),
                liquidation_price=Decimal("45000"),
                margin_used=Decimal("12500"),
                is_open=True,
            )

            assert pos.symbol == "BTC/USDT"
            assert pos.side == "long"
            assert pos.size == Decimal("0.5")
            assert pos.is_open is True

            # Update position (upsert)
            updated = await PositionsRepo.upsert(
                conn,
                symbol="BTC/USDT",
                side="long",
                size=Decimal("0.5"),
                entry_price=Decimal("50000"),
                mark_price=Decimal("52000"),
                unrealized_pnl=Decimal("1000"),
                realized_pnl=Decimal("0"),
                leverage=Decimal("2"),
                liquidation_price=Decimal("45000"),
                margin_used=Decimal("12500"),
                is_open=True,
            )

            assert updated.mark_price == Decimal("52000")
            assert updated.unrealized_pnl == Decimal("1000")
            assert updated.id == pos.id  # Same position

    async def test_get_open_positions(self, clean_db):
        """Test retrieving open positions."""
        async with transaction() as conn:
            await PositionsRepo.upsert(
                conn, "BTC/USDT", "long", Decimal("0.5"), Decimal("50000"), Decimal("51000"),
                Decimal("500"), Decimal("0"), Decimal("2"), Decimal("45000"), Decimal("12500"), True
            )
            await PositionsRepo.upsert(
                conn, "ETH/USDT", "short", Decimal("5.0"), Decimal("3000"), Decimal("2900"),
                Decimal("500"), Decimal("0"), Decimal("2"), Decimal("3500"), Decimal("7500"), True
            )
            # Closed position
            await PositionsRepo.upsert(
                conn, "SOL/USDT", "long", Decimal("100"), Decimal("100"), Decimal("90"),
                Decimal("-1000"), Decimal("0"), Decimal("1"), Decimal("80"), Decimal("10000"), False
            )

            open_positions = await PositionsRepo.get_open(conn)
            assert len(open_positions) == 2
            assert all(p.is_open for p in open_positions)

            btc_positions = await PositionsRepo.get_open(conn, "BTC/USDT")
            assert len(btc_positions) == 1
            assert btc_positions[0].symbol == "BTC/USDT"


class TestLegsRepo:
    """Tests for LegsRepo."""

    async def test_create_legs_for_position(self, clean_db):
        """Test creating spot and perp legs for a position."""
        async with transaction() as conn:
            # Create position first
            position = await PositionsRepo.upsert(
                conn, "BTC/USDT", "long", Decimal("0.5"), Decimal("50000"), Decimal("51000"),
                Decimal("500"), Decimal("0"), Decimal("2"), Decimal("45000"), Decimal("12500"), True
            )

            # Create spot long leg
            spot_leg = await LegsRepo.create(
                conn,
                position_id=position.id,
                leg_type="spot_long",
                symbol="BTC/USDT",
                side="buy",
                qty=Decimal("0.5"),
                entry_price=Decimal("50000"),
                current_price=Decimal("51000"),
            )

            assert spot_leg.leg_type == "spot_long"
            assert spot_leg.position_id == position.id
            assert spot_leg.is_open is True

            # Create perp short leg
            perp_leg = await LegsRepo.create(
                conn,
                position_id=position.id,
                leg_type="perp_short",
                symbol="BTC/USDT",
                side="sell",
                qty=Decimal("0.5"),
                entry_price=Decimal("50100"),
                current_price=Decimal("50900"),
            )

            assert perp_leg.leg_type == "perp_short"
            assert perp_leg.position_id == position.id

            # Retrieve legs for position
            legs = await LegsRepo.get_by_position(conn, position.id)
            assert len(legs) == 2
            leg_types = {l.leg_type for l in legs}
            assert leg_types == {"spot_long", "perp_short"}

    async def test_update_leg_price(self, clean_db):
        """Test updating leg price and PnL."""
        async with transaction() as conn:
            position = await PositionsRepo.upsert(
                conn, "BTC/USDT", "long", Decimal("0.5"), Decimal("50000"), Decimal("51000"),
                Decimal("500"), Decimal("0"), Decimal("2"), Decimal("45000"), Decimal("12500"), True
            )

            leg = await LegsRepo.create(
                conn, position.id, "spot_long", "BTC/USDT", "buy",
                Decimal("0.5"), Decimal("50000"), Decimal("51000"),
            )

            updated = await LegsRepo.update_price(
                conn, leg.id, Decimal("52000"), Decimal("1000"), Decimal("10")
            )

            assert updated.current_price == Decimal("52000")
            assert updated.unrealized_pnl == Decimal("1000")
            assert updated.funding_accrued == Decimal("10")

    async def test_close_leg(self, clean_db):
        """Test closing a leg."""
        async with transaction() as conn:
            position = await PositionsRepo.upsert(
                conn, "BTC/USDT", "long", Decimal("0.5"), Decimal("50000"), Decimal("51000"),
                Decimal("500"), Decimal("0"), Decimal("2"), Decimal("45000"), Decimal("12500"), True
            )

            leg = await LegsRepo.create(
                conn, position.id, "spot_long", "BTC/USDT", "buy",
                Decimal("0.5"), Decimal("50000"), Decimal("51000"),
            )

            closed = await LegsRepo.close(conn, leg.id)
            assert closed.is_open is False
            assert closed.closed_at is not None


class TestEquityRepo:
    """Tests for EquityRepo."""

    async def test_create_equity_snapshot(self, clean_db):
        """Test creating equity snapshot."""
        async with transaction() as conn:
            snapshot = await EquityRepo.create(
                conn,
                total_equity=Decimal("100000"),
                available_margin=Decimal("80000"),
                used_margin=Decimal("20000"),
                total_unrealized_pnl=Decimal("5000"),
                total_realized_pnl=Decimal("1000"),
                daily_pnl=Decimal("2000"),
                max_drawdown=Decimal("0.05"),
                peak_equity=Decimal("105000"),
                positions_count=2,
            )

            assert snapshot.total_equity == Decimal("100000")
            assert snapshot.positions_count == 2

    async def test_get_latest_equity(self, clean_db):
        """Test retrieving latest equity snapshot."""
        async with transaction() as conn:
            await EquityRepo.create(
                conn, Decimal("100000"), Decimal("80000"), Decimal("20000"),
                Decimal("5000"), Decimal("1000"), Decimal("2000"), Decimal("0.05"),
                Decimal("105000"), 2
            )

            # Small delay to ensure different timestamps
            await asyncio.sleep(0.01)

            await EquityRepo.create(
                conn, Decimal("101000"), Decimal("81000"), Decimal("20000"),
                Decimal("6000"), Decimal("1000"), Decimal("3000"), Decimal("0.04"),
                Decimal("105000"), 2
            )

            latest = await EquityRepo.get_latest(conn)
            assert latest is not None
            assert latest.total_equity == Decimal("101000")


class TestPositionLegsRoundTrip:
    """Integration test for complete position with two legs."""

    async def test_full_position_lifecycle(self, clean_db):
        """Test complete position lifecycle: create position, add legs, update, close."""
        async with transaction() as conn:
            # 1. Create position
            position = await PositionsRepo.upsert(
                conn,
                symbol="BTC/USDT",
                side="long",
                size=Decimal("1.0"),
                entry_price=Decimal("50000"),
                mark_price=Decimal("50000"),
                unrealized_pnl=Decimal("0"),
                realized_pnl=Decimal("0"),
                leverage=Decimal("2"),
                liquidation_price=Decimal("40000"),
                margin_used=Decimal("25000"),
                is_open=True,
            )

            # 2. Create both legs
            spot_leg = await LegsRepo.create(
                conn,
                position_id=position.id,
                leg_type="spot_long",
                symbol="BTC/USDT",
                side="buy",
                qty=Decimal("1.0"),
                entry_price=Decimal("50000"),
                current_price=Decimal("50000"),
            )

            perp_leg = await LegsRepo.create(
                conn,
                position_id=position.id,
                leg_type="perp_short",
                symbol="BTC/USDT",
                side="sell",
                qty=Decimal("1.0"),
                entry_price=Decimal("50100"),
                current_price=Decimal("50100"),
            )

            # 3. Verify both legs exist
            legs = await LegsRepo.get_by_position(conn, position.id)
            assert len(legs) == 2

            # 4. Simulate price movement - update both legs
            spot_updated = await LegsRepo.update_price(
                conn, spot_leg.id, Decimal("52000"), Decimal("2000"), Decimal("50")
            )
            perp_updated = await LegsRepo.update_price(
                conn, perp_leg.id, Decimal("51900"), Decimal("-1800"), Decimal("45")
            )

            assert spot_updated.unrealized_pnl == Decimal("2000")
            assert perp_updated.unrealized_pnl == Decimal("-1800")
            assert spot_updated.funding_accrued == Decimal("50")
            assert perp_updated.funding_accrued == Decimal("45")

            # 5. Update position with combined PnL
            updated_position = await PositionsRepo.upsert(
                conn,
                symbol="BTC/USDT",
                side="long",
                size=Decimal("1.0"),
                entry_price=Decimal("50000"),
                mark_price=Decimal("52000"),
                unrealized_pnl=Decimal("200"),  # net: 2000 - 1800
                realized_pnl=Decimal("0"),
                leverage=Decimal("2"),
                liquidation_price=Decimal("40000"),
                margin_used=Decimal("25000"),
                is_open=True,
            )

            assert updated_position.unrealized_pnl == Decimal("200")
            assert updated_position.id == position.id

            # 6. Close both legs
            await LegsRepo.close(conn, spot_leg.id)
            await LegsRepo.close(conn, perp_leg.id)

            # 7. Close position
            closed_position = await PositionsRepo.upsert(
                conn,
                symbol="BTC/USDT",
                side="long",
                size=Decimal("1.0"),
                entry_price=Decimal("50000"),
                mark_price=Decimal("52000"),
                unrealized_pnl=Decimal("0"),
                realized_pnl=Decimal("200"),
                leverage=Decimal("2"),
                liquidation_price=Decimal("40000"),
                margin_used=Decimal("0"),
                is_open=False,
            )

            assert closed_position.is_open is False
            assert closed_position.realized_pnl == Decimal("200")
            assert closed_position.closed_at is not None

            # 8. Verify legs are closed
            final_legs = await LegsRepo.get_by_position(conn, position.id)
            assert all(not leg.is_open for leg in final_legs)


class TestConcurrentOperations:
    """Test concurrent database operations."""

    async def test_concurrent_order_creation(self, clean_db):
        """Test creating multiple orders concurrently."""
        async def create_order(i: int) -> str:
            async with transaction() as conn:
                order = await OrdersRepo.create(
                    conn,
                    client_order_id=f"concurrent-{i}",
                    symbol="BTC/USDT",
                    side="buy" if i % 2 == 0 else "sell",
                    order_type="limit",
                    qty=Decimal("0.1"),
                    price=Decimal("50000") + Decimal(str(i * 10)),
                    time_in_force="GTC",
                    reduce_only=False,
                    post_only=True,
                )
                return order.client_order_id

        # Create 10 orders concurrently
        tasks = [create_order(i) for i in range(10)]
        results = await asyncio.gather(*tasks)

        assert len(results) == 10
        assert len(set(results)) == 10  # All unique

        # Verify all orders exist
        async with transaction() as conn:
            open_orders = await OrdersRepo.get_open_orders(conn, "BTC/USDT")
            assert len(open_orders) == 10
