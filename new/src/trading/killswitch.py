"""Kill switch and emergency halt mechanisms."""

from __future__ import annotations

import asyncio
import contextlib
import signal
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from trading.alerts import alert_critical, alert_info
from trading.config import settings
from trading.db import HaltStateRepo, transaction
from trading.exchange import Exchange, OrderParams, OrderSide, OrderType
from trading.logging import get_logger

logger = get_logger(__name__)


class HaltReason(StrEnum):
    """Reasons for trading halt."""
    DAILY_LOSS = "daily_loss"
    DRAWDOWN = "drawdown"
    LIQUIDATION_RISK = "liquidation_risk"
    RECONCILIATION_FAILURE = "reconciliation_failure"
    EXCHANGE_ERROR = "exchange_error"
    MANUAL = "manual"
    EXCEPTION = "exception"


@dataclass
class HaltState:
    """Current halt state."""
    halted: bool = False
    reason: HaltReason | None = None
    message: str = ""
    triggered_at: datetime | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


class KillSwitch:
    """Global kill switch for emergency stops."""

    def __init__(self) -> None:
        self._state = HaltState()
        self._lock = asyncio.Lock()
        self._callbacks: list[Callable[[HaltState], None]] = []

    @property
    def is_halted(self) -> bool:
        return self._state.halted

    @property
    def state(self) -> HaltState:
        return self._state

    def register_callback(self, callback: Callable[[HaltState], None]) -> None:
        """Register a callback to be notified of halt state changes."""
        self._callbacks.append(callback)

    async def trigger(self, reason: HaltReason, message: str, **metadata: Any) -> None:
        """Trigger the kill switch."""
        async with self._lock:
            if self._state.halted:
                logger.warning("kill_switch_already_halted", current_reason=self._state.reason)
                return

            self._state = HaltState(
                halted=True,
                reason=reason,
                message=message,
                triggered_at=datetime.now(UTC),
                metadata=metadata,
            )

            logger.critical(
                "kill_switch_triggered",
                reason=reason.value,
                message=message,
                **metadata,
            )
            await alert_critical(f"KILL SWITCH TRIGGERED: {reason.value} - {message}", **metadata)

            # Persist halt state so it survives restart (Safety Rule 5).
            try:
                async with transaction() as conn:
                    await HaltStateRepo.set(
                        conn,
                        halted=True,
                        reason=reason.value,
                        message=message,
                        triggered_at=self._state.triggered_at,
                        metadata=metadata,
                    )
            except Exception as e:  # noqa: BLE001
                logger.exception("halt_state_persist_failed", error=str(e))

            for callback in self._callbacks:
                try:
                    callback(self._state)
                except Exception as e:
                    logger.exception("kill_switch_callback_failed", error=str(e))

    async def halt(
        self,
        exchange: Exchange,
        reason: HaltReason = HaltReason.MANUAL,
        message: str = "Manual halt",
        **metadata: Any,
    ) -> None:
        """Halt trading: set halt state, cancel open orders, and notify."""
        await self.trigger(reason, message, **metadata)
        await self.cancel_all(exchange)

    async def flatten_all(
        self, exchange: Exchange, positions: list[Any] | None = None
    ) -> None:
        """Flatten every open position: close perps then spots on testnet."""
        if positions is None:
            positions = await exchange.fetch_positions(settings.symbols)

        for pos in positions:
            if not pos.is_open or pos.size == 0:
                continue
            side = OrderSide.SELL if pos.side == OrderSide.BUY else OrderSide.BUY
            await exchange.place_order(
                OrderParams(
                    symbol=pos.symbol,
                    side=side,
                    order_type=OrderType.MARKET,
                    qty=pos.size,
                    reduce_only=True,
                    market_type="swap",
                )
            )
        await alert_critical("KILL SWITCH FLATTENED ALL POSITIONS")

    async def cancel_all(self, exchange: Exchange) -> None:
        """Cancel all open orders."""
        orders = await exchange.fetch_open_orders()
        for order in orders:
            try:
                await exchange.cancel_order(order.order_id, order.symbol)
            except Exception as e:  # noqa: BLE001
                logger.exception(
                    "cancel_order_failed", order_id=order.order_id, error=str(e)
                )
        await alert_critical("KILL SWITCH CANCELED ALL OPEN ORDERS")

    async def reset(self, message: str = "Manual reset") -> None:
        """Reset the kill switch (requires manual intervention)."""
        async with self._lock:
            if not self._state.halted:
                return

            logger.warning("kill_switch_reset", previous_reason=self._state.reason, message=message)
            self._state = HaltState()
            await alert_info(f"Kill switch reset: {message}")

    def check_and_maybe_halt(
        self, condition: bool, reason: HaltReason, message: str, **metadata: Any
    ) -> bool:
        """Check condition and trigger halt if true. Returns True if halted."""
        if condition:
            # Schedule the async trigger
            asyncio.create_task(self.trigger(reason, message, **metadata))
            return True
        return False


# Global instance
kill_switch = KillSwitch()


def setup_signal_handlers(loop: asyncio.AbstractEventLoop) -> None:
    """Setup signal handlers for graceful shutdown."""
    def handle_signal(sig: int) -> None:
        logger.info("signal_received", signal=sig)
        asyncio.create_task(kill_switch.trigger(HaltReason.MANUAL, f"Signal {sig} received"))

    for sig in (signal.SIGTERM, signal.SIGINT):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, handle_signal, sig)
