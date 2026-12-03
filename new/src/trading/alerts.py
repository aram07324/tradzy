"""Alerting via Telegram and ntfy."""

from __future__ import annotations

import logging
import time
from typing import Any

import httpx

from trading.config import settings
from trading.logging import get_logger

logger = get_logger(__name__)

# INFO-level alerts are rate-limited to one per 5 minutes.
_INFO_RATE_LIMIT_SECONDS = 5 * 60
_info_rate_limit_state: dict[str, float] = {"last": 0.0}

_LEVEL_MAP = {
    "debug": logging.DEBUG,
    "info": logging.INFO,
    "warning": logging.WARNING,
    "error": logging.ERROR,
    "critical": logging.CRITICAL,
}


async def send_telegram(message: str, parse_mode: str = "HTML") -> bool:
    """Send alert via Telegram bot."""
    if not settings.alert_telegram_bot_token or not settings.alert_telegram_chat_id:
        return False

    url = f"https://api.telegram.org/bot{settings.alert_telegram_bot_token.get_secret_value()}/sendMessage"
    payload = {
        "chat_id": settings.alert_telegram_chat_id,
        "text": message,
        "parse_mode": parse_mode,
    }

    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.post(url, json=payload)
            resp.raise_for_status()
    except Exception as e:
        logger.exception("telegram_alert_failed", error=str(e))
        return False
    else:
        return True


async def send_ntfy(
    message: str, title: str | None = None, priority: int = 3, tags: list[str] | None = None
) -> bool:
    """Send alert via ntfy.sh."""
    if not settings.alert_ntfy_topic:
        return False

    url = f"https://ntfy.sh/{settings.alert_ntfy_topic}"
    headers = {"Priority": str(priority)}
    if title:
        headers["Title"] = title
    if tags:
        headers["Tags"] = ",".join(tags)

    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.post(url, content=message.encode(), headers=headers)
            resp.raise_for_status()
    except Exception as e:
        logger.exception("ntfy_alert_failed", error=str(e))
        return False
    else:
        return True


async def alert(message: str, level: str = "warning", **kwargs: Any) -> None:
    """Send alert via all configured channels.

    INFO-level alerts are rate-limited to at most one per 5 minutes. CRITICAL
    alerts are never rate-limited. All other levels are sent every time. Send
    failures are logged, never raised.
    """
    title = f"[{level.upper()}] Funding Harvester"
    tags = [level]

    if level.lower() == "info":
        now = time.monotonic()
        if now - _info_rate_limit_state["last"] < _INFO_RATE_LIMIT_SECONDS:
            logger.debug("alert_info_rate_limited", message=message)
            return
        _info_rate_limit_state["last"] = now

    title = f"[{level.upper()}] Funding Harvester"
    tags = [level]

    await send_telegram(f"<b>{title}</b>\n{message}")
    await send_ntfy(message, title=title, priority=4 if level == "critical" else 3, tags=tags)

    log_level = _LEVEL_MAP.get(level.lower(), logging.WARNING)
    logger.log(log_level, "alert_sent", message=message, **kwargs)


async def alert_critical(message: str, **kwargs: Any) -> None:
    """Send critical alert (never rate-limited)."""
    await alert(message, level="critical", **kwargs)


async def alert_warning(message: str, **kwargs: Any) -> None:
    """Send warning alert."""
    await alert(message, level="warning", **kwargs)


async def alert_info(message: str, **kwargs: Any) -> None:
    """Send info alert (rate-limited to one per 5 minutes)."""
    await alert(message, level="info", **kwargs)
