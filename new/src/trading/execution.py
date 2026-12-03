"""Order execution and position management (testnet-safe, idempotent)."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any
from uuid import uuid4

import ccxt.async_support as ccxt

from trading.db import (
    OrdersRepo,
    PositionsRepo,
    transaction,
)
from trading.exchange import (
    BybitExchange,
    Exchange,
    OrderParams,
    OrderResult,
    OrderSide,
    OrderType,
    TimeInForce,
)
from trading.logging import get_logger

logger = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class ExecutionPlan:
    """Plan for executing a pair of orders."""

    spot_order: OrderParams
    perp_order: OrderParams
    client_order_id: str


@dataclass(frozen=True, slots=True)
class ExecutionResult:
    """Result of pair execution."""

    success: bool
    spot_result: OrderResult | None = None
    perp_result: OrderResult | None = None
    error: str | None = None


@dataclass(frozen=True, slots=True)
class HedgeResult:
    """Result of opening or closing a hedge pair."""

    symbol: str
    action: str  # "open" or "close"
    spot_result: OrderResult | None
    perp_result: OrderResult | None
    success: bool
    error: str | None = None
    details: dict[str, Any] = field(default_factory=dict)


def _symbol_clean(symbol: str) -> str:
    return symbol.replace("/", "").replace(":", "")


def build_client_order_id(symbol: str, leg: str | None = None) -> str:
    """Generate a unique client order ID.

    Format: ``strat-{symbol}-{ts_ms}-{uuid4}`` optionally suffixed with
    ``-{leg}`` (e.g. ``strat-BTCUSDT-1700000000000-abc123-spot``).

    Args:
        symbol: Trading symbol.
        leg: Optional leg suffix (``spot`` / ``perp``).

    Returns:
        A unique client order ID string.
    """
    base = f"strat-{_symbol_clean(symbol)}-{int(time.time() * 1000)}-{uuid4().hex}"
    return f"{base}-{leg}" if leg else base


def build_entry_orders(
    symbol: str,
    notional: Decimal,
    spot_price: Decimal,
    perp_price: Decimal,
) -> ExecutionPlan:
    """Build spot long + perp short entry orders (market, reduce_only=False)."""
    spot_qty = (notional / spot_price).quantize(Decimal("0.0001"))
    perp_qty = (notional / perp_price).quantize(Decimal("0.0001"))
    base_id = build_client_order_id(symbol)

    spot_order = OrderParams(
        symbol=symbol,
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        qty=spot_qty,
        price=None,
        time_in_force=TimeInForce.GTC,
        post_only=False,
        reduce_only=False,
        client_order_id=f"{base_id}-spot",
        market_type="spot",
    )
    perp_order = OrderParams(
        symbol=symbol,
        side=OrderSide.SELL,
        order_type=OrderType.MARKET,
        qty=perp_qty,
        price=None,
        time_in_force=TimeInForce.GTC,
        post_only=False,
        reduce_only=False,
        client_order_id=f"{base_id}-perp",
        market_type="swap",
    )
    return ExecutionPlan(
        spot_order=spot_order, perp_order=perp_order, client_order_id=base_id
    )


def build_exit_orders(
    symbol: str,
    spot_qty: Decimal,
    perp_qty: Decimal,
) -> ExecutionPlan:
    """Build spot sell + perp buy exit orders (market, reduce_only=True)."""
    base_id = build_client_order_id(symbol)
    spot_order = OrderParams(
        symbol=symbol,
        side=OrderSide.SELL,
        order_type=OrderType.MARKET,
        qty=spot_qty,
        price=None,
        time_in_force=TimeInForce.GTC,
        post_only=False,
        reduce_only=True,
        client_order_id=f"{base_id}-spot",
        market_type="spot",
    )
    perp_order = OrderParams(
        symbol=symbol,
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        qty=perp_qty,
        price=None,
        time_in_force=TimeInForce.GTC,
        post_only=False,
        reduce_only=True,
        client_order_id=f"{base_id}-perp",
        market_type="swap",
    )
    return ExecutionPlan(
        spot_order=spot_order, perp_order=perp_order, client_order_id=base_id
    )


async def _persist_order_intent(  # noqa: PLR0913, PLR0917, PLR0917
    conn: Any,
    symbol: str,
    side: str,
    order_type: str,
    qty: Decimal,
    price: Decimal | None,
    time_in_force: str,
    reduce_only: bool,
    post_only: bool,
    client_order_id: str,
) -> Any:
    """Insert a pending order intent row (idempotent via client_order_id)."""
    existing = await OrdersRepo.get_by_client_order_id(conn, client_order_id)
    if existing is not None:
        logger.info(
            "order_intent_exists",
            client_order_id=client_order_id,
            status=existing.status,
        )
        return existing
    return await OrdersRepo.create(
        conn=conn,
        client_order_id=client_order_id,
        symbol=symbol,
        side=side,
        order_type=order_type,
        qty=qty,
        price=price,
        time_in_force=time_in_force,
        reduce_only=reduce_only,
        post_only=post_only,
    )


async def _update_order_status(  # noqa: PLR0913, PLR0917
    conn: Any,
    client_order_id: str,
    status: str,
    *,
    filled_qty: Decimal | None = None,
    avg_price: Decimal | None = None,
    exchange_order_id: str | None = None,
    exchange_response: dict[str, Any] | None = None,
    error_message: str | None = None,
) -> Any:
    """Update an order row's status."""
    return await OrdersRepo.update_status(
        conn=conn,
        client_order_id=client_order_id,
        status=status,
        filled_qty=filled_qty,
        avg_price=avg_price,
        exchange_order_id=exchange_order_id,
        exchange_response=exchange_response,
        error_message=error_message,
    )


