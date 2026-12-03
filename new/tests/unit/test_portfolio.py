"""Unit tests for dual-leg lifecycle (portfolio.py)."""

from __future__ import annotations

import asyncio
import random
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from trading.config import settings
from trading.data import MarketData
from trading.exchange import OrderResult, OrderSide
from trading.execution import HedgeResult
from trading.portfolio import (
    Portfolio,
    manage_position,
    open_position,
)
from trading.risk import HedgeSize


def _market(
    *,
    funding_rate: Decimal | None = Decimal("0.0001"),
) -> MarketData:
    return MarketData(
        symbol="BTC/USDT",
        timestamp=1000,
        bid=Decimal("49999"),
        ask=Decimal("50001"),
        mid=Decimal("50000"),
        spread_bps=Decimal("0.4"),
        funding_rate=funding_rate,
        mark_price=Decimal("50000"),
        index_price=Decimal("49990"),
        funding_interval_hours=8,
        basis_bps=Decimal("2"),
    )


def _open_portfolio() -> Portfolio:
    portfolio = Portfolio(equity=Decimal("100000"))
    pos = portfolio.get_position("BTC/USDT")
    pos.spot_qty = Decimal("0.1")
    pos.perp_qty = Decimal("0.1")
    pos.spot_mark = Decimal("50000")
    pos.perp_mark = Decimal("50000")
    pos.is_open = True
    return portfolio


class TestOpenPositionBlocked:
    @pytest.mark.asyncio
    async def test_entry_signal_blocked(self) -> None:
        portfolio = Portfolio(equity=Decimal("100000"))
        with patch(
            "trading.portfolio.entry_signal", return_value=False
        ):
            result = await open_position(
                "BTC/USDT",
                Decimal("10000"),
                portfolio=portfolio,
            )
        assert result.success is False
        assert result.error == "entry_signal_blocked"

    @pytest.mark.asyncio
    async def test_size_skipped(self) -> None:
        portfolio = Portfolio(equity=Decimal("100000"))
        with patch(
            "trading.portfolio.entry_signal", return_value=True
        ), patch(
            "trading.portfolio.hedge_size",
            return_value=HedgeSize(
                Decimal("0"), Decimal("0"), Decimal("0"), True, "below_min_notional"
            ),
        ):
            result = await open_position(
                "BTC/USDT",
                Decimal("10000"),
                portfolio=portfolio,
            )
        assert result.success is False
        assert result.error == "below_min_notional"

    @pytest.mark.asyncio
    async def test_exposure_cap(self) -> None:
        portfolio = Portfolio(equity=Decimal("100000"))
        with patch(
            "trading.portfolio.entry_signal", return_value=True
        ), patch(
            "trading.portfolio.hedge_size",
            return_value=HedgeSize(
                Decimal("0.1"), Decimal("0.1"), Decimal("5000"), False
            ),
        ), patch(
            "trading.portfolio.check_exposure_cap",
            return_value=MagicMock(passed=False),
        ):
            result = await open_position(
                "BTC/USDT",
                Decimal("10000"),
                portfolio=portfolio,
            )
        assert result.success is False
        assert result.error == "exposure_cap"

    @pytest.mark.asyncio
    async def test_position_cap(self) -> None:
        portfolio = Portfolio(equity=Decimal("100000"))
        with patch(
            "trading.portfolio.entry_signal", return_value=True
        ), patch(
            "trading.portfolio.hedge_size",
            return_value=HedgeSize(
                Decimal("0.1"), Decimal("0.1"), Decimal("5000"), False
            ),
        ), patch(
            "trading.portfolio.check_exposure_cap",
            return_value=MagicMock(passed=True),
        ), patch(
            "trading.portfolio.check_position_cap",
            return_value=MagicMock(passed=False),
        ):
            result = await open_position(
                "BTC/USDT",
                Decimal("10000"),
                portfolio=portfolio,
            )
        assert result.success is False
        assert result.error == "position_cap"


