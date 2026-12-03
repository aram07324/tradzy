"""Prometheus metrics for the funding harvester.

All metrics are registered on a private :class:`prometheus_client.CollectorRegistry`
so the module is importable and testable without colliding with the default
registry. Gauge values are set directly; counters are incremented.
"""

from __future__ import annotations

from prometheus_client import (
    CollectorRegistry,
    Counter,
    Gauge,
    generate_latest,
)

registry = CollectorRegistry()

# --- Counters ---
ticks_total = Counter(
    "ticks_total",
    "Total number of trading loop ticks executed",
    registry=registry,
)
errors_total = Counter(
    "errors_total",
    "Total number of errors encountered",
    registry=registry,
    labelnames=("component",),
)
alerts_total = Counter(
    "alerts_total",
    "Total number of alerts sent",
    registry=registry,
    labelnames=("level",),
)
rebalances_total = Counter(
    "rebalances_total",
    "Total number of position rebalances executed",
    registry=registry,
)
opens_total = Counter(
    "opens_total",
    "Total number of positions opened",
    registry=registry,
)
closes_total = Counter(
    "closes_total",
    "Total number of positions closed",
    registry=registry,
)

# --- Gauges ---
open_positions = Gauge(
    "open_positions",
    "Number of currently open positions",
    registry=registry,
)
total_exposure = Gauge(
    "total_exposure",
    "Current total notional exposure across all positions",
    registry=registry,
)
funding_apr = Gauge(
    "funding_apr",
    "Current annualized funding rate (APR) per symbol",
    registry=registry,
    labelnames=("symbol",),
)
liq_distance = Gauge(
    "liq_distance",
    "Current liquidation distance per symbol",
    registry=registry,
    labelnames=("symbol",),
)
margin_ratio = Gauge(
    "margin_ratio",
    "Current margin ratio (equity / used margin)",
    registry=registry,
)
equity = Gauge(
    "equity",
    "Current account equity",
    registry=registry,
)
daily_pnl = Gauge(
    "daily_pnl",
    "Realized daily PnL",
    registry=registry,
)
heartbeat_age_seconds = Gauge(
    "heartbeat_age_seconds",
    "Age in seconds since the last successful heartbeat",
    registry=registry,
)


def inc_ticks() -> None:
    ticks_total.inc()


def inc_errors(component: str) -> None:
    errors_total.labels(component=component).inc()


def inc_alerts(level: str) -> None:
    alerts_total.labels(level=level).inc()


def inc_rebalances() -> None:
    rebalances_total.inc()


def inc_opens() -> None:
    opens_total.inc()


def inc_closes() -> None:
    closes_total.inc()


def set_open_positions(value: float) -> None:
    open_positions.set(value)


def set_total_exposure(value: float) -> None:
    total_exposure.set(value)


def set_funding_apr(symbol: str, value: float) -> None:
    funding_apr.labels(symbol=symbol).set(value)


def set_liq_distance(symbol: str, value: float) -> None:
    liq_distance.labels(symbol=symbol).set(value)


def set_margin_ratio(value: float) -> None:
    margin_ratio.set(value)


def set_equity(value: float) -> None:
    equity.set(value)


def set_daily_pnl(value: float) -> None:
    daily_pnl.set(value)


def set_heartbeat_age(value: float) -> None:
    heartbeat_age_seconds.set(value)


def metrics_output() -> bytes:
    """Return the Prometheus text-format exposition for all metrics."""
    return generate_latest(registry)
