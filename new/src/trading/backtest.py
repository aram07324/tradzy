"""Funding replay harness — deterministic bar-by-bar backtest.

Replays historical funding rates and prices through the same screener, risk,
and portfolio logic used live. The book is delta-neutral (spot long +
perp short), so returns come from funding capture net of taker fees,
slippage, and margin cost. Fully deterministic: no clocks, no UUIDs, no
randomness — reruns are byte-identical.

Decision logic mirrors ``trading.screener.entry_signal`` /
``trading.screener.exit_signal`` and ``trading.risk.hedge_size`` but is
parameterized by :class:`BacktestConfig` so the harness does not depend on
global settings (and therefore on environment variables).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from math import sqrt

from trading.screener import annualize_funding

HOURS_PER_YEAR = Decimal("8760")
BPS = Decimal("10000")
MIN_REBALANCE_NOTIONAL = Decimal("10")


@dataclass(frozen=True, slots=True)
class BacktestBar:
    """A single replay bar: price snapshot plus the funding rate for that interval."""

    timestamp: int  # Unix milliseconds
    symbol: str
    spot_price: Decimal
    perp_price: Decimal
    funding_rate: Decimal  # per-interval funding rate (short perp receives when > 0)
    funding_interval_hours: int


@dataclass(frozen=True, slots=True)
class BacktestConfig:
    """Backtest configuration. All values are deterministic inputs."""

    start_date: datetime
    end_date: datetime
    symbols: list[str]
    initial_equity: Decimal = Decimal("100000")
    base_leverage: Decimal = Decimal("2")
    max_leverage: Decimal = Decimal("2")
    funding_hurdle_apr: Decimal = Decimal("0.05")
    rebalance_drift: Decimal = Decimal("0.02")
    min_liq_distance: Decimal = Decimal("0.15")
    daily_loss_halt: Decimal = Decimal("0.02")
    drawdown_halt: Decimal = Decimal("0.10")
    max_total_exposure: Decimal = Decimal("100000")
    max_positions: int = 1
    expected_hold_days: int = 1
    taker_fee_bps: Decimal = Decimal("5")  # 0.05%, applied to both legs
    spot_slippage_bps: Decimal = Decimal("3")  # 3bps on spot leg
    perp_slippage_bps: Decimal = Decimal("5")  # 5bps on perp leg
    margin_cost_bps_per_day: Decimal = Decimal("0")  # cost of tied-up margin per day
    funding_interval_hours: int = 8


@dataclass(frozen=True, slots=True)
class Trade:
    """A completed round trip."""

    symbol: str
    entry_timestamp: int
    exit_timestamp: int
    hold_bars: int
    entry_notional: Decimal
    exit_notional: Decimal
    funding_pnl: Decimal
    fees_paid: Decimal
    slippage_paid: Decimal
    net_pnl: Decimal


@dataclass(frozen=True, slots=True)
class BacktestResult:
    """Backtest results."""

    config: BacktestConfig
    total_return: Decimal  # net PnL in quote currency
    annualized_return: Decimal  # net APR as a decimal fraction
    sharpe_ratio: Decimal
    max_drawdown: Decimal  # decimal fraction
    total_trades: int
    win_rate: Decimal
    profit_factor: Decimal
    total_funding_earned: Decimal
    total_fees_paid: Decimal
    total_slippage_paid: Decimal
    total_margin_cost: Decimal
    equity_curve: list[tuple[int, Decimal]]
    daily_pnl: list[tuple[int, Decimal]]
    trades: list[Trade]
    rebalance_count: int
    bars_in_market: int
    total_bars: int

    @property
    def net_apr(self) -> Decimal:
        return self.annualized_return

    @property
    def time_in_market_pct(self) -> Decimal:
        if self.total_bars == 0:
            return Decimal("0")
        return (Decimal(self.bars_in_market) / Decimal(self.total_bars)) * Decimal("100")

    @property
    def time_in_cash_pct(self) -> Decimal:
        return Decimal("100") - self.time_in_market_pct

    @property
    def average_hold(self) -> Decimal:
        if self.total_trades == 0:
            return Decimal("0")
        return sum(t.hold_bars for t in self.trades) / Decimal(self.total_trades)

    @property
    def worst_single_day_loss(self) -> Decimal:
        if not self.daily_pnl:
            return Decimal("0")
        return min(pnl for _, pnl in self.daily_pnl)


class BacktestEngine:
    """Replay bars through the live screener/risk/portfolio logic."""

    def __init__(self, config: BacktestConfig, bars: list[BacktestBar]) -> None:
        self.config = config
        self.bars = sorted(bars, key=lambda b: b.timestamp)

    def run(self) -> BacktestResult:  # noqa: PLR0912,PLR0915
        cfg = self.config
        equity = cfg.initial_equity
        peak_equity = equity
        max_drawdown = Decimal("0")

        qty = Decimal("0")
        entry_spot = Decimal("0")
        entry_perp = Decimal("0")
        entry_ts = 0
        entry_equity = Decimal("0")
        bars_held = 0
        funding_accrued = Decimal("0")
        is_open = False

        total_funding = Decimal("0")
        total_fees = Decimal("0")
        total_slippage = Decimal("0")
        total_margin_cost = Decimal("0")
        rebalance_count = 0
        trades: list[Trade] = []
        equity_curve: list[tuple[int, Decimal]] = []
        bars_in_market = 0

        for bar in self.bars:
            if is_open:
                bars_held += 1
                bars_in_market += 1
                spot_notional = qty * bar.spot_price
                perp_notional = qty * bar.perp_price

                # Funding: short perp receives when rate > 0 (per interval).
                funding_pnl = bar.funding_rate * perp_notional
                equity += funding_pnl
                funding_accrued += funding_pnl
                if funding_pnl > 0:
                    total_funding += funding_pnl

                # Margin cost on tied-up margin, prorated per bar.
                margin_used = (
                    perp_notional / cfg.max_leverage if cfg.max_leverage > 0 else Decimal("0")
                )
                margin_cost = (
                    margin_used
                    * (cfg.margin_cost_bps_per_day / BPS)
                    * (Decimal(cfg.funding_interval_hours) / Decimal("24"))
                )
                equity -= margin_cost
                total_margin_cost += margin_cost

                # Liquidation check on the short leg.
                liq_breach = (
                    cfg.min_liq_distance > 0
                    and entry_perp > 0
                    and bar.perp_price
                    >= entry_perp * (Decimal("1") + cfg.min_liq_distance)
                )

                # Exit signal evaluation (mirrors screener.exit_signal).
                es_funding_apr = annualize_funding(
                    bar.funding_rate, cfg.funding_interval_hours
                )
                total_exposure = spot_notional + perp_notional
                exit_reason: str | None = None
                if bar.funding_rate < Decimal("0"):
                    exit_reason = "funding_negative"
                elif es_funding_apr < cfg.funding_hurdle_apr:
                    exit_reason = "funding_below_hurdle"
                elif liq_breach:
                    exit_reason = "liquidation_risk"
                elif total_exposure >= cfg.max_total_exposure:
                    exit_reason = "exposure_cap"

                # Rebalance check (delta drift) when no exit.
                target = max(spot_notional, perp_notional, Decimal("0"))
                drift = (
                    abs(spot_notional - perp_notional) / target
                    if target > 0
                    else Decimal("0")
                )
                if exit_reason is None and drift > cfg.rebalance_drift and target > 0:
                    rebalance_count += 1
                    qty = self._rebalance_qty(
                        bar, qty, spot_notional, perp_notional
                    )
                    spot_notional = qty * bar.spot_price
                    perp_notional = qty * bar.perp_price

                if exit_reason is not None:
                    fee, slip, trade_pnl, trade = self._close_trade(
                        bar,
                        qty,
                        entry_equity,
                        entry_ts,
                        bars_held,
                        funding_accrued,
                        equity,
                        cfg,
                    )
                    equity -= fee + slip
                    total_fees += fee
                    total_slippage += slip
                    trades.append(trade)
                    qty = Decimal("0")
                    entry_spot = Decimal("0")
                    entry_perp = Decimal("0")
                    entry_ts = 0
                    entry_equity = Decimal("0")
                    bars_held = 0
                    funding_accrued = Decimal("0")
                    is_open = False
            else:
                # Entry signal evaluation (mirrors screener.entry_signal).
                fee_hurdle = (
                    cfg.taker_fee_bps
                    / BPS
                    * (Decimal("365") / Decimal(cfg.expected_hold_days))
                )
                mean_apr = annualize_funding(
                    bar.funding_rate, cfg.funding_interval_hours
                )
                net_funding = mean_apr - fee_hurdle
                take_entry = mean_apr > Decimal("0") and net_funding > cfg.funding_hurdle_apr

                if take_entry:
                    opened = self._try_open(bar, cfg)
                    if opened is not None:
                        (
                            qty,
                            entry_spot,
                            entry_perp,
                            entry_ts,
                            bars_held,
                            funding_accrued,
                        ) = opened
                        fee, slip = self._fees_slippage(entry_spot * qty, cfg)
                        equity -= fee + slip
                        total_fees += fee
                        total_slippage += slip
                        entry_equity = equity
                        is_open = True

            # Record equity snapshot.
            equity_curve.append((bar.timestamp, equity))
            peak_equity = max(peak_equity, equity)
            drawdown = (
                (peak_equity - equity) / peak_equity if peak_equity > 0 else Decimal("0")
            )
            max_drawdown = max(max_drawdown, drawdown)

        return self._finalize(
            cfg,
            equity,
            equity_curve,
            total_funding,
            total_fees,
            total_slippage,
            total_margin_cost,
            rebalance_count,
            trades,
            bars_in_market,
            max_drawdown,
        )

    # --- helpers ---

    @staticmethod
    def _fees_slippage(notional: Decimal, cfg: BacktestConfig) -> tuple[Decimal, Decimal]:
        fee = notional * cfg.taker_fee_bps / BPS * Decimal("2")  # both legs
        slip = (
            notional * cfg.spot_slippage_bps / BPS
            + notional * cfg.perp_slippage_bps / BPS
        )
        return fee, slip

    @staticmethod
    def _rebalance_qty(
        bar: BacktestBar,
        qty: Decimal,
        spot_notional: Decimal,
        perp_notional: Decimal,
    ) -> Decimal:
        """Trade only the oversized leg back to target. Returns new qty."""
        if spot_notional > perp_notional:
            excess_notional = spot_notional - perp_notional
            excess_qty = (
                excess_notional / bar.spot_price if bar.spot_price > 0 else Decimal("0")
            )
            if excess_qty * bar.spot_price >= MIN_REBALANCE_NOTIONAL:
                return qty - excess_qty
        elif perp_notional > spot_notional:
            excess_notional = perp_notional - spot_notional
            excess_qty = (
                excess_notional / bar.perp_price if bar.perp_price > 0 else Decimal("0")
            )
            if excess_qty * bar.perp_price >= MIN_REBALANCE_NOTIONAL:
                return qty - excess_qty
        return qty

    @staticmethod
    def _try_open(
        bar: BacktestBar, cfg: BacktestConfig
    ) -> tuple[Decimal, Decimal, Decimal, int, int, Decimal] | None:
        """Attempt to open a hedge. Returns state tuple or None."""
        target_notional = cfg.initial_equity * cfg.base_leverage
        cap_notional = cfg.initial_equity * cfg.max_leverage
        notional = min(target_notional, cap_notional)
        lot_size = Decimal("0.001")
        min_notional = Decimal("10")
        price = bar.perp_price
        if (
            notional > 0
            and notional >= min_notional
            and price > 0
            and lot_size > 0
        ):
            qty = (notional / price // lot_size) * lot_size
            if qty > 0:
                notional = qty * price
                if notional >= cfg.max_total_exposure or cfg.max_positions <= 1:
                    qty = Decimal("0")
                if qty > 0:
                    return (
                        qty,
                        bar.spot_price,
                        bar.perp_price,
                        bar.timestamp,
                        0,
                        Decimal("0"),
                    )
        return None

    @staticmethod
    def _close_trade(  # noqa: PLR0913, PLR0917
        bar: BacktestBar,
        qty: Decimal,
        entry_equity: Decimal,
        entry_ts: int,
        bars_held: int,
        funding_accrued: Decimal,
        current_equity: Decimal,
        cfg: BacktestConfig,
    ) -> tuple[Decimal, Decimal, Decimal, Trade]:
        """Close both legs at current prices."""
        fee_spot, slip_spot = BacktestEngine._fees_slippage(
            qty * bar.spot_price, cfg
        )
        fee_perp, slip_perp = BacktestEngine._fees_slippage(
            qty * bar.perp_price, cfg
        )
        fee = fee_spot + fee_perp
        slip = slip_spot + slip_perp
        exit_notional = qty * bar.spot_price + qty * bar.perp_price
        trade_pnl = current_equity - fee - slip - entry_equity
        trade = Trade(
            symbol=bar.symbol,
            entry_timestamp=entry_ts,
            exit_timestamp=bar.timestamp,
            hold_bars=bars_held,
            entry_notional=Decimal("0"),
            exit_notional=exit_notional,
            funding_pnl=funding_accrued,
            fees_paid=fee,
            slippage_paid=slip,
            net_pnl=trade_pnl,
        )
        return fee, slip, trade_pnl, trade

    @staticmethod
    def _finalize(  # noqa: PLR0912,PLR0913,PLR0917
        cfg: BacktestConfig,
        equity: Decimal,
        equity_curve: list[tuple[int, Decimal]],
        total_funding: Decimal,
        total_fees: Decimal,
        total_slippage: Decimal,
        total_margin_cost: Decimal,
        rebalance_count: int,
        trades: list[Trade],
        bars_in_market: int,
        max_drawdown: Decimal,
    ) -> BacktestResult:
        total_return = equity - cfg.initial_equity
        total_hours = (
            (equity_curve[-1][0] - equity_curve[0][0]) / Decimal(3_600_000)
            if equity_curve
            else Decimal("0")
        )
        if total_return != 0 and cfg.initial_equity > 0 and total_hours > 0:
            annualized_return = (total_return / cfg.initial_equity) * (
                HOURS_PER_YEAR / total_hours
            )
        else:
            annualized_return = Decimal("0")

        # Sharpe from per-bar returns.
        returns: list[Decimal] = []
        prev_equity = cfg.initial_equity
        for _, eq in equity_curve:
            if prev_equity > 0:
                returns.append((eq - prev_equity) / prev_equity)
            prev_equity = eq
        if returns:
            mean_ret = sum(returns) / Decimal(len(returns))
            variance = sum((r - mean_ret) ** 2 for r in returns) / Decimal(len(returns))
            std_ret = variance.sqrt()
            periods_per_year = HOURS_PER_YEAR / Decimal(cfg.funding_interval_hours)
            if std_ret > 0:
                sharpe_ratio = (mean_ret / std_ret) * Decimal(
                    str(sqrt(float(periods_per_year)))
                )
            else:
                sharpe_ratio = Decimal("0")
        else:
            sharpe_ratio = Decimal("0")

        winning = sum(1 for t in trades if t.net_pnl > 0)
        win_rate = (
            (Decimal(winning) / Decimal(len(trades))) * Decimal("100")
            if trades
            else Decimal("0")
        )
        gross_profit = Decimal("0")
        gross_loss = Decimal("0")
        for t in trades:
            if t.net_pnl > 0:
                gross_profit += t.net_pnl
            else:
                gross_loss += abs(t.net_pnl)
        profit_factor = (
            gross_profit / gross_loss if gross_loss > 0 else Decimal("0")
        )

        # Daily PnL from equity curve day buckets.
        day_equity: dict[int, Decimal] = {}
        for ts, eq in equity_curve:
            day_equity[ts // 86_400_000] = eq
        sorted_days = sorted(day_equity)
        daily: list[tuple[int, Decimal]] = []
        prev_day_eq = cfg.initial_equity
        for d in sorted_days:
            daily.append((d, day_equity[d] - prev_day_eq))
            prev_day_eq = day_equity[d]

        return BacktestResult(
            config=cfg,
            total_return=total_return,
            annualized_return=annualized_return,
            sharpe_ratio=sharpe_ratio,
            max_drawdown=max_drawdown,
            total_trades=len(trades),
            win_rate=win_rate,
            profit_factor=profit_factor,
            total_funding_earned=total_funding,
            total_fees_paid=total_fees,
            total_slippage_paid=total_slippage,
            total_margin_cost=total_margin_cost,
            equity_curve=equity_curve,
            daily_pnl=daily,
            trades=trades,
            rebalance_count=rebalance_count,
            bars_in_market=bars_in_market,
            total_bars=len(equity_curve),
        )


def walk_forward(
    config: BacktestConfig, bars: list[BacktestBar]
) -> dict[str, BacktestResult | None]:
    """70/30 walk-forward: train on first 70%, test on held-out 30%.

    Parameters come from ``config`` only — nothing is fitted on the held-out
    third.
    """
    n = len(bars)
    cut = int(n * 0.7)
    train_bars = bars[:cut]
    test_bars = bars[cut:]
    return {
        "full": BacktestEngine(config, bars).run(),
        "train": BacktestEngine(config, train_bars).run() if train_bars else None,
        "test": BacktestEngine(config, test_bars).run() if test_bars else None,
    }


def render_markdown(result: BacktestResult) -> str:  # noqa: PLR0915
    """Render the backtest report to deterministic markdown."""

    def money(d: Decimal) -> str:
        return f"{d:,.2f}"

    def pct(d: Decimal) -> str:
        return f"{d * 100:.2f}%"

    lines: list[str] = []
    lines.append("# Backtest Report")
    lines.append("")
    lines.append("## Configuration")
    lines.append(f"- Symbols: {', '.join(result.config.symbols)}")
    lines.append(f"- Bars: {result.total_bars}")
    lines.append(f"- Initial Equity: {money(result.config.initial_equity)}")
    lines.append(f"- Base Leverage: {result.config.base_leverage}")
    lines.append(f"- Max Leverage: {result.config.max_leverage}")
    lines.append(f"- Funding Hurdle APR: {pct(result.config.funding_hurdle_apr)}")
    lines.append(f"- Rebalance Drift: {pct(result.config.rebalance_drift)}")
    lines.append(f"- Min Liq Distance: {pct(result.config.min_liq_distance)}")
    lines.append(f"- Max Total Exposure: {money(result.config.max_total_exposure)}")
    lines.append(f"- Max Positions: {result.config.max_positions}")
    lines.append(f"- Expected Hold Days: {result.config.expected_hold_days}")
    lines.append(f"- Taker Fee (bps): {result.config.taker_fee_bps}")
    lines.append(f"- Spot Slippage (bps): {result.config.spot_slippage_bps}")
    lines.append(f"- Perp Slippage (bps): {result.config.perp_slippage_bps}")
    lines.append(f"- Margin Cost (bps/day): {result.config.margin_cost_bps_per_day}")
    lines.append(f"- Funding Interval (hours): {result.config.funding_interval_hours}")
    lines.append("")
    lines.append("## Results")
    lines.append(f"- Net APR: {pct(result.net_apr)}")
    lines.append(f"- Sharpe Ratio: {result.sharpe_ratio:.4f}")
    lines.append(f"- Max Drawdown: {pct(result.max_drawdown)}")
    lines.append(f"- Average Hold: {result.average_hold:.2f} bars")
    lines.append(f"- Funding Captured: {money(result.total_funding_earned)}")
    lines.append(f"- Fees Paid: {money(result.total_fees_paid)}")
    lines.append(f"- Slippage Paid: {money(result.total_slippage_paid)}")
    lines.append(f"- Margin Cost: {money(result.total_margin_cost)}")
    lines.append(f"- Rebalances: {result.rebalance_count}")
    lines.append(f"- Worst Single-Day Loss: {money(result.worst_single_day_loss)}")
    lines.append(f"- Time in Market: {pct(result.time_in_market_pct)}")
    lines.append(f"- Time in Cash: {pct(result.time_in_cash_pct)}")
    lines.append(f"- Total Trades: {result.total_trades}")
    lines.append(f"- Win Rate: {pct(result.win_rate)}")
    lines.append(f"- Profit Factor: {result.profit_factor:.4f}")
    lines.append(f"- Total Return: {money(result.total_return)}")
    lines.append("")
    lines.append("## Equity Curve")
    lines.append("| timestamp | equity |")
    lines.append("|---|---|")
    for ts, eq in result.equity_curve:
        lines.append(f"| {ts} | {money(eq)} |")
    lines.append("")
    lines.append("## Trades")
    lines.append("| symbol | entry_ts | exit_ts | hold_bars | net_pnl |")
    lines.append("|---|---|---|---|---|")
    for t in result.trades:
        row = (
            "| "
            f"{t.symbol} | {t.entry_timestamp} | {t.exit_timestamp} | "
            f"{t.hold_bars} | {money(t.net_pnl)} |"
        )
        lines.append(row)
    lines.append("")
    return "\n".join(lines)


def run_backtest(config: BacktestConfig, bars: list[BacktestBar]) -> BacktestResult:
    """Run a deterministic funding replay backtest."""
    return BacktestEngine(config, bars).run()
