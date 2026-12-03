"""Exchange abstraction layer for Bybit (ccxt-backed)."""

from __future__ import annotations

import asyncio
import random
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from decimal import Decimal
from enum import StrEnum
from typing import Any, cast

import ccxt.async_support as ccxt

from trading.config import settings as _config_settings
from trading.logging import get_logger

logger = get_logger(__name__)


class OrderSide(StrEnum):
    BUY = "buy"
    SELL = "sell"


class OrderType(StrEnum):
    MARKET = "market"
    LIMIT = "limit"


class TimeInForce(StrEnum):
    GTC = "GTC"
    IOC = "IOC"
    FOK = "FOK"
    POST_ONLY = "POST_ONLY"


# ccxt errors that are transient and safe to retry.
_TRANSIENT_ERRORS = (
    ccxt.NetworkError,
    ccxt.ExchangeNotAvailable,
    ccxt.RequestTimeout,
    ccxt.RateLimitExceeded,
)


class OrderParams:
    """Parameters for placing an order."""

    def __init__(  # noqa: PLR0913, PLR0917
        self,
        symbol: str,
        side: OrderSide,
        order_type: OrderType,
        qty: Decimal,
        price: Decimal | None = None,
        time_in_force: TimeInForce = TimeInForce.GTC,
        reduce_only: bool = False,
        post_only: bool = False,
        client_order_id: str | None = None,
        market_type: str = "spot",
    ) -> None:
        self.symbol = symbol
        self.side = side
        self.order_type = order_type
        self.qty = qty
        self.price = price
        self.time_in_force = time_in_force
        self.reduce_only = reduce_only
        self.post_only = post_only
        self.client_order_id = client_order_id
        self.market_type = market_type


class OrderResult:
    """Result of an order placement."""

    def __init__(  # noqa: PLR0913, PLR0917
        self,
        order_id: str,
        client_order_id: str | None,
        symbol: str,
        side: OrderSide,
        qty: Decimal,
        price: Decimal | None,
        status: str,
        filled_qty: Decimal = Decimal("0"),
        avg_price: Decimal | None = None,
    ) -> None:
        self.order_id = order_id
        self.client_order_id = client_order_id
        self.symbol = symbol
        self.side = side
        self.qty = qty
        self.price = price
        self.status = status
        self.filled_qty = filled_qty
        self.avg_price = avg_price


class Position:
    """Position representation."""

    def __init__(  # noqa: PLR0913, PLR0917
        self,
        symbol: str,
        side: OrderSide,
        size: Decimal,
        entry_price: Decimal,
        mark_price: Decimal,
        unrealized_pnl: Decimal,
        leverage: Decimal,
        liquidation_price: Decimal | None = None,
        is_open: bool = True,
    ) -> None:
        self.symbol = symbol
        self.side = side
        self.size = size
        self.entry_price = entry_price
        self.mark_price = mark_price
        self.unrealized_pnl = unrealized_pnl
        self.leverage = leverage
        self.liquidation_price = liquidation_price
        self.is_open = is_open


class Ticker:
    """Market ticker data."""

    def __init__(  # noqa: PLR0913, PLR0917
        self,
        symbol: str,
        bid: Decimal,
        ask: Decimal,
        last: Decimal,
        funding_rate: Decimal | None = None,
        next_funding_time: int | None = None,
    ) -> None:
        self.symbol = symbol
        self.bid = bid
        self.ask = ask
        self.last = last
        self.funding_rate = funding_rate
        self.next_funding_time = next_funding_time


class RateLimiter:
    """Per-venue async rate limiter enforcing a minimum interval between calls."""

    def __init__(self, min_interval_ms: int) -> None:
        self.min_interval_ms = min_interval_ms
        self._last_call_ms: float | None = None
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        """Wait until the next call is allowed for this venue."""
        async with self._lock:
            now = time.monotonic() * 1000
            if self._last_call_ms is not None:
                elapsed = now - self._last_call_ms
                if elapsed < self.min_interval_ms:
                    wait_ms = self.min_interval_ms - elapsed
                    await asyncio.sleep(wait_ms / 1000)
                    now = time.monotonic() * 1000
            self._last_call_ms = now