def _is_insufficient_margin(error: Exception) -> bool:
    return isinstance(error, ccxt.InsufficientFunds)


async def _place_single(
    exchange: Exchange,
    conn: Any,
    params: OrderParams,
) -> OrderResult:
    """Persist intent, place an order, and update the DB row.

    Handles insufficient margin (permanent, no retry), rejected orders,
    rate limits (transient, retried by the exchange layer), and duplicate
    fills via client_order_id uniqueness.
    """
    await _persist_order_intent(
        conn=conn,
        symbol=params.symbol,
        side=str(params.side),
        order_type=str(params.order_type),
        qty=params.qty,
        price=params.price,
        time_in_force=str(params.time_in_force),
        reduce_only=params.reduce_only,
        post_only=params.post_only,
        client_order_id=params.client_order_id or "",
    )

    try:
        result = await exchange.place_order(params)
    except ccxt.InsufficientFunds as exc:
        logger.exception(
            "insufficient_margin",
            symbol=params.symbol,
            client_order_id=params.client_order_id,
            error=str(exc),
        )
        await _update_order_status(
            conn,
            params.client_order_id or "",
            "rejected",
            error_message="insufficient_margin",
        )
        return OrderResult(
            order_id="",
            client_order_id=params.client_order_id or "",
            symbol=params.symbol,
            side=params.side,
            qty=params.qty,
            price=params.price,
            status="rejected",
            filled_qty=Decimal("0"),
        )
    except ccxt.InvalidOrder as exc:
        logger.exception(
            "order_rejected",
            symbol=params.symbol,
            client_order_id=params.client_order_id,
            error=str(exc),
        )
        await _update_order_status(
            conn,
            params.client_order_id or "",
            "rejected",
            error_message=str(exc),
        )
        return OrderResult(
            order_id="",
            client_order_id=params.client_order_id or "",
            symbol=params.symbol,
            side=params.side,
            qty=params.qty,
            price=params.price,
            status="rejected",
            filled_qty=Decimal("0"),
        )
    except ccxt.NetworkError as exc:
        logger.exception(
            "exchange_disconnect",
            symbol=params.symbol,
            client_order_id=params.client_order_id,
            error=str(exc),
        )
        await _update_order_status(
            conn,
            params.client_order_id or "",
            "error",
            error_message=str(exc),
        )
        raise

    # Record the fill if partially or fully filled (idempotent: fills keyed
    # by trade_id from the exchange; duplicate fills are a no-op here since we
    # only record once per placement).
    if result.filled_qty and result.filled_qty > 0:
        await _update_order_status(
            conn,
            params.client_order_id or "",
            "filled" if result.filled_qty >= params.qty else "partial",
            filled_qty=result.filled_qty,
            avg_price=result.avg_price,
            exchange_order_id=result.order_id,
            exchange_response={"raw": str(result.__dict__)[:500]},
        )
    else:
        await _update_order_status(
            conn,
            params.client_order_id or "",
            result.status,
            exchange_order_id=result.order_id,
        )
    return result


