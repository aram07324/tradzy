"""Structured JSON logging with API key redaction."""

from __future__ import annotations

import logging
import sys
from datetime import UTC
from typing import Any, cast

import structlog
from structlog.types import EventDict, Processor

from trading.config import settings


def redact_secrets(
    _: Any, __: Any, event_dict: EventDict
) -> EventDict:
    """Redact sensitive fields from log events."""
    sensitive_keys: set[str] = {
        "api_key",
        "api_secret",
        "secret",
        "password",
        "token",
        "authorization",
        "signature",
        "bybit_api_key",
        "bybit_api_secret",
        "alert_telegram_bot_token",
    }

    def redact(obj: Any, path: tuple[str, ...] = ()) -> Any:
        if isinstance(obj, dict):
            return {
                k: redact(v, path + (k,))
                if k.lower() not in sensitive_keys
                else "***REDACTED***"
                for k, v in obj.items()
            }
        if isinstance(obj, list):
            return [redact(item, path) for item in obj]
        return obj

    return cast(EventDict, redact(event_dict))


def add_timestamp(_: Any, __: Any, event_dict: EventDict) -> EventDict:
    """Add UTC ISO-8601 timestamp."""
    from datetime import datetime as dt

    event_dict["timestamp"] = dt.now(UTC).isoformat()
    return event_dict


def add_level(_: Any, __: Any, event_dict: EventDict) -> EventDict:
    """Ensure level is present."""
    if "level" not in event_dict:
        event_dict["level"] = "info"
    return event_dict


def configure_logging() -> None:
    """Configure structlog for JSON output with redaction."""
    processors: list[Processor] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.filter_by_level,
        add_timestamp,
        add_level,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.add_log_level,
        structlog.stdlib.PositionalArgumentsFormatter(),
        redact_secrets,
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
        structlog.processors.UnicodeDecoder(),
        structlog.processors.JSONRenderer(),
    ]

    structlog.configure(
        processors=processors,
        wrapper_class=structlog.stdlib.BoundLogger,
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=True,
    )

    # Configure stdlib logging
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(message)s"))
    root_logger = logging.getLogger()
    root_logger.handlers = [handler]
    root_logger.setLevel(settings.log_level.upper())


def get_logger(name: str) -> "structlog.stdlib.BoundLogger":
    """Get a structured logger instance."""
    return cast("structlog.stdlib.BoundLogger", structlog.get_logger(name))
