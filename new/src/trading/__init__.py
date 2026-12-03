"""Trading package for delta-neutral funding rate harvester."""

from __future__ import annotations

from trading.alerts import alert, alert_critical, alert_info, alert_warning
from trading.backtest import BacktestConfig, BacktestResult, run_backtest
from trading.config import Mode, settings
from trading.data import (
    OHLCV,
    DataError,
    FundingData,
    MarketData,
    MarketDataFetcher,
    OrderBookTop,
)
from trading.db import (
    EquityRepo,
    EventsRepo,
    FillsRepo,
    HeartbeatsRepo,
    LegsRepo,
    OrdersRepo,
    PositionsRepo,
    RawMarketDataRepo,
    acquire,
    close_pool,
    init_pool,
    rollback_migration,
    run_migrations,
    transaction,
)
from trading.exchange import (
    BybitExchange,
    Exchange,
    OrderParams,
    OrderResult,
    OrderSide,
    OrderType,
    Position,
    Ticker,
    TimeInForce,
    create_exchange,
)
from trading.execution import (
    ExecutionPlan,
    ExecutionResult,
    HedgeResult,
    build_entry_orders,
    build_exit_orders,
    close_hedge,
    execute_pair,
    execute_with_retry,
    open_hedge,
    reconcile,
)
from trading.features import generate_signal
from trading.killswitch import HaltReason, HaltState, KillSwitch, kill_switch, setup_signal_handlers
from trading.logging import configure_logging, get_logger
from trading.loop import TradingLoop, run
from trading.portfolio import Portfolio, PortfolioPosition
from trading.risk import (
    RiskCheck,
    calculate_position_size,
    check_daily_loss_halt,
    check_drawdown_halt,
    check_liquidation_distance,
    check_market_data_quality,
    check_rebalance_drift,
)
from trading.screener import (
    PositionState,
    SymbolState,
    annualize_funding,
    entry_signal,
    exit_signal,
    net_hurdle,
    rank_symbols,
    screen_symbols,
)

__version__ = "0.1.0"

__all__ = [
    # Config
    "settings", "Mode",
    # Logging
    "configure_logging", "get_logger",
    # Database
    "init_pool", "close_pool", "acquire", "transaction",
    "run_migrations", "rollback_migration",
    "OrdersRepo", "FillsRepo", "PositionsRepo", "LegsRepo",
    "EquityRepo", "EventsRepo", "HeartbeatsRepo", "RawMarketDataRepo",
    # Exchange
    "Exchange", "BybitExchange", "create_exchange",
    "OrderParams", "OrderResult", "Position", "Ticker",
    "OrderSide", "OrderType", "TimeInForce",
    # Data
    "MarketData", "FundingData",
    "DataError", "MarketDataFetcher", "OHLCV", "OrderBookTop",
    # Features
    "generate_signal",
    # Screener
    "screen_symbols", "rank_symbols",
    "entry_signal", "exit_signal", "net_hurdle", "annualize_funding",
    "SymbolState", "PositionState",
    # Risk
    "check_daily_loss_halt", "check_drawdown_halt", "check_liquidation_distance",
    "check_market_data_quality", "calculate_position_size", "check_rebalance_drift",
    "RiskCheck",
    # Execution
    "ExecutionPlan", "ExecutionResult", "HedgeResult",
    "build_entry_orders", "build_exit_orders",
    "execute_pair", "execute_with_retry",
    "open_hedge", "close_hedge", "reconcile",
    # Portfolio
    "Portfolio", "PortfolioPosition",
    # Alerts
    "alert", "alert_critical", "alert_warning", "alert_info",
    # Kill switch
    "kill_switch", "KillSwitch", "HaltReason", "HaltState", "setup_signal_handlers",
    # Loop
    "TradingLoop", "run",
    # Backtest
    "BacktestConfig", "BacktestResult", "run_backtest",
]
