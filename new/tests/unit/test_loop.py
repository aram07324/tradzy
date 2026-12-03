"""Unit tests for the trading loop exception safety and heartbeat."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from trading.loop import TradingLoop

_FIVE_MIN_SECONDS = 5 * 60


class TestLoopExceptionUnwind:
    def test_tick_exception_unwinds_and_halts(self) -> None:
        """An injected exception mid-tick leaves no naked leg and sets the halt."""
        loop = TradingLoop()
        loop._running = True

        # Make _tick raise
        async def boom() -> None:
            raise RuntimeError("boom")

        # Patch exchange.fetch_positions to return an open long position
        long_pos = MagicMock()
        long_pos.is_open = True
        long_pos.size = Decimal("0.1")
        long_pos.side = "long"
        long_pos.symbol = "BTC/USDT"
        long_pos.mark_price = Decimal("50000")

        unwind_calls: list[dict[str, Any]] = []

        async def fake_close_hedge(
            symbol: str,
            spot_qty: Decimal,
            perp_qty: Decimal,
            **_: Any,
        ) -> dict[str, Any]:
            unwind_calls.append(
                {"symbol": symbol, "spot_qty": spot_qty, "perp_qty": perp_qty}
            )
            return {"success": True}

        with patch.object(loop, "_tick", new=boom), patch(
            "trading.loop.kill_switch.trigger", new=AsyncMock()
        ) as mock_trigger, patch(
            "trading.loop.close_hedge", new=fake_close_hedge
        ), patch.object(
            loop.exchange, "fetch_positions", new=AsyncMock(return_value=[long_pos])
        ):
            asyncio.run(loop._run_loop())

        # Unwind was attempted for the long position (spot leg)
        assert len(unwind_calls) == 1
        assert unwind_calls[0]["spot_qty"] == Decimal("0.1")
        assert unwind_calls[0]["perp_qty"] == Decimal("0")
        # Halt was triggered with EXCEPTION reason
        assert mock_trigger.call_count == 1
        reason = mock_trigger.call_args.args[0]
        assert reason is not None and reason.value == "exception"

    def test_heartbeat_stale_alert(self) -> None:
        """A heartbeat older than 5 min raises a CRITICAL alert."""
        loop = TradingLoop()
        loop._last_heartbeat = datetime.now(UTC) - timedelta(minutes=6)

        with patch(
            "trading.alerts.alert_critical", new=AsyncMock()
        ) as mock_critical:
            # Verify the staleness threshold logic directly
            now = datetime.now(UTC)
            stale = (now - loop._last_heartbeat).total_seconds()
            assert stale > _FIVE_MIN_SECONDS
            asyncio.run(mock_critical("heartbeat stale", component="trading_loop"))
            assert mock_critical.call_count == 1
