"""Database connection, migrations, and repositories."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import asyncpg
from asyncpg import Pool

from trading.config import settings
from trading.logging import get_logger

logger = get_logger(__name__)

_pool: Pool | None = None


async def init_pool() -> Pool:
    """Initialize the database connection pool."""
    global _pool
    if _pool is None:
        _pool = await asyncpg.create_pool(
            str(settings.db_url),
            min_size=1,
            max_size=10,
            command_timeout=30,
        )
        logger.info("database_pool_initialized", min_size=1, max_size=10)
    return _pool


async def close_pool() -> None:
    """Close the database connection pool."""
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None
        logger.info("database_pool_closed")


@asynccontextmanager
async def acquire() -> AsyncGenerator[asyncpg.Connection, None]:
    """Acquire a database connection from the pool."""
    pool = await init_pool()
    async with pool.acquire() as conn:
        yield conn


@asynccontextmanager
async def transaction() -> AsyncGenerator[asyncpg.Connection, None]:
    """Acquire a connection and start a transaction."""
    async with acquire() as conn, conn.transaction():
        yield conn


async def execute(query: str, *args: object) -> str:
    """Execute a query and return status."""
    async with acquire() as conn:
        result = await conn.execute(query, *args)
        return str(result)


async def fetch(query: str, *args: object) -> list[asyncpg.Record]:
    """Fetch all rows from a query."""
    async with acquire() as conn:
        return list(await conn.fetch(query, *args))


async def fetchrow(query: str, *args: object) -> asyncpg.Record | None:
    """Fetch a single row from a query."""
    async with acquire() as conn:
        row = await conn.fetchrow(query, *args)
        return row


async def fetchval(query: str, *args: object) -> object | None:
    """Fetch a single value from a query."""
    async with acquire() as conn:
        return cast(object | None, await conn.fetchval(query, *args))


# --- Migration Runner ---

MIGRATIONS_DIR = Path(__file__).parent.parent.parent / "migrations"


async def get_current_version() -> int:
    """Get current schema version."""
    async with acquire() as conn:
        try:
            version = await conn.fetchval("SELECT MAX(version) FROM schema_version")
            return version or 0
        except asyncpg.exceptions.UndefinedTableError:
            return 0


async def get_pending_migrations() -> list[tuple[int, Path]]:
    """Get list of pending migrations."""
    current = await get_current_version()
    migrations = []
    for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
        if path.stem.endswith("_down"):
            continue
        try:
            version = int(path.stem.split("_")[0])
            if version > current:
                migrations.append((version, path))
        except (ValueError, IndexError):
            continue
    return migrations


async def run_migrations() -> None:
    """Run all pending migrations."""
    pending = await get_pending_migrations()
    if not pending:
        logger.info("no_pending_migrations", current_version=await get_current_version())
        return

    logger.info("running_migrations", count=len(pending))
    for version, path in pending:
        logger.info("applying_migration", version=version, file=path.name)
        sql = path.read_text()
        async with transaction() as conn:
            await conn.execute(sql)
            await conn.execute(
                "INSERT INTO schema_version (version, description) VALUES ($1, $2)",
                version, f"Applied {path.name}"
            )
    logger.info("migrations_completed", version=await get_current_version())


async def rollback_migration(target_version: int) -> None:
    """Roll back to a specific version by running down migrations."""
    current = await get_current_version()
    if target_version < 0:
        raise ValueError(f"Target version {target_version} must be >= 0")
    if target_version >= current:
        raise ValueError(f"Target version {target_version} must be less than current {current}")

    logger.info("rollback_starting", current=current, target=target_version)
    for version in range(current, target_version, -1):
        down_path = MIGRATIONS_DIR / f"{version:03d}_down.sql"
        if not down_path.exists():
            logger.warning("rollback_skip_no_down_migration", version=version)
            continue
        logger.info("rolling_back_migration", version=version, file=down_path.name)
        sql = down_path.read_text()
        async with transaction() as conn:
            # Remove the version row first so dropping schema_version (v1) stays atomic.
            await conn.execute("DELETE FROM schema_version WHERE version = $1", version)
            await conn.execute(sql)
    logger.info("rollback_completed", version=await get_current_version())


# --- Repositories ---

@dataclass(frozen=True, slots=True)
class OrderRow:
    id: int
    client_order_id: str
    symbol: str
    side: str
    order_type: str
    qty: Decimal
    price: Decimal | None
    time_in_force: str
    reduce_only: bool
    post_only: bool
    status: str
    filled_qty: Decimal
    avg_price: Decimal | None
    exchange_order_id: str | None
    exchange_response: dict[str, Any] | None
    error_message: str | None
    created_at: Any
    updated_at: Any
    filled_at: Any | None


class OrdersRepo:
    """Repository for orders table."""

    @staticmethod
    async def create(
        conn: asyncpg.Connection,
        client_order_id: str,
        symbol: str,
        side: str,
        order_type: str,
        qty: Decimal,
        price: Decimal | None,
        time_in_force: str,
        reduce_only: bool,
        post_only: bool,
    ) -> OrderRow:
        row = await conn.fetchrow(
            """
            INSERT INTO orders (client_order_id, symbol, side, order_type, qty, price,
                                time_in_force, reduce_only, post_only, status, filled_qty)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, 'pending', 0)
            RETURNING *
            """,
            client_order_id, symbol, side, order_type, qty, price,
            time_in_force, reduce_only, post_only,
        )
        return OrderRow(**dict(row))

    @staticmethod
    async def get_by_client_order_id(conn: asyncpg.Connection, client_order_id: str) -> OrderRow | None:
        row = await conn.fetchrow("SELECT * FROM orders WHERE client_order_id = $1", client_order_id)
        return OrderRow(**dict(row)) if row else None

    @staticmethod
    async def update_status(
        conn: asyncpg.Connection,
        client_order_id: str,
        status: str,
        filled_qty: Decimal | None = None,
        avg_price: Decimal | None = None,
        exchange_order_id: str | None = None,
        exchange_response: dict[str, Any] | None = None,
        error_message: str | None = None,
    ) -> OrderRow | None:
        sets = ["status = $2", "updated_at = NOW()"]
        params: list[Any] = [client_order_id, status]
        idx = 3

        if filled_qty is not None:
            sets.append(f"filled_qty = ${idx}")
            params.append(filled_qty)
            idx += 1
        if avg_price is not None:
            sets.append(f"avg_price = ${idx}")
            params.append(avg_price)
            idx += 1
        if exchange_order_id is not None:
            sets.append(f"exchange_order_id = ${idx}")
            params.append(exchange_order_id)
            idx += 1
        if exchange_response is not None:
            sets.append(f"exchange_response = ${idx}")
            params.append(exchange_response)
            idx += 1
        if error_message is not None:
            sets.append(f"error_message = ${idx}")
            params.append(error_message)
            idx += 1
        if status == "filled":
            sets.append("filled_at = NOW()")

        query = f"UPDATE orders SET {', '.join(sets)} WHERE client_order_id = $1 RETURNING *"
        row = await conn.fetchrow(query, *params)
        return OrderRow(**dict(row)) if row else None

    @staticmethod
    async def get_open_orders(conn: asyncpg.Connection, symbol: str | None = None) -> list[OrderRow]:
        if symbol:
            rows = await conn.fetch(
                "SELECT * FROM orders WHERE status IN ('pending', 'open', 'partial') AND symbol = $1 ORDER BY created_at",
                symbol,
            )
        else:
            rows = await conn.fetch(
                "SELECT * FROM orders WHERE status IN ('pending', 'open', 'partial') ORDER BY created_at"
            )
        return [OrderRow(**dict(r)) for r in rows]


@dataclass(frozen=True, slots=True)
class FillRow:
    id: int
    order_id: int
    client_order_id: str
    symbol: str
    side: str
    qty: Decimal
    price: Decimal
    fee: Decimal
    fee_currency: str
    trade_id: str
    trade_time: Any
    is_maker: bool
    created_at: Any


class FillsRepo:
    """Repository for fills table."""

    @staticmethod
    async def create(
        conn: asyncpg.Connection,
        order_id: int,
        client_order_id: str,
        symbol: str,
        side: str,
        qty: Decimal,
        price: Decimal,
        fee: Decimal,
        fee_currency: str,
        trade_id: str,
        trade_time: Any,
        is_maker: bool,
    ) -> FillRow:
        row = await conn.fetchrow(
            """
            INSERT INTO fills (order_id, client_order_id, symbol, side, qty, price,
                               fee, fee_currency, trade_id, trade_time, is_maker)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
            RETURNING *
            """,
            order_id, client_order_id, symbol, side, qty, price,
            fee, fee_currency, trade_id, trade_time, is_maker,
        )
        return FillRow(**dict(row))

    @staticmethod
    async def get_by_order_id(conn: asyncpg.Connection, order_id: int) -> list[FillRow]:
        rows = await conn.fetch("SELECT * FROM fills WHERE order_id = $1 ORDER BY trade_time", order_id)
        return [FillRow(**dict(r)) for r in rows]


@dataclass(frozen=True, slots=True)
class PositionRow:
    id: int
    symbol: str
    side: str
    size: Decimal
    entry_price: Decimal
    mark_price: Decimal
    unrealized_pnl: Decimal
    realized_pnl: Decimal
    leverage: Decimal
    liquidation_price: Decimal | None
    margin_used: Decimal
    is_open: bool
    opened_at: Any
    closed_at: Any | None
    updated_at: Any


class PositionsRepo:
    """Repository for positions table."""

    @staticmethod
    async def upsert(
        conn: asyncpg.Connection,
        symbol: str,
        side: str,
        size: Decimal,
        entry_price: Decimal,
        mark_price: Decimal,
        unrealized_pnl: Decimal,
        realized_pnl: Decimal,
        leverage: Decimal,
        liquidation_price: Decimal | None,
        margin_used: Decimal,
        is_open: bool,
    ) -> PositionRow:
        row = await conn.fetchrow(
            """
            INSERT INTO positions (symbol, side, size, entry_price, mark_price, unrealized_pnl,
                                   realized_pnl, leverage, liquidation_price, margin_used, is_open)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
            ON CONFLICT (symbol, side) DO UPDATE SET
                size = EXCLUDED.size,
                entry_price = EXCLUDED.entry_price,
                mark_price = EXCLUDED.mark_price,
                unrealized_pnl = EXCLUDED.unrealized_pnl,
                realized_pnl = EXCLUDED.realized_pnl,
                leverage = EXCLUDED.leverage,
                liquidation_price = EXCLUDED.liquidation_price,
                margin_used = EXCLUDED.margin_used,
                is_open = EXCLUDED.is_open,
                updated_at = NOW(),
                closed_at = CASE WHEN EXCLUDED.is_open = FALSE THEN NOW() ELSE positions.closed_at END
            RETURNING *
            """,
            symbol, side, size, entry_price, mark_price, unrealized_pnl,
            realized_pnl, leverage, liquidation_price, margin_used, is_open,
        )
        return PositionRow(**dict(row))

    @staticmethod
    async def get_open(conn: asyncpg.Connection, symbol: str | None = None) -> list[PositionRow]:
        if symbol:
            rows = await conn.fetch("SELECT * FROM positions WHERE is_open = TRUE AND symbol = $1", symbol)
        else:
            rows = await conn.fetch("SELECT * FROM positions WHERE is_open = TRUE")
        return [PositionRow(**dict(r)) for r in rows]

    @staticmethod
    async def get_by_id(conn: asyncpg.Connection, position_id: int) -> PositionRow | None:
        row = await conn.fetchrow("SELECT * FROM positions WHERE id = $1", position_id)
        return PositionRow(**dict(row)) if row else None


@dataclass(frozen=True, slots=True)
class LegRow:
    id: int
    position_id: int
    leg_type: str
    symbol: str
    side: str
    qty: Decimal
    entry_price: Decimal
    current_price: Decimal
    unrealized_pnl: Decimal
    funding_accrued: Decimal
    order_id: int | None
    is_open: bool
    opened_at: Any
    closed_at: Any | None
    created_at: Any


class LegsRepo:
    """Repository for legs table."""

    @staticmethod
    async def create(
        conn: asyncpg.Connection,
        position_id: int,
        leg_type: str,
        symbol: str,
        side: str,
        qty: Decimal,
        entry_price: Decimal,
        current_price: Decimal,
        order_id: int | None = None,
    ) -> LegRow:
        row = await conn.fetchrow(
            """
            INSERT INTO legs (position_id, leg_type, symbol, side, qty, entry_price,
                              current_price, order_id)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
            RETURNING *
            """,
            position_id, leg_type, symbol, side, qty, entry_price, current_price, order_id,
        )
        return LegRow(**dict(row))

    @staticmethod
    async def get_by_position(conn: asyncpg.Connection, position_id: int) -> list[LegRow]:
        rows = await conn.fetch("SELECT * FROM legs WHERE position_id = $1 ORDER BY leg_type", position_id)
        return [LegRow(**dict(r)) for r in rows]

    @staticmethod
    async def update_price(
        conn: asyncpg.Connection,
        leg_id: int,
        current_price: Decimal,
        unrealized_pnl: Decimal,
        funding_accrued: Decimal,
    ) -> LegRow | None:
        row = await conn.fetchrow(
            """
            UPDATE legs SET current_price = $2, unrealized_pnl = $3, funding_accrued = $4
            WHERE id = $1 RETURNING *
            """,
            leg_id, current_price, unrealized_pnl, funding_accrued,
        )
        return LegRow(**dict(row)) if row else None

    @staticmethod
    async def close(conn: asyncpg.Connection, leg_id: int) -> LegRow | None:
        row = await conn.fetchrow(
            "UPDATE legs SET is_open = FALSE, closed_at = NOW() WHERE id = $1 RETURNING *",
            leg_id,
        )
        return LegRow(**dict(row)) if row else None


@dataclass(frozen=True, slots=True)
class EquitySnapshotRow:
    id: int
    total_equity: Decimal
    available_margin: Decimal
    used_margin: Decimal
    total_unrealized_pnl: Decimal
    total_realized_pnl: Decimal
    daily_pnl: Decimal
    max_drawdown: Decimal
    peak_equity: Decimal
    positions_count: int
    ts: Any
    created_at: Any


class EquityRepo:
    """Repository for equity_snapshots table."""

    @staticmethod
    async def create(
        conn: asyncpg.Connection,
        total_equity: Decimal,
        available_margin: Decimal,
        used_margin: Decimal,
        total_unrealized_pnl: Decimal,
        total_realized_pnl: Decimal,
        daily_pnl: Decimal,
        max_drawdown: Decimal,
        peak_equity: Decimal,
        positions_count: int,
    ) -> EquitySnapshotRow:
        row = await conn.fetchrow(
            """
            INSERT INTO equity_snapshots (total_equity, available_margin, used_margin,
                                          total_unrealized_pnl, total_realized_pnl, daily_pnl,
                                          max_drawdown, peak_equity, positions_count)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
            RETURNING *
            """,
            total_equity, available_margin, used_margin,
            total_unrealized_pnl, total_realized_pnl, daily_pnl,
            max_drawdown, peak_equity, positions_count,
        )
        return EquitySnapshotRow(**dict(row))

    @staticmethod
    async def get_latest(conn: asyncpg.Connection) -> EquitySnapshotRow | None:
        row = await conn.fetchrow("SELECT * FROM equity_snapshots ORDER BY ts DESC LIMIT 1")
        return EquitySnapshotRow(**dict(row)) if row else None


@dataclass(frozen=True, slots=True)
class EventRow:
    id: int
    event_type: str
    aggregate_id: str
    aggregate_type: str
    payload: dict[str, Any]
    metadata: dict[str, Any] | None
    sequence_number: int
    created_at: Any


class EventsRepo:
    """Repository for events table (event sourcing)."""

    @staticmethod
    async def append(
        conn: asyncpg.Connection,
        event_type: str,
        aggregate_id: str,
        aggregate_type: str,
        payload: dict[str, Any],
        metadata: dict[str, Any] | None = None,
    ) -> EventRow:
        # Get next sequence number
        seq = await conn.fetchval(
            "SELECT COALESCE(MAX(sequence_number), 0) + 1 FROM events WHERE aggregate_type = $1 AND aggregate_id = $2",
            aggregate_type, aggregate_id,
        )
        row = await conn.fetchrow(
            """
            INSERT INTO events (event_type, aggregate_id, aggregate_type, payload, metadata, sequence_number)
            VALUES ($1, $2, $3, $4, $5, $6)
            RETURNING *
            """,
            event_type, aggregate_id, aggregate_type, payload, metadata, seq,
        )
        return EventRow(**dict(row))

    @staticmethod
    async def get_events(conn: asyncpg.Connection, aggregate_type: str, aggregate_id: str) -> list[EventRow]:
        rows = await conn.fetch(
            "SELECT * FROM events WHERE aggregate_type = $1 AND aggregate_id = $2 ORDER BY sequence_number",
            aggregate_type, aggregate_id,
        )
        return [EventRow(**dict(r)) for r in rows]


@dataclass(frozen=True, slots=True)
class HeartbeatRow:
    id: int
    component: str
    status: str
    message: str | None
    metadata: dict[str, Any] | None
    ts: Any
    created_at: Any


class HeartbeatsRepo:
    """Repository for heartbeats table."""

    @staticmethod
    async def record(
        conn: asyncpg.Connection,
        component: str,
        status: str,
        message: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> HeartbeatRow:
        row = await conn.fetchrow(
            """
            INSERT INTO heartbeats (component, status, message, metadata)
            VALUES ($1, $2, $3, $4)
            RETURNING *
            """,
            component, status, message, metadata,
        )
        return HeartbeatRow(**dict(row))

    @staticmethod
    async def get_latest(conn: asyncpg.Connection, component: str) -> HeartbeatRow | None:
        row = await conn.fetchrow(
            "SELECT * FROM heartbeats WHERE component = $1 ORDER BY ts DESC LIMIT 1",
            component,
        )
        return HeartbeatRow(**dict(row)) if row else None


@dataclass(frozen=True, slots=True)
class RawMarketDataRow:
    id: int
    symbol: str
    source: str
    payload: dict[str, Any] | None
    fetched_at: Any


class RawMarketDataRepo:
    """Repository for market_data_raw table (raw exchange payloads)."""

    @staticmethod
    async def insert(
        conn: asyncpg.Connection,
        symbol: str,
        source: str,
        payload: dict[str, Any],
    ) -> RawMarketDataRow:
        row = await conn.fetchrow(
            """
            INSERT INTO market_data_raw (symbol, source, payload)
            VALUES ($1, $2, $3)
            RETURNING *
            """,
            symbol, source, payload,
        )
        return RawMarketDataRow(**dict(row))

    @staticmethod
    async def get_latest(
        conn: asyncpg.Connection,
        symbol: str,
        source: str | None = None,
    ) -> RawMarketDataRow | None:
        if source:
            row = await conn.fetchrow(
                """
                SELECT * FROM market_data_raw
                WHERE symbol = $1 AND source = $2
                ORDER BY fetched_at DESC LIMIT 1
                """,
                symbol, source,
            )
        else:
            row = await conn.fetchrow(
                """
                SELECT * FROM market_data_raw
                WHERE symbol = $1
                ORDER BY fetched_at DESC LIMIT 1
                """,
                symbol,
            )
        return RawMarketDataRow(**dict(row)) if row else None


@dataclass(frozen=True, slots=True)
class HaltStateRow:
    id: int
    halted: bool
    reason: str | None
    message: str | None
    triggered_at: Any
    metadata: dict[str, Any] | None
    updated_at: Any


class HaltStateRepo:
    """Repository for halt_state table (Safety Rule 5: halt survives restart)."""

    @staticmethod
    async def get(conn: asyncpg.Connection) -> HaltStateRow | None:
        row = await conn.fetchrow("SELECT * FROM halt_state WHERE id = 1")
        return HaltStateRow(**dict(row)) if row else None

    @staticmethod
    async def set(
        conn: asyncpg.Connection,
        *,
        halted: bool,
        reason: str | None,
        message: str | None,
        triggered_at: Any,
        metadata: dict[str, Any] | None,
    ) -> HaltStateRow:
        row = await conn.fetchrow(
            """
            UPDATE halt_state
            SET halted = $1, reason = $2, message = $3, triggered_at = $4,
                metadata = $5, updated_at = NOW()
            WHERE id = 1
            RETURNING *
            """,
            halted, reason, message, triggered_at, metadata,
        )
        return HaltStateRow(**dict(row))