def _is_transient(error: Exception) -> bool:
    """Classify an error as transient (safe to retry) or permanent."""
    return isinstance(error, _TRANSIENT_ERRORS)


async def retry_transient(  # noqa: PLR0913
    fn: Callable[[], Any],
    *,
    max_attempts: int = 3,
    base_delay_ms: int = 250,
    max_delay_ms: int = 2000,
    jitter_ms: int = 300,
    venue: str = "unknown",
) -> Any:
    """Run ``fn`` with bounded jittered retry on transient errors only.

    Permanent errors are raised immediately. Transient errors are retried up
    to ``max_attempts`` times with exponential backoff plus bounded jitter.
    """
    last_error: Exception | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            return await fn()
        except _TRANSIENT_ERRORS as exc:
            last_error = exc
            logger.warning(
                "exchange_transient_error",
                venue=venue,
                attempt=attempt,
                max_attempts=max_attempts,
                error=type(exc).__name__,
                message=str(exc),
            )
            if attempt >= max_attempts:
                break
            delay_ms = min(
                max_delay_ms,
                base_delay_ms * (2 ** (attempt - 1)) + random.randint(0, jitter_ms),
            )
            await asyncio.sleep(delay_ms / 1000)
        except Exception as exc:  # permanent: do not retry
            logger.warning(
                "exchange_permanent_error",
                venue=venue,
                attempt=attempt,
                error=type(exc).__name__,
                message=str(exc),
            )
            raise
    assert last_error is not None
    raise last_error


class Exchange(ABC):
    """Abstract exchange interface."""

    @abstractmethod
    async def connect(self) -> None:
        """Establish connection to exchange."""

    @abstractmethod
    async def disconnect(self) -> None:
        """Close connection to exchange."""

    @abstractmethod
    async def fetch_ticker(self, symbol: str) -> Ticker:
        """Fetch ticker for a symbol."""

    @abstractmethod
    async def fetch_tickers(self, symbols: list[str]) -> dict[str, Ticker]:
        """Fetch tickers for multiple symbols."""

    @abstractmethod
    async def fetch_positions(self, symbols: list[str] | None = None) -> list[Position]:
        """Fetch open positions."""

    @abstractmethod
    async def fetch_balance(self) -> dict[str, Decimal]:
        """Fetch account balance."""

    @abstractmethod
    async def place_order(self, params: OrderParams) -> OrderResult:
        """Place an order."""

    @abstractmethod
    async def cancel_order(self, order_id: str, symbol: str) -> bool:
        """Cancel an order."""

    @abstractmethod
    async def fetch_open_orders(self, symbol: str | None = None) -> list[OrderResult]:
        """Fetch open orders."""

    @abstractmethod
    async def fetch_funding_rate(self, symbol: str) -> Decimal:
        """Fetch current funding rate."""

    @abstractmethod
    async def fetch_funding_history(
        self, symbol: str, since: int | None = None, limit: int = 100
    ) -> list[dict[str, Any]]:
        """Fetch funding payment history."""