class TestOpenPositionSuccessAndRollback:
    @pytest.mark.asyncio
    async def test_open_success(self) -> None:
        portfolio = Portfolio(equity=Decimal("100000"))
        spot_result = OrderResult(
            order_id="oid-spot",
            client_order_id="cid-spot",
            symbol="BTC/USDT",
            side=OrderSide.BUY,
            qty=Decimal("0.1"),
            price=Decimal("50000"),
            status="filled",
            filled_qty=Decimal("0.1"),
            avg_price=Decimal("50000"),
        )
        perp_result = OrderResult(
            order_id="oid-perp",
            client_order_id="cid-perp",
            symbol="BTC/USDT",
            side=OrderSide.SELL,
            qty=Decimal("0.1"),
            price=Decimal("50000"),
            status="filled",
            filled_qty=Decimal("0.1"),
            avg_price=Decimal("50000"),
        )
        hedge_result = HedgeResult(
            symbol="BTC/USDT",
            action="open",
            spot_result=spot_result,
            perp_result=perp_result,
            success=True,
        )
        with patch(
            "trading.portfolio.entry_signal", return_value=True
        ), patch(
            "trading.portfolio.hedge_size",
            return_value=HedgeSize(
                Decimal("0.1"), Decimal("0.1"), Decimal("5000"), False
            ),
        ), patch(
            "trading.portfolio.check_exposure_cap",
            return_value=MagicMock(passed=True),
        ), patch(
            "trading.portfolio.check_position_cap",
            return_value=MagicMock(passed=True),
        ), patch(
            "trading.portfolio.open_hedge", new=AsyncMock(return_value=hedge_result)
        ):
            result = await open_position(
                "BTC/USDT",
                Decimal("10000"),
                portfolio=portfolio,
            )
        assert result.success is True
        assert result.spot_result == spot_result
        assert result.perp_result == perp_result

    @pytest.mark.asyncio
    async def test_rollback_when_spot_filled_perp_fails(self) -> None:
        portfolio = Portfolio(equity=Decimal("100000"))
        spot_result = OrderResult(
            order_id="oid-spot",
            client_order_id="cid-spot",
            symbol="BTC/USDT",
            side=OrderSide.BUY,
            qty=Decimal("0.1"),
            price=Decimal("50000"),
            status="filled",
            filled_qty=Decimal("0.1"),
            avg_price=Decimal("50000"),
        )
        perp_result = OrderResult(
            order_id="oid-perp",
            client_order_id="cid-perp",
            symbol="BTC/USDT",
            side=OrderSide.SELL,
            qty=Decimal("0.1"),
            price=Decimal("50000"),
            status="rejected",
            filled_qty=Decimal("0"),
            avg_price=None,
        )
        hedge_result = HedgeResult(
            symbol="BTC/USDT",
            action="open",
            spot_result=spot_result,
            perp_result=perp_result,
            success=False,
            error="second_leg_failed",
        )

        close_calls: list[dict[str, Any]] = []

        async def fake_close_hedge(
            symbol: str,
            spot_qty: Decimal,
            perp_qty: Decimal,
            **_: Any,
        ) -> HedgeResult:
            close_calls.append(
                {"spot_qty": spot_qty, "perp_qty": perp_qty}
            )
            return HedgeResult(
                symbol=symbol,
                action="close",
                spot_result=None,
                perp_result=None,
                success=True,
            )

        with patch(
            "trading.portfolio.entry_signal", return_value=True
        ), patch(
            "trading.portfolio.hedge_size",
            return_value=HedgeSize(
                Decimal("0.1"), Decimal("0.1"), Decimal("5000"), False
            ),
        ), patch(
            "trading.portfolio.check_exposure_cap",
            return_value=MagicMock(passed=True),
        ), patch(
            "trading.portfolio.check_position_cap",
            return_value=MagicMock(passed=True),
        ), patch(
            "trading.portfolio.open_hedge", new=AsyncMock(return_value=hedge_result)
        ), patch(
            "trading.portfolio.close_hedge", new=fake_close_hedge
        ):
            result = await open_position(
                "BTC/USDT",
                Decimal("10000"),
                portfolio=portfolio,
            )

        assert result.success is False
        assert len(close_calls) == 1
        assert close_calls[0]["spot_qty"] == Decimal("0.1")
        assert close_calls[0]["perp_qty"] == Decimal("0")

    @pytest.mark.asyncio
    async def test_rollback_when_perp_filled_spot_fails(self) -> None:
        portfolio = Portfolio(equity=Decimal("100000"))
        spot_result = OrderResult(
            order_id="oid-spot",
            client_order_id="cid-spot",
            symbol="BTC/USDT",
            side=OrderSide.BUY,
            qty=Decimal("0.1"),
            price=Decimal("50000"),
            status="rejected",
            filled_qty=Decimal("0"),
            avg_price=None,
        )
        perp_result = OrderResult(
            order_id="oid-perp",
            client_order_id="cid-perp",
            symbol="BTC/USDT",
            side=OrderSide.SELL,
            qty=Decimal("0.1"),
            price=Decimal("50000"),
            status="filled",
            filled_qty=Decimal("0.1"),
            avg_price=Decimal("50000"),
        )
        hedge_result = HedgeResult(
            symbol="BTC/USDT",
            action="open",
            spot_result=spot_result,
            perp_result=perp_result,
            success=False,
            error="second_leg_failed",
        )

        close_calls: list[dict[str, Any]] = []

        async def fake_close_hedge(
            symbol: str,
            spot_qty: Decimal,
            perp_qty: Decimal,
            **_: Any,
        ) -> HedgeResult:
            close_calls.append(
                {"spot_qty": spot_qty, "perp_qty": perp_qty}
            )
            return HedgeResult(
                symbol=symbol,
                action="close",
                spot_result=None,
                perp_result=None,
                success=True,
            )

        with patch(
            "trading.portfolio.entry_signal", return_value=True
        ), patch(
            "trading.portfolio.hedge_size",
            return_value=HedgeSize(
                Decimal("0.1"), Decimal("0.1"), Decimal("5000"), False
            ),
        ), patch(
            "trading.portfolio.check_exposure_cap",
            return_value=MagicMock(passed=True),
        ), patch(
            "trading.portfolio.check_position_cap",
            return_value=MagicMock(passed=True),
        ), patch(
            "trading.portfolio.open_hedge", new=AsyncMock(return_value=hedge_result)
        ), patch(
            "trading.portfolio.close_hedge", new=fake_close_hedge
        ):
            result = await open_position(
                "BTC/USDT",
                Decimal("10000"),
                portfolio=portfolio,
            )

        assert result.success is False
        assert len(close_calls) == 1
        assert close_calls[0]["spot_qty"] == Decimal("0")
        assert close_calls[0]["perp_qty"] == Decimal("0.1")