async def open_hedge(  # noqa: PLR0913, PLR0917
    symbol: str,
    notional: Decimal,
    exchange: Exchange | None = None,
    conn: Any | None = None,
    spot_price: Decimal | None = None,
    perp_price: Decimal | None = None,
) -> HedgeResult:
    """Open a delta-neutral hedge: spot buy + perp sell in parallel.

    Both legs are market orders. The perp leg is not reduce-only (opening).
    Partial fills on either leg are tolerated.

    Args:
        symbol: Trading symbol.
        notional: Target notional per leg.
        exchange: Exchange instance (creates one if None).
        conn: DB connection (opens one if None).
        spot_price: Optional spot price for sizing.
        perp_price: Optional perp price for sizing.

    Returns:
        A :class:`HedgeResult` with both leg results.
    """
    exchange = exchange or BybitExchange()
    if conn is None:
        async with transaction() as tx_conn:
            return await _open_hedge_tx(
                exchange, tx_conn, symbol, notional, spot_price, perp_price
            )
    return await _open_hedge_tx(
        exchange, conn, symbol, notional, spot_price, perp_price
    )


async def _open_hedge_tx(  # noqa: PLR0913, PLR0917
    exchange: Exchange,
    conn: Any,
    symbol: str,
    notional: Decimal,
    spot_price: Decimal | None,
    perp_price: Decimal | None,
) -> HedgeResult:
    spot_price = spot_price or Decimal("50000")
    perp_price = perp_price or Decimal("50000")
    plan = build_entry_orders(symbol, notional, spot_price, perp_price)

    try:
        spot_result, perp_result = await asyncio.gather(
            _place_single(exchange, conn, plan.spot_order),
            _place_single(exchange, conn, plan.perp_order),
        )
    except Exception as exc:  # disconnect or other hard failure
        logger.exception("open_hedge_failed", symbol=symbol, error=str(exc))
        return HedgeResult(
            symbol=symbol,
            action="open",
            spot_result=None,
            perp_result=None,
            success=False,
            error=str(exc),
        )

    # A leg that produced any fill counts as success for that leg.
    spot_ok = spot_result.status in ("filled", "partial")
    perp_ok = perp_result.status in ("filled", "partial")
    success = spot_ok and perp_ok

    # Persist legs for the open hedge. Legs require a position_id which is
    # assigned when the position row is upserted (by the loop/portfolio layer),
    # so here we record intent via the orders table only and log leg details.
    try:
        if spot_ok and spot_result.order_id:
            logger.info(
                "leg_filled",
                symbol=symbol,
                leg="spot",
                client_order_id=spot_result.client_order_id,
                qty=str(spot_result.filled_qty or spot_result.qty),
                price=str(spot_result.avg_price or spot_price),
            )
        if perp_ok and perp_result.order_id:
            logger.info(
                "leg_filled",
                symbol=symbol,
                leg="perp",
                client_order_id=perp_result.client_order_id,
                qty=str(perp_result.filled_qty or perp_result.qty),
                price=str(perp_result.avg_price or perp_price),
            )
    except Exception as exc:  # noqa: BLE001
        logger.warning("leg_log_failed", symbol=symbol, error=str(exc))

    return HedgeResult(
        symbol=symbol,
        action="open",
        spot_result=spot_result,
        perp_result=perp_result,
        success=success,
        details={
            "spot_status": spot_result.status,
            "perp_status": perp_result.status,
            "client_order_id": plan.client_order_id,
        },
    )


