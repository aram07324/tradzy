"""Integration test for live testnet market data fetching."""

from __future__ import annotations

import pytest

from trading.data import MarketDataFetcher, validate_funding_history


@pytest.mark.testnet
async def test_fetch_live_btc_funding_history_validates():
    """Fetch live BTC funding history from Bybit testnet and validate it.

    Requires BYBIT_API_KEY / BYBIT_API_SECRET and network access to testnet.
    Skipped by default via the `not testnet` filter.
    """
    fetcher = MarketDataFetcher()
    try:
        history = await fetcher.fetch_funding_history("BTC/USDT:USDT")
    finally:
        await fetcher.close()

    assert len(history) > 0, "expected at least one funding point from testnet"
    # The fetcher already validates monotonic timestamps, no gaps, positive
    # prices, and parsed funding interval. Re-run the validator for clarity.
    raw = [
        {
            "timestamp": p.timestamp,
            "fundingRate": str(p.funding_rate),
            "markPrice": str(p.mark_price),
            "fundingInterval": p.funding_interval_hours,
        }
        for p in history
    ]
    revalidated = validate_funding_history(raw, "BTC/USDT")
    assert len(revalidated) == len(history)
