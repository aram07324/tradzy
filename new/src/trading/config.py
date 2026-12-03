"""Configuration management using pydantic-settings."""

from __future__ import annotations

from decimal import Decimal
from enum import StrEnum
from typing import Annotated

from pydantic import Field, PostgresDsn, field_validator
from pydantic.types import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Mode(StrEnum):
    """Trading mode enumeration."""

    PAPER = "paper"
    TESTNET = "testnet"
    LIVE = "live"


class Settings(BaseSettings):
    """Application settings loaded from environment and .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="forbid",
        case_sensitive=False,
    )

    # Mode
    mode: Mode = Mode.PAPER

    # Symbols to trade
    symbols: Annotated[list[str], Field(min_length=1)] = ["BTC/USDT", "ETH/USDT"]

    # Risk limits
    max_total_exposure: Annotated[Decimal, Field(gt=0)] = Decimal("100000")
    max_positions: Annotated[int, Field(ge=1, le=10)] = 2
    funding_hurdle_apr: Annotated[Decimal, Field(ge=0)] = Decimal("0.05")
    rebalance_drift: Annotated[Decimal, Field(gt=0, le=1)] = Decimal("0.02")
    min_liq_distance: Annotated[Decimal, Field(gt=0, le=1)] = Decimal("0.15")

    # Entry/exit scoring
    fee_round_trip_pct: Annotated[Decimal, Field(ge=0)] = Decimal("0.001")
    expected_hold_days: Annotated[int, Field(gt=0)] = 1
    consecutive_settlements_below_hurdle: Annotated[int, Field(ge=1)] = 2

    # Sizing / margin
    max_leverage: Annotated[Decimal, Field(gt=0)] = Decimal("3")
    margin_ratio_floor: Annotated[Decimal, Field(gt=0, le=1)] = Decimal("0.10")

    # Halt thresholds
    daily_loss_halt: Annotated[Decimal, Field(gt=0, le=1)] = Decimal("0.02")
    drawdown_halt: Annotated[Decimal, Field(gt=0, le=1)] = Decimal("0.10")

    # Live bring-up safeguards
    live_first_notional: Annotated[Decimal, Field(gt=0)] = Decimal("500")
    confirm_live: bool = False

    # Database
    db_url: PostgresDsn

    # Bybit API credentials
    bybit_api_key: SecretStr
    bybit_api_secret: SecretStr
    bybit_testnet: bool = True

    # Alert credentials (Telegram/ntfy)
    alert_telegram_bot_token: SecretStr | None = None
    alert_telegram_chat_id: str | None = None
    alert_ntfy_topic: str | None = None

    # Logging
    log_level: str = "INFO"

    @field_validator("symbols", mode="before")
    @classmethod
    def parse_symbols(cls, v: str | list[str]) -> list[str]:
        if isinstance(v, str):
            return [s.strip() for s in v.split(",") if s.strip()]
        return v

    @field_validator(
        "max_total_exposure",
        "funding_hurdle_apr",
        "rebalance_drift",
        "min_liq_distance",
        "daily_loss_halt",
        "drawdown_halt",
        "max_leverage",
        "margin_ratio_floor",
        mode="before",
    )
    @classmethod
    def parse_decimal(cls, v: str | Decimal) -> Decimal:
        if isinstance(v, str):
            return Decimal(v)
        return v


settings = Settings()  # type: ignore[call-arg]