class TestManagePositionExit:
    @pytest.mark.asyncio
    async def test_exit_funding_negative(self) -> None:
        portfolio = _open_portfolio()
        market = _market(funding_rate=Decimal("-0.0001"))
        with patch(
            "trading.portfolio.close_hedge", new=AsyncMock(return_value=HedgeResult(
                symbol="BTC/USDT", action="close", spot_result=None,
                perp_result=None, success=True
            ))
        ):
            result = await manage_position("BTC/USDT", market, portfolio=portfolio)
        assert result["exit_reason"] == "funding_negative"
        assert result["closed"] is True
        assert portfolio.get_position("BTC/USDT").is_open is False

    @pytest.mark.asyncio
    async def test_exit_funding_below_hurdle(self) -> None:
        portfolio = _open_portfolio()
        market = _market(funding_rate=Decimal("0.0001"))
        with patch(
            "trading.portfolio.exit_signal",
            return_value="funding_below_hurdle",
        ), patch(
            "trading.portfolio.close_hedge", new=AsyncMock(return_value=HedgeResult(
                symbol="BTC/USDT", action="close", spot_result=None,
                perp_result=None, success=True
            ))
        ):
            result = await manage_position("BTC/USDT", market, portfolio=portfolio)
        assert result["exit_reason"] == "funding_below_hurdle"
        assert result["closed"] is True

    @pytest.mark.asyncio
    async def test_exit_liquidation_risk(self) -> None:
        portfolio = _open_portfolio()
        market = _market(funding_rate=Decimal("0.0001"))
        with patch(
            "trading.portfolio.exit_signal",
            return_value="liquidation_risk",
        ), patch(
            "trading.portfolio.close_hedge", new=AsyncMock(return_value=HedgeResult(
                symbol="BTC/USDT", action="close", spot_result=None,
                perp_result=None, success=True
            ))
        ):
            result = await manage_position("BTC/USDT", market, portfolio=portfolio)
        assert result["exit_reason"] == "liquidation_risk"
        assert result["closed"] is True

    @pytest.mark.asyncio
    async def test_exit_exposure_cap(self) -> None:
        portfolio = _open_portfolio()
        market = _market(funding_rate=Decimal("0.0001"))
        with patch(
            "trading.portfolio.exit_signal",
            return_value="exposure_cap",
        ), patch(
            "trading.portfolio.close_hedge", new=AsyncMock(return_value=HedgeResult(
                symbol="BTC/USDT", action="close", spot_result=None,
                perp_result=None, success=True
            ))
        ):
            result = await manage_position("BTC/USDT", market, portfolio=portfolio)
        assert result["exit_reason"] == "exposure_cap"
        assert result["closed"] is True


