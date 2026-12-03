"""Market data structures, ccxt fetching, and validation."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import Any

import ccxt.async_support as ccxt


class OrderSide(StrEnum):
    BUY = "buy"
    SELL = "sell"


class DataError(Exception):
    """Typed error raised when market data fails validation.

    Callers catch this and skip the offending tick.
    """

    def __init__(
        self,
        reason: str,
        code: str = "data_error",
        detail: dict[str, Any] | None = None,
    ) -> None:
        self.reason = reason
        self.code = code
        self.detail = detail or {}
        super().__init__(reason)


@dataclass(frozen=True, slots=True)
class Position:
    """Position representation."""

    symbol: str
    side: OrderSide
    size: Decimal
    entry_price: Decimal
    mark_price: Decimal
    unrealized_pnl: Decimal
    leverage: Decimal
    liquidation_price: Decimal | None = None
    is_open: bool = True


@dataclass(frozen=True, slots=True)
class MarketData:
    """Container for a market data snapshot."""

    symbol: str
    timestamp: int  # Unix milliseconds
    bid: Decimal
    ask: Decimal
    mid: Decimal
    spread_bps: Decimal
    funding_rate: Decimal | None = None
    next_funding_time: int | None = None
    mark_price: Decimal | None = None
    index_price: Decimal | None = None
    funding_interval_hours: int | None = None
    basis_bps: Decimal | None = None
    open_interest: Decimal | None = None
    volume_24h: Decimal | None = None


@dataclass(frozen=True, slots=True)
class FundingData:
    """Funding rate data point."""

    symbol: str
    timestamp: int  # Unix milliseconds
    funding_rate: Decimal
    funding_interval_hours: int
    mark_price: Decimal


@dataclass(frozen=True, slots=True)
class Ticker:
    """Normalized ticker from a swap exchange."""

    symbol: str
    timestamp: int
    bid: Decimal
    ask: Decimal
    last: Decimal
    mark_price: Decimal | None = None
    index_price: Decimal | None = None
    funding_rate: Decimal | None = None
    funding_interval_hours: int | None = None
    next_funding_time: int | None = None


@dataclass(frozen=True, slots=True)
class OrderBookTop:
    """Top of the order book."""

    symbol: str
    timestamp: int
    bid: Decimal
    ask: Decimal


@dataclass(frozen=True, slots=True)
class OHLCV:
    """Single OHLCV candle."""

    symbol: str
    timestamp: int  # Unix milliseconds
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal


def calculate_mid(bid: Decimal, ask: Decimal) -> Decimal:
    """Calculate mid price from bid/ask."""
    return (bid + ask) / Decimal("2")


def calculate_spread_bps(bid: Decimal, ask: Decimal) -> Decimal:
    """Calculate spread in basis points."""
    mid = calculate_mid(bid, ask)
    if mid == 0:
        return Decimal("0")
    return ((ask - bid) / mid) * Decimal("10000")


def annualize_funding(rate: Decimal, interval_hours: int) -> Decimal:
    """Annualize a funding rate."""
    periods_per_year = Decimal("8760") / Decimal(str(interval_hours))
    return rate * periods_per_year


def validate_market_data(data: MarketData, max_spread_bps: Decimal) -> bool:
    """Validate market data quality."""
    if data.bid <= 0 or data.ask <= 0:
        return False
    if data.ask <= data.bid:
        return False
    return not data.spread_bps > max_spread_bps


# --- Validators ---


def validate_funding_interval(value: Any) -> int:
    """Parse and validate a funding interval in hours."""
    if value is None:
        raise DataError("funding_interval not present", code="missing_funding_interval")
    try:
        raw = int(value)
    except (TypeError, ValueError) as exc:
        raise DataError(
            f"funding_interval not parseable: {value!r}",
            code="invalid_funding_interval",
        ) from exc
    # ccxt may report the interval in milliseconds; normalize to hours.
    hours = raw // 3_600_000 if raw >= 1_000 else raw
    if hours <= 0:
        raise DataError(
            f"funding_interval must be positive: {hours}",
            code="invalid_funding_interval",
        )
    return hours


def validate_timestamps_monotonic(timestamps: list[int]) -> None:
    """Ensure timestamps strictly increase."""
    for i in range(1, len(timestamps)):
        if timestamps[i] <= timestamps[i - 1]:
            raise DataError(
                f"timestamps not monotonic at index {i}: "
                f"{timestamps[i - 1]} >= {timestamps[i]}",
                code="non_monotonic_timestamps",
            )


def validate_no_gaps(timestamps: list[int], interval_ms: int) -> None:
    """Ensure no gap between consecutive timestamps exceeds one interval."""
    if len(timestamps) < 2:
        return
    for i in range(1, len(timestamps)):
        gap = timestamps[i] - timestamps[i - 1]
        if gap > interval_ms:
            raise DataError(
                f"gap of {gap}ms exceeds interval {interval_ms}ms at index {i}",
                code="timestamp_gap",
            )


def validate_positive_price(value: Decimal | None, name: str) -> None:
    """Require a price to be present and strictly positive."""
    if value is None or value <= 0:
        raise DataError(
            f"{name} must be positive, got {value!r}",
            code="non_positive_price",
        )


def validate_mark_index_basis(
    mark_price: Decimal | None,
    index_price: Decimal | None,
) -> None:
    """Require both mark and index prices to be present so a basis exists."""
    if mark_price is None:
        raise DataError("mark_price is missing", code="missing_mark_price")
    if index_price is None:
        raise DataError("index_price is missing", code="missing_index_price")
    validate_positive_price(mark_price, "mark_price")
    validate_positive_price(index_price, "index_price")


def validate_volume_positive(volume: Decimal | None, name: str = "volume") -> None:
    """Require volume to be present and strictly positive."""
    if volume is None or volume <= 0:
        raise DataError(
            f"{name} must be positive, got {volume!r}",
            code="non_positive_volume",
        )


def validate_funding_point(raw: dict[str, Any], symbol: str, interval_hours: int) -> FundingData:
    """Validate and normalize a single funding history point."""
    timestamp = int(raw.get("timestamp", 0) or 0)
    rate = Decimal(str(raw.get("fundingRate", 0)))
    mark_price = Decimal(str(raw.get("markPrice", raw.get("mark_price", 0)) or 0))
    validate_positive_price(mark_price, "mark_price")
    return FundingData(
        symbol=symbol,
        timestamp=timestamp,
        funding_rate=rate,
        funding_interval_hours=interval_hours,
        mark_price=mark_price,
    )


def validate_funding_history(
    raw_list: list[dict[str, Any]],
    symbol: str,
) -> list[FundingData]:
    """Validate a funding history response and return typed points."""
    if not raw_list:
        return []
    interval_hours: int | None = None
    points: list[FundingData] = []
    for raw in raw_list:
        if interval_hours is None:
            interval_hours = validate_funding_interval(raw.get("fundingInterval"))
        points.append(validate_funding_point(raw, symbol, interval_hours))
    assert interval_hours is not None
    timestamps = [p.timestamp for p in points]
    validate_timestamps_monotonic(timestamps)
    interval_ms = interval_hours * 3_600_000
    validate_no_gaps(timestamps, interval_ms)
    return points


def validate_ticker(raw: dict[str, Any], symbol: str) -> Ticker:
    """Validate and normalize a ticker response."""
    mark_raw = raw.get("markPrice", raw.get("mark_price"))
    index_raw = raw.get("indexPrice", raw.get("index_price"))
    if mark_raw is None:
        raise DataError("mark_price is missing", code="missing_mark_price")
    if index_raw is None:
        raise DataError("index_price is missing", code="missing_index_price")
    mark_price = Decimal(str(mark_raw) or 0)
    index_price = Decimal(str(index_raw) or 0)
    bid = Decimal(str(raw.get("bid", 0) or 0))
    ask = Decimal(str(raw.get("ask", 0) or 0))
    last = Decimal(str(raw.get("last", 0) or 0))
    validate_mark_index_basis(mark_price, index_price)
    validate_positive_price(bid, "bid")
    validate_positive_price(ask, "ask")
    validate_positive_price(last, "last")
    timestamp = int(raw.get("timestamp", 0) or 0)
    funding_rate_raw = raw.get("fundingRate")
    funding_rate = Decimal(str(funding_rate_raw)) if funding_rate_raw is not None else None
    funding_interval_hours: int | None = None
    if raw.get("fundingInterval") is not None:
        funding_interval_hours = validate_funding_interval(raw.get("fundingInterval"))
    next_funding_time = raw.get("nextFundingTime")
    return Ticker(
        symbol=symbol,
        timestamp=timestamp,
        bid=bid,
        ask=ask,
        last=last,
        mark_price=mark_price,
        index_price=index_price,
        funding_rate=funding_rate,
        funding_interval_hours=funding_interval_hours,
        next_funding_time=int(next_funding_time) if next_funding_time is not None else None,
    )


def validate_order_book_top(raw: dict[str, Any], symbol: str) -> OrderBookTop:
    """Validate and normalize the top of an order book."""
    bids = raw.get("bids") or []
    asks = raw.get("asks") or []
    if not bids or not asks:
        raise DataError("order book is empty", code="empty_order_book")
    bid = Decimal(str(bids[0][0]))
    ask = Decimal(str(asks[0][0]))
    validate_positive_price(bid, "bid")
    validate_positive_price(ask, "ask")
    timestamp = int(raw.get("timestamp", 0) or 0)
    return OrderBookTop(symbol=symbol, timestamp=timestamp, bid=bid, ask=ask)


def validate_ohlcv(
    raw_list: list[list[Any]],
    symbol: str,
    timeframe: str,
) -> list[OHLCV]:
    """Validate and normalize an OHLCV response."""
    interval_ms = timeframe_to_ms(timeframe)
    candles: list[OHLCV] = []
    for raw in raw_list:
        timestamp = int(raw[0])
        open_price = Decimal(str(raw[1]))
        high = Decimal(str(raw[2]))
        low = Decimal(str(raw[3]))
        close = Decimal(str(raw[4]))
        volume = Decimal(str(raw[5]))
        validate_positive_price(open_price, "open")
        validate_positive_price(high, "high")
        validate_positive_price(low, "low")
        validate_positive_price(close, "close")
        validate_volume_positive(volume, "volume")
        candles.append(
            OHLCV(
                symbol=symbol,
                timestamp=timestamp,
                open=open_price,
                high=high,
                low=low,
                close=close,
                volume=volume,
            )
        )
    timestamps = [c.timestamp for c in candles]
    validate_timestamps_monotonic(timestamps)
    validate_no_gaps(timestamps, interval_ms)
    return candles


def timeframe_to_ms(timeframe: str) -> int:
    """Convert a ccxt timeframe string to milliseconds."""
    if len(timeframe) < 2:
        raise DataError(f"unsupported timeframe: {timeframe}", code="invalid_timeframe")
    unit = timeframe[-1]
    try:
        num = int(timeframe[:-1])
    except ValueError as exc:
        raise DataError(f"unsupported timeframe: {timeframe}", code="invalid_timeframe") from exc
    multipliers = {
        "m": 60_000,
        "h": 3_600_000,
        "d": 86_400_000,
        "w": 604_800_000,
    }
    if unit not in multipliers:
        raise DataError(f"unsupported timeframe: {timeframe}", code="invalid_timeframe")
    return num * multipliers[unit]


# --- Exchange fetcher ---


class MarketDataFetcher:
    """Fetch market data via ccxt with separate spot and swap instances.

    Both instances share the same credentials; only the market type differs.
    """

    def __init__(self, settings: Any = None) -> None:
        from trading.config import settings as default_settings

        self.settings = settings or default_settings
        self._spot: Any = None
        self._swap: Any = None

    def _build(self, market_type: str) -> Any:
        exchange = ccxt.async_support.bybit(
            {
                "apiKey": self.settings.bybit_api_key.get_secret_value(),
                "secret": self.settings.bybit_api_secret.get_secret_value(),
                "enableRateLimit": True,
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

    async def close(self) -> None:
        """Close both exchange connections."""
        for exchange in (self._spot, self._swap):
            if exchange is not None:
                await exchange.close()

    async def _store_raw(
        self,
        conn: Any,
        symbol: str,
        source: str,
        payload: dict[str, Any],
    ) -> None:
        """Store raw exchange JSON to the DB before parsing."""
        from trading.db import RawMarketDataRepo

        await RawMarketDataRepo.insert(conn, symbol, source, payload)

    async def fetch_funding_rate(
        self,
        symbol: str,
        conn: Any | None = None,
    ) -> tuple[Decimal, int]:
        """Fetch current funding rate and interval from the swap market."""
        raw = await self.swap.fetch_funding_rate(symbol)
        if conn is not None:
            await self._store_raw(conn, symbol, "funding_rate", raw)
        rate = Decimal(str(raw.get("fundingRate", 0) or 0))
        interval_hours = validate_funding_interval(raw.get("fundingInterval"))
        return rate, interval_hours

    async def fetch_funding_history(
        self,
        symbol: str,
        conn: Any | None = None,
        since: int | None = None,
        limit: int = 100,
    ) -> list[FundingData]:
        """Fetch funding rate history from the swap market."""
        raw_list = await self.swap.fetch_funding_rate_history(
            symbol, since=since, limit=limit
        )
        if conn is not None:
            await self._store_raw(
                conn, symbol, "funding_history", {"symbol": symbol, "data": raw_list}
            )
        return validate_funding_history(raw_list, symbol)

    async def fetch_ticker(
        self,
        symbol: str,
        conn: Any | None = None,
    ) -> Ticker:
        """Fetch ticker with mark price, index price, and funding from swap."""
        raw = await self.swap.fetch_ticker(symbol)
        if conn is not None:
            await self._store_raw(conn, symbol, "ticker", raw)
        return validate_ticker(raw, symbol)

    async def fetch_order_book_top(
        self,
        symbol: str,
        conn: Any | None = None,
    ) -> OrderBookTop:
        """Fetch the top of the spot order book."""
        raw = await self.spot.fetch_order_book(symbol, limit=1)
        if conn is not None:
            await self._store_raw(conn, symbol, "order_book", raw)
        return validate_order_book_top(raw, symbol)

    async def fetch_ohlcv(
        self,
        symbol: str,
        timeframe: str = "1m",
        conn: Any | None = None,
        since: int | None = None,
        limit: int = 100,
        market_type: str = "spot",
    ) -> list[OHLCV]:
        """Fetch OHLCV candles from spot or swap."""
        exchange = self.spot if market_type == "spot" else self.swap
        raw_list = await exchange.fetch_ohlcv(
            symbol, timeframe=timeframe, since=since, limit=limit
        )
        if conn is not None:
            await self._store_raw(
                conn,
                symbol,
                "ohlcv",
                {"symbol": symbol, "timeframe": timeframe, "data": raw_list},
            )
        return validate_ohlcv(raw_list, symbol, timeframe)
