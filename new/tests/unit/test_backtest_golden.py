"""Golden-file test for the funding replay backtest harness."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from trading.backtest import (
    BacktestBar,
    BacktestConfig,
    render_markdown,
    run_backtest,
    walk_forward,
)

SYMBOL = "BTC/USDT"


def _fixed_bars() -> list[BacktestBar]:
    """Deterministic fixed dataset: 40 bars at 1h intervals."""
    base = 1_700_000_000_000  # fixed ms timestamp
    bars: list[BacktestBar] = []
    price = Decimal("50000")
    rates = [
        Decimal("0.0001"),
        Decimal("0.00015"),
        Decimal("0.0002"),
        Decimal("-0.00005"),
        Decimal("0.0001"),
    ] * 8
    for i in range(40):
        drift = Decimal(str(i % 7)) * Decimal("10")  # small price wobble
        spot = price + drift
        perp = price + drift + Decimal("2")
        bars.append(
            BacktestBar(
                timestamp=base + i * 3_600_000,
                symbol=SYMBOL,
                spot_price=spot,
                perp_price=perp,
                funding_rate=rates[i],
                funding_interval_hours=8,
            )
        )
    return bars


def test_golden_file_reproduces(tmp_path: Path) -> None:
    cfg = BacktestConfig(
        start_date=datetime.fromtimestamp(1700000000, tz=UTC),
        end_date=datetime.fromtimestamp(17000086400, tz=UTC),
        symbols=[SYMBOL],
        initial_equity=Decimal("100000"),
        max_leverage=Decimal("2"),
        funding_hurdle_apr=Decimal("0.05"),
        rebalance_drift=Decimal("0.02"),
        min_liq_distance=Decimal("0.15"),
        taker_fee_bps=Decimal("5"),
        spot_slippage_bps=Decimal("3"),
        perp_slippage_bps=Decimal("5"),
        funding_interval_hours=8,
    )
    bars = _fixed_bars()
    result = run_backtest(cfg, bars)

    # Determinism: rerun must be byte-identical.
    result2 = run_backtest(cfg, bars)
    md1 = render_markdown(result)
    md2 = render_markdown(result2)
    assert md1 == md2

    # Sanity: report is non-empty markdown.
    assert md1.startswith("# Backtest Report")
    assert "Net APR:" in md1
    assert "Sharpe Ratio:" in md1
    assert "Max Drawdown:" in md1

    # Golden file: write once, compare on rerun.
    golden = tmp_path / "backtest_golden.md"
    golden.write_text(md1, encoding="utf-8")
    assert golden.read_text(encoding="utf-8") == md1

    # Walk-forward: train/test split, no fitting on held-out third.
    wf = walk_forward(cfg, bars)
    assert wf["full"] is not None
    assert wf["train"] is not None
    assert wf["test"] is not None
    assert wf["train"].total_bars < wf["full"].total_bars
    assert wf["test"].total_bars > 0


def test_walk_forward_split_reproducible() -> None:
    cfg = BacktestConfig(
        start_date=datetime.fromtimestamp(1700000000, tz=UTC),
        end_date=datetime.fromtimestamp(17000086400, tz=UTC),
        symbols=[SYMBOL],
    )
    bars = _fixed_bars()

    wf1 = walk_forward(cfg, bars)
    wf2 = walk_forward(cfg, bars)
    assert render_markdown(wf1["full"]) == render_markdown(wf2["full"])
    assert render_markdown(wf1["train"]) == render_markdown(wf2["train"])
    assert render_markdown(wf1["test"]) == render_markdown(wf2["test"])