class TestManagePositionRebalance:
    @pytest.mark.asyncio
    async def test_rebalance_spot_oversized(self) -> None:
        portfolio = _open_portfolio()
        portfolio.get_position("BTC/USDT").spot_qty = Decimal("0.2")
        market = _market()
        close_calls: list[dict[str, Any]] = []

        async def fake_close_hedge(
            symbol: str,
            spot_qty: Decimal,
            perp_qty: Decimal,
            **_: Any,
        ) -> HedgeResult:
            close_calls.append({"spot_qty": spot_qty, "perp_qty": perp_qty})
            return HedgeResult(
                symbol=symbol, action="close", spot_result=None,
                perp_result=None, success=True,
            )

        with patch(
            "trading.portfolio.close_hedge", new=fake_close_hedge
        ), patch(
            "trading.portfolio.check_margin_ratio_floor",
            return_value=MagicMock(passed=True),
        ):
            result = await manage_position("BTC/USDT", market, portfolio=portfolio)

        assert "rebalance" in result["actions"]
        assert close_calls[0]["spot_qty"] == Decimal("0.1")
        assert close_calls[0]["perp_qty"] == Decimal("0")

    @pytest.mark.asyncio
    async def test_rebalance_perp_oversized(self) -> None:
        portfolio = _open_portfolio()
        portfolio.get_position("BTC/USDT").spot_qty = Decimal("0.1")
        portfolio.get_position("BTC/USDT").perp_qty = Decimal("0.2")
        market = _market()
        close_calls: list[dict[str, Any]] = []

        async def fake_close_hedge(
            symbol: str,
            spot_qty: Decimal,
            perp_qty: Decimal,
            **_: Any,
        ) -> HedgeResult:
            close_calls.append({"spot_qty": spot_qty, "perp_qty": perp_qty})
            return HedgeResult(
                symbol=symbol, action="close", spot_result=None,
                perp_result=None, success=True,
            )

        with patch(
            "trading.portfolio.close_hedge", new=fake_close_hedge
        ), patch(
            "trading.portfolio.check_margin_ratio_floor",
            return_value=MagicMock(passed=True),
        ):
            result = await manage_position("BTC/USDT", market, portfolio=portfolio)

        assert "rebalance" in result["actions"]
        assert close_calls[0]["spot_qty"] == Decimal("0")
        assert close_calls[0]["perp_qty"] == Decimal("0.1")

    @pytest.mark.asyncio
    async def test_rebalance_skip_below_min_notional(self) -> None:
        portfolio = _open_portfolio()
        # Tiny spot position ($5 notional) vs zero perp: drift=1.0 > tolerance,
        # but excess notional ($5) < _MIN_REBALANCE_NOTIONAL ($10) → skip.
        pos = portfolio.get_position("BTC/USDT")
        pos.spot_qty = Decimal("0.0001")  # $5 notional
        pos.perp_qty = Decimal("0")  # $0 notional
        pos.spot_mark = Decimal("50000")
        pos.perp_mark = Decimal("50000")
        pos.is_open = True
        market = _market()
        close_calls: list[dict[str, Any]] = []

        async def fake_close_hedge(
            symbol: str,
            spot_qty: Decimal,
            perp_qty: Decimal,
            **_: Any,
        ) -> HedgeResult:
            close_calls.append({"spot_qty": spot_qty, "perp_qty": perp_qty})
            return HedgeResult(
                symbol=symbol, action="close", spot_result=None,
                perp_result=None, success=True,
            )

        with patch(
            "trading.portfolio.close_hedge", new=fake_close_hedge
        ), patch(
            "trading.portfolio.check_margin_ratio_floor",
            return_value=MagicMock(passed=True),
        ), patch(
            "trading.portfolio.exit_signal", return_value=None,
        ):
            result = await manage_position("BTC/USDT", market, portfolio=portfolio)

        assert "rebalance_skipped_min_notional" in result["actions"]
        assert len(close_calls) == 0

    @pytest.mark.asyncio
    async def test_no_rebalance_within_tolerance(self) -> None:
        portfolio = _open_portfolio()
        market = _market()
        close_calls: list[dict[str, Any]] = []

        async def fake_close_hedge(
            symbol: str,
            spot_qty: Decimal,
            perp_qty: Decimal,
            **_: Any,
        ) -> HedgeResult:
            close_calls.append({"spot_qty": spot_qty, "perp_qty": perp_qty})
            return HedgeResult(
                symbol=symbol, action="close", spot_result=None,
                perp_result=None, success=True,
            )

        with patch(
            "trading.portfolio.close_hedge", new=fake_close_hedge
        ), patch(
            "trading.portfolio.check_margin_ratio_floor",
            return_value=MagicMock(passed=True),
        ), patch(
            "trading.portfolio.exit_signal", return_value=None,
        ):
            result = await manage_position("BTC/USDT", market, portfolio=portfolio)

        assert "rebalance" not in result["actions"]
        assert len(close_calls) == 0