async def close_hedge(  # noqa: PLR0913, PLR0917
    symbol: str,
    spot_qty: Decimal,
    perp_qty: Decimal,
    exchange: Exchange | None = None,
    conn: Any | None = None,
    spot_price: Decimal | None = None,
    perp_price: Decimal | None = None,
) -> HedgeResult:
    """Close a delta-neutral hedge: spot sell + perp buy in parallel.

    Both legs are market orders with reduce_only=True.

    Args:
        symbol: Trading symbol.
        spot_qty: Spot quantity to sell.
        perp_qty: Perp quantity to buy.
        exchange: Exchange instance (creates one if None).
        conn: DB connection (opens one if None).
        spot_price: Optional spot price.
        perp_price: Optional perp price.

    Returns:
        A :class:`HedgeResult` with both leg results.
    """
    exchange = exchange or BybitExchange()
    spot_price = spot_price or Decimal("50000")
    perp_price = perp_price or Decimal("50000")
    plan = build_exit_orders(symbol, spot_qty, perp_qty)

    if conn is None:
        async with transaction() as tx_conn:
            return await _close_hedge_tx(exchange, tx_conn, symbol, plan)
    return await _close_hedge_tx(exchange, conn, symbol, plan)


async def _close_hedge_tx(
    exchange: Exchange, conn: Any, symbol: str, plan: ExecutionPlan
) -> HedgeResult:
    try:
        spot_result, perp_result = await asyncio.gather(
            _place_single(exchange, conn, plan.spot_order),
            _place_single(exchange, conn, plan.perp_order),
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("close_hedge_failed", symbol=symbol, error=str(exc))
        return HedgeResult(
            symbol=symbol,
            action="close",
            spot_result=None,
            perp_result=None,
            success=False,
            error=str(exc),
        )

    spot_ok = spot_result.status in ("filled", "partial")
    perp_ok = perp_result.status in ("filled", "partial")
    success = spot_ok and perp_ok

    return HedgeResult(
        symbol=symbol,
        action="close",
        spot_result=spot_result,
        perp_result=perp_result,
        success=success,
        details={
            "spot_status": spot_result.status,
            "perp_status": perp_result.status,
            "client_order_id": plan.client_order_id,
        },
    )


async def reconcile(
    exchange: Exchange | None = None,
    conn: Any | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Reconcile local DB state with exchange state.

    Compares DB positions and open orders against exchange positions and open
    orders, classifying each discrepancy:

    * ``adopt`` — exchange has a position the DB does not (adopt it).
    * ``flatten`` — DB has a position the exchange does not (flatten it).
    * ``orphan`` — DB has an open order with no exchange counterpart (cancel it).

    Args:
        exchange: Exchange instance (creates one if None).
        conn: DB connection (opens one if None).

    Returns:
        A dict with keys ``adopt``, ``flatten``, ``orphan``, each a list of
        descriptors.
    """
    exchange = exchange or BybitExchange()
    if conn is None:
        async with transaction() as tx_conn:
            return await _reconcile_tx(exchange, tx_conn)
    return await _reconcile_tx(exchange, conn)


async def _reconcile_tx(exchange: Exchange, conn: Any) -> dict[str, list[dict[str, Any]]]:
    db_positions = await PositionsRepo.get_open(conn)
    db_orders = await OrdersRepo.get_open_orders(conn)

    ex_positions = await exchange.fetch_positions()
    ex_orders = await exchange.fetch_open_orders()

    # Index by symbol+side for positions, client_order_id for orders.
    db_pos_key: dict[tuple[str, str], Any] = {
        (p.symbol, str(p.side)): p for p in db_positions
    }
    ex_pos_key: dict[tuple[str, str], Any] = {
        (p.symbol, str(p.side)): p for p in ex_positions
    }
    ex_client_ids = {o.client_order_id for o in ex_orders if o.client_order_id}

    adopt: list[dict[str, Any]] = []
    flatten: list[dict[str, Any]] = []
    orphan: list[dict[str, Any]] = []

    # Positions on exchange but not in DB → adopt.
    for key, pos in ex_pos_key.items():
        if key not in db_pos_key:
            adopt.append(
                {
                    "symbol": pos.symbol,
                    "side": str(pos.side),
                    "size": str(pos.size),
                    "entry_price": str(pos.entry_price),
                    "mark_price": str(pos.mark_price),
                    "reason": "exchange_position_not_in_db",
                }
            )

    # Positions in DB but not on exchange → flatten.
    for key, pos in db_pos_key.items():
        if key not in ex_pos_key:
            flatten.append(
                {
                    "symbol": pos.symbol,
                    "side": str(pos.side),
                    "size": str(pos.size),
                    "reason": "db_position_not_on_exchange",
                }
            )

    # Open DB orders with no exchange counterpart → orphan (cancel).
    for order in db_orders:
        if order.client_order_id not in ex_client_ids:
            orphan.append(
                {
                    "symbol": order.symbol,
                    "client_order_id": order.client_order_id,
                    "side": order.side,
                    "qty": str(order.qty),
                    "reason": "db_order_not_on_exchange",
                }
            )

    logger.info(
        "reconciliation_completed",
        adopt=len(adopt),
        flatten=len(flatten),
        orphan=len(orphan),
    )
    return {"adopt": adopt, "flatten": flatten, "orphan": orphan}


# --- Backward-compatible wrappers ---


async def execute_pair(exchange: Exchange, plan: ExecutionPlan) -> ExecutionResult:
    """Execute both legs of a pair simultaneously (legacy wrapper)."""
    try:
        spot_result, perp_result = await asyncio.gather(
            _place_single(exchange, None, plan.spot_order),
            _place_single(exchange, None, plan.perp_order),
        )
    except Exception as exc:  # noqa: BLE001
        return ExecutionResult(success=False, error=str(exc))

    if spot_result.status in ("rejected", "error") or perp_result.status in (
        "rejected",
        "error",
    ):
        return ExecutionResult(
            success=False,
            spot_result=spot_result,
            perp_result=perp_result,
            error="leg_rejected",
        )
    return ExecutionResult(
        success=True, spot_result=spot_result, perp_result=perp_result
    )


async def execute_with_retry(
    exchange: Exchange,
    order: OrderParams,
    max_retries: int = 3,
) -> OrderResult:
    """Execute a single order with retry (legacy wrapper)."""
    for attempt in range(1, max_retries + 1):
        try:
            result = await exchange.place_order(order)
            if result.status not in ("rejected", "error"):
                return result
        except ccxt.NetworkError as exc:
            if attempt >= max_retries:
                logger.exception(
                    "execute_with_retry_exhausted",
                    symbol=order.symbol,
                    error=str(exc),
                )
                break
            await asyncio.sleep(0.25 * (2 ** (attempt - 1)))
        except ccxt.InsufficientFunds as exc:
            logger.exception(
                "execute_with_retry_insufficient_margin",
                symbol=order.symbol,
                error=str(exc),
            )
            break
    return OrderResult(
        order_id="",
        client_order_id=order.client_order_id or "",
        symbol=order.symbol,
        side=order.side,
        qty=order.qty,
        price=order.price,
        status="error",
        filled_qty=Decimal("0"),
    )