class BybitExchange(Exchange):
    """Bybit exchange implementation backed by ccxt.

    Maintains separate spot and swap (linear) instances sharing the same
    credentials. Each venue has its own rate limiter. All calls are wrapped
    in a timeout and bounded jittered retry on transient errors.
    """

    def __init__(self, settings: Any = None) -> None:
        self.settings = settings or _config_settings
        self._spot: Any = None
        self._swap: Any = None
        self._rate_limiters: dict[str, RateLimiter] = {
            "spot": RateLimiter(min_interval_ms=200),
            "swap": RateLimiter(min_interval_ms=200),
        }
        self._timeout_ms = 10000
        self._max_attempts = 3

    def _build(self, market_type: str) -> Any:
        exchange = ccxt.async_support.bybit(
            {
                "apiKey": self.settings.bybit_api_key.get_secret_value(),
                "secret": self.settings.bybit_api_secret.get_secret_value(),
                "enableRateLimit": True,
                "timeout": self._timeout_ms,
            }
        )
        if self.settings.bybit_testnet:
            exchange.set_sandbox_mode(True)
        exchange.options["defaultType"] = market_type
        return exchange

    @property
    def spot(self) -> Any:
        if self._spot is None:
            self._spot = self._build("spot")
        return self._spot

    @property
    def swap(self) -> Any:
        if self._swap is None:
            self._swap = self._build("swap")
        return self._swap

    async def connect(self) -> None:
        """Initialize both exchange instances (lazy, no network yet)."""
        # ccxt instances connect lazily on first request; just touch them.
        _ = self.spot
        _ = self.swap
        logger.info("exchange_connected", testnet=self.settings.bybit_testnet)

    async def disconnect(self) -> None:
        """Close both exchange connections."""
        for venue, exchange in (("spot", self._spot), ("swap", self._swap)):
            if exchange is not None:
                try:
                    await exchange.close()
                except Exception as exc:  # noqa: BLE001
                    logger.warning("exchange_close_failed", venue=venue, error=str(exc))
        self._spot = None
        self._swap = None
        logger.info("exchange_disconnected")

    async def _call(
        self,
        venue: str,
        fn: Callable[[], Any],
    ) -> Any:
        """Run a venue call with rate limiting, timeout, and transient retry."""
        limiter = self._rate_limiters[venue]
        await limiter.acquire()

        async def _timed() -> Any:
            return await asyncio.wait_for(fn(), timeout=self._timeout_ms / 1000)

        return await retry_transient(
            _timed,
            max_attempts=self._max_attempts,
            venue=venue,
        )

    def _map_ticker(self, symbol: str, raw: dict[str, Any]) -> Ticker:
        return Ticker(
            symbol=symbol,
            bid=Decimal(str(raw.get("bid", 0) or 0)),
            ask=Decimal(str(raw.get("ask", 0) or 0)),
            last=Decimal(str(raw.get("last", 0) or 0)),
            funding_rate=(
                Decimal(str(raw.get("fundingRate", 0) or 0))
                if raw.get("fundingRate") is not None
                else None
            ),
            next_funding_time=raw.get("nextFundingTime"),
        )

    def _map_position(self, raw: dict[str, Any]) -> Position:
        side_raw = str(raw.get("side", "long")).lower()
        side = OrderSide.BUY if side_raw == "long" else OrderSide.SELL
        return Position(
            symbol=str(raw.get("symbol", "")),
            side=side,
            size=Decimal(str(raw.get("contracts", raw.get("size", 0)) or 0)),
            entry_price=Decimal(str(raw.get("entryPrice", 0) or 0)),
            mark_price=Decimal(str(raw.get("markPrice", 0) or 0)),
            unrealized_pnl=Decimal(str(raw.get("unrealizedPnl", 0) or 0)),
            leverage=Decimal(str(raw.get("leverage", 1) or 1)),
            liquidation_price=(
                Decimal(str(raw.get("liquidationPrice", 0) or 0))
                if raw.get("liquidationPrice") not in (None, 0, "0")
                else None
            ),
            is_open=bool(raw.get("isOpen", True)),
        )

    def _map_order_result(self, raw: dict[str, Any]) -> OrderResult:
        side_raw = str(raw.get("side", "buy")).lower()
        side = OrderSide.BUY if side_raw == "buy" else OrderSide.SELL
        return OrderResult(
            order_id=str(raw.get("id", "")),
            client_order_id=raw.get("clientOrderId"),
            symbol=str(raw.get("symbol", "")),
            side=side,
            qty=Decimal(str(raw.get("amount", 0) or 0)),
            price=(
                Decimal(str(raw["price"]))
                if raw.get("price") not in (None, "")
                else None
            ),
            status=str(raw.get("status", "open")),
            filled_qty=Decimal(str(raw.get("filled", 0) or 0)),
            avg_price=(
                Decimal(str(raw["average"]))
                if raw.get("average") not in (None, "")
                else None
            ),
        )

    async def fetch_ticker(self, symbol: str) -> Ticker:
        raw = await self._call("spot", lambda: self.spot.fetch_ticker(symbol))
        return self._map_ticker(symbol, raw)

    async def fetch_tickers(self, symbols: list[str]) -> dict[str, Ticker]:
        raw_map = await self._call("spot", lambda: self.spot.fetch_tickers(symbols))
        return {sym: self._map_ticker(sym, raw_map[sym]) for sym in symbols if sym in raw_map}

    async def fetch_positions(self, symbols: list[str] | None = None) -> list[Position]:
        raw_list = await self._call("swap", lambda: self.swap.fetch_positions(symbols))
        positions: list[Position] = []
        for raw in raw_list or []:
            if Decimal(str(raw.get("contracts", raw.get("size", 0)) or 0)) == 0:
                continue
            positions.append(self._map_position(raw))
        return positions

    async def fetch_balance(self) -> dict[str, Decimal]:
        raw = await self._call("swap", self.swap.fetch_balance)
        result: dict[str, Decimal] = {}
        for currency, info in (raw.get("total", {}) or {}).items():
            try:
                result[currency] = Decimal(str(info))
            except Exception:  # noqa: BLE001
                continue
        return result

    async def place_order(self, params: OrderParams) -> OrderResult:
        exchange = self.spot if params.market_type == "spot" else self.swap

        ccxt_params: dict[str, Any] = {}
        if params.client_order_id:
            ccxt_params["clientOrderId"] = params.client_order_id
        if params.reduce_only:
            ccxt_params["reduceOnly"] = True
        if params.post_only and params.order_type == OrderType.MARKET:
            # post_only is meaningless for market orders; drop it.
            ccxt_params.pop("postOnly", None)
        elif params.post_only:
            ccxt_params["postOnly"] = True

        raw = await self._call(
            params.market_type,
            lambda: exchange.create_order(
                symbol=params.symbol,
                type=str(params.order_type),
                side=str(params.side),
                amount=float(params.qty),
                price=(float(params.price) if params.price is not None else None),
                params=ccxt_params,
            ),
        )
        return self._map_order_result(raw)

    async def cancel_order(self, order_id: str, symbol: str) -> bool:
        try:
            await self._call("swap", lambda: self.swap.cancel_order(order_id, symbol))
        except Exception as exc:  # noqa: BLE001
            logger.exception(
                "cancel_order_failed",
                order_id=order_id,
                symbol=symbol,
                error=str(exc),
            )
            return False
        else:
            return True

    async def fetch_open_orders(self, symbol: str | None = None) -> list[OrderResult]:
        raw_list = await self._call("swap", lambda: self.swap.fetch_open_orders(symbol))
        return [self._map_order_result(r) for r in (raw_list or [])]

    async def fetch_funding_rate(self, symbol: str) -> Decimal:
        raw = await self._call("swap", lambda: self.swap.fetch_funding_rate(symbol))
        return Decimal(str(raw.get("fundingRate", 0) or 0))

    async def fetch_funding_history(
        self, symbol: str, since: int | None = None, limit: int = 100
    ) -> list[dict[str, Any]]:
        return cast(
            list[dict[str, Any]],
            await self._call(
                "swap",
                lambda: self.swap.fetch_funding_history(
                    symbol, since=since, limit=limit
                ),
            ),
        )


def create_exchange() -> Exchange:
    """Factory function to create a Bybit exchange instance."""
    return BybitExchange()