class TestManagePositionTopUp:
    @pytest.mark.asyncio
    async def test_top_up_triggered(self) -> None:
        portfolio = _open_portfolio()
        market = _market()
        with patch(
            "trading.portfolio.check_margin_ratio_floor",
            return_value=MagicMock(passed=False, details={"top_up": Decimal("5000")}),
        ), patch(
            "trading.portfolio.exit_signal", return_value=None,
        ), patch(
            "trading.portfolio.close_hedge", new=AsyncMock(),
        ):
            result = await manage_position("BTC/USDT", market, portfolio=portfolio)
        assert "margin_top_up" in result["actions"]
        assert result["top_up"] == "5000"


class TestManagePositionNoOpenPosition:
    @pytest.mark.asyncio
    async def test_no_open_position(self) -> None:
        portfolio = Portfolio(equity=Decimal("100000"))
        market = _market()
        result = await manage_position("BTC/USDT", market, portfolio=portfolio)
        assert "no_open_position" in result["actions"]


class TestDriftToleranceRandomized:
    def test_rebalance_decision_matches_tolerance_across_ticks(self) -> None:

        random.seed(42)
        portfolio = Portfolio(equity=Decimal("100000"))
        pos = portfolio.get_position("BTC/USDT")
        pos.spot_mark = Decimal("50000")
        pos.perp_mark = Decimal("50000")
        pos.is_open = True

        drift_tolerance = settings.rebalance_drift

        for i in range(100):
            spot_qty = Decimal(str(random.uniform(0.08, 0.12)))
            perp_qty = Decimal(str(random.uniform(0.08, 0.12)))
            pos.spot_qty = spot_qty
            pos.perp_qty = perp_qty
            market = _market()

            close_calls: list[dict[str, Any]] = []

            async def fake_close_hedge(
                symbol: str,
                spot_qty: Decimal,
                perp_qty: Decimal,
                **_: Any,
            ) -> HedgeResult:
                close_calls.append({"spot_qty": spot_qty, "perp_qty": perp_qty})  # noqa: B023
                return HedgeResult(
                    symbol=symbol, action="close", spot_result=None,
                    perp_result=None, success=True,
                )

            def run_tick(
                market: MarketData, portfolio: Portfolio
            ) -> dict[str, Any]:
                async def _tick() -> dict[str, Any]:
                    with patch(
                        "trading.portfolio.close_hedge", new=fake_close_hedge
                    ), patch(
                        "trading.portfolio.check_margin_ratio_floor",
                        return_value=MagicMock(passed=True),
                    ), patch(
                        "trading.portfolio.exit_signal", return_value=None,
                    ):
                        result_dict: dict[str, Any] = await manage_position(
                            "BTC/USDT", market, portfolio=portfolio
                        )
                    return result_dict

                return asyncio.run(_tick())

            result = run_tick(market, portfolio)
            drift = Decimal(result.get("delta_drift", "0"))

            expected_rebalance = drift > drift_tolerance
            actual_rebalance = "rebalance" in result["actions"]
            assert expected_rebalance == actual_rebalance, (
                f"Tick {i}: drift {drift} tolerance {drift_tolerance} "
                f"expected_rebalance={expected_rebalance} actual={actual_rebalance}"
            )
