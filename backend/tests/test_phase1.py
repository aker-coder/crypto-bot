from __future__ import annotations

import asyncio
import unittest
import numpy as np
import pandas as pd

from backend.brokers.backtest_broker import BacktestBroker
from backend.core.models import Candle, Signal
from backend.core.risk_manager import RiskManager
from backend.strategies.ema_rsi_atr import EmaRsiAtrStrategy


def _make_synthetic_ohlcv(n: int = 250, seed: int = 42, symbol: str = "BTC/USDT") -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    base_ts = 1_700_000_000_000
    closes = 50_000.0 + np.cumsum(rng.normal(25.0, 300.0, size=n))
    opens = np.roll(closes, 1)
    opens[0] = closes[0] - 10.0
    highs = np.maximum(opens, closes) + rng.uniform(50.0, 350.0, size=n)
    lows = np.minimum(opens, closes) - rng.uniform(50.0, 350.0, size=n)
    volumes = rng.uniform(100.0, 1_000.0, size=n)
    timestamps = [base_ts + i * 14_400_000 for i in range(n)]

    return pd.DataFrame(
        {
            "symbol": [symbol] * n,
            "timestamp": timestamps,
            "open": opens,
            "high": highs,
            "low": lows,
            "close": closes,
            "volume": volumes,
            "is_closed": [True] * n,
        }
    )


class Phase1BaselineAndPortfolioTests(unittest.TestCase):
    def test_zero_lookahead_causal_indicators(self) -> None:
        """EMA(100), RSI(14), ATR(14), and ADX(14) at bar k-1 must be invariant to future bars."""
        df = _make_synthetic_ohlcv(250)
        strat = EmaRsiAtrStrategy()

        full_ind = strat.calculate_indicators(df)
        partial_ind = strat.calculate_indicators(df.iloc[:180])

        for col in ("ema_100", "rsi_14", "atr_14", "plus_di", "minus_di", "adx_14"):
            self.assertAlmostEqual(
                float(full_ind[col].iloc[179]),
                float(partial_ind[col].iloc[-1]),
                places=10,
                msg=f"Look-ahead leak detected in {col}",
            )

    def test_unclosed_forming_candle_is_ignored(self) -> None:
        """generate_signal must ignore an unclosed forming candle (`is_closed=False` or raw last row)."""
        df = _make_synthetic_ohlcv(200)
        strat = EmaRsiAtrStrategy()
        sig_closed = strat.generate_signal(df)

        forming = pd.DataFrame(
            [
                {
                    "symbol": "BTC/USDT",
                    "timestamp": int(df["timestamp"].iloc[-1]) + 14_400_000,
                    "open": float(df["close"].iloc[-1]),
                    "high": 999_999.0,
                    "low": 1.0,
                    "close": 999_999.0,
                    "volume": 50_000.0,
                    "is_closed": False,
                }
            ]
        )
        df_with_forming = pd.concat([df, forming], ignore_index=True)
        sig_with_forming = strat.generate_signal(df_with_forming)

        self.assertEqual(sig_closed.timestamp, sig_with_forming.timestamp)
        self.assertEqual(sig_closed.action, sig_with_forming.action)
        self.assertAlmostEqual(sig_closed.entry_price, sig_with_forming.entry_price, places=8)

        raw_df = df_with_forming.drop(columns=["is_closed"])
        sig_raw = strat.generate_signal(raw_df)
        self.assertEqual(sig_closed.timestamp, sig_raw.timestamp)
        self.assertEqual(sig_closed.action, sig_raw.action)

    def test_baseline_strategy_adx_filter_and_trailing_params(self) -> None:
        """Official baseline must attach take_profit=None, trailing_stop_mult=2.5, and enforce ADX>=20."""
        # Build a deterministic strong uptrend (+150/bar for 140 bars -> high ADX & price well above EMA100),
        # followed by a brief 4-bar sharp dip (pushing RSI <= 40 while still above EMA100) and a bounce bar.
        prices = [50_000.0 + i * 150.0 for i in range(140)]
        peak = prices[-1]  # ~70,850 while EMA100 is ~63,500
        prices.extend([peak - 1_200, peak - 2_400, peak - 3_500, peak - 4_200, peak - 2_500])
        n = len(prices)
        base_ts = 1_700_000_000_000
        df = pd.DataFrame(
            {
                "symbol": ["BTC/USDT"] * n,
                "timestamp": [base_ts + i * 14_400_000 for i in range(n)],
                "open": [prices[max(0, i - 1)] for i in range(n)],
                "high": [p + 200.0 for p in prices],
                "low": [p - 200.0 for p in prices],
                "close": prices,
                "volume": [500.0] * n,
                "is_closed": [True] * n,
            }
        )

        strat = EmaRsiAtrStrategy(adx_threshold=20.0, trail_mult=2.5)
        blocked_strat = EmaRsiAtrStrategy(adx_threshold=101.0, trail_mult=2.5)

        ind = strat.calculate_indicators(df)
        entries = 0
        for i in range(110, len(ind)):
            win = ind.iloc[i - 2 : i + 1]
            sig = strat.generate_signal(win)
            sig_blocked = blocked_strat.generate_signal(win)
            self.assertEqual(sig_blocked.action, "HOLD")

            if sig.action in ("BUY", "SELL"):
                entries += 1
                self.assertEqual(sig.action, "BUY")
                self.assertIsNone(sig.take_profit)
                self.assertEqual(sig.trailing_stop_mult, 2.5)
                self.assertGreaterEqual(float(win["adx_14"].iloc[-1]), 20.0)
        self.assertGreater(entries, 0)

    def test_risk_manager_3pct_sizing_circuit_breaker_and_max_positions(self) -> None:
        """Verify 3% risk sizing, 6% UTC daily circuit breaker, and max_concurrent_positions=3."""
        rm = RiskManager(risk_per_trade=0.03, max_daily_loss_pct=0.06, max_concurrent_positions=3)
        sig = Signal(
            symbol="ETH/USDT",
            action="BUY",
            entry_price=3_000.0,
            stop_loss=2_850.0,  # $150 stop distance
            take_profit=None,
            trailing_stop_mult=2.5,
            reason="Test BUY",
            timestamp=1_704_067_200_000,
        )
        # 3% of $10,000 = $300 risk / $150 stop = 2.0 ETH
        size = rm.calculate_position_size(sig, current_equity=10_000.0)
        self.assertAlmostEqual(size, 2.0, places=8)

        # Max concurrent positions cap = 3
        ok_2, _ = rm.can_open_position(1_704_067_200_000, 10_000.0, open_positions_count=2)
        self.assertTrue(ok_2)
        ok_3, reason_3 = rm.can_open_position(1_704_067_200_000, 10_000.0, open_positions_count=3)
        self.assertFalse(ok_3)
        self.assertIn("max concurrent", reason_3.lower())

        # -6.2% loss triggers daily circuit breaker until next UTC day
        rm.record_trade_pnl(-620.0, 1_704_070_800_000, 9_380.0)
        ok_same_day, _ = rm.can_open_position(1_704_074_400_000, 9_380.0, open_positions_count=0)
        self.assertFalse(ok_same_day)
        ok_next_day, _ = rm.can_open_position(1_704_067_200_000 + 86_400_000, 9_380.0, open_positions_count=0)
        self.assertTrue(ok_next_day)

    def test_trailing_stop_no_lookahead_and_multi_symbol_portfolio_caps(self) -> None:
        """Verify multi-symbol shared equity, 1-pos-per-symbol rule, max 3 positions, and trailing stop."""

        async def _run() -> None:
            broker = BacktestBroker(
                initial_capital=10_000.0,
                taker_fee_rate=0.0006,
                slippage_rate=0.0005,
                max_concurrent_positions=3,
            )

            # Open 3 distinct symbols
            for sym, px, sl in [
                ("BTC/USDT", 50_000.0, 48_000.0),
                ("ETH/USDT", 3_000.0, 2_850.0),
                ("SOL/USDT", 150.0, 140.0),
            ]:
                ord_ok = await broker.place_order(
                    Signal(
                        symbol=sym,
                        action="BUY",
                        entry_price=px,
                        stop_loss=sl,
                        trailing_stop_mult=2.5,
                        reason="Entry",
                        timestamp=1_000,
                    ),
                    size=0.1,
                )
                self.assertEqual(ord_ok.status, "FILLED")

            # Duplicate entry on BTC/USDT must be rejected
            dup = await broker.place_order(
                Signal(
                    symbol="BTC/USDT",
                    action="BUY",
                    entry_price=50_100.0,
                    stop_loss=48_100.0,
                    reason="Dup",
                    timestamp=1_000,
                ),
                size=0.1,
            )
            self.assertEqual(dup.status, "REJECTED")

            # 4th concurrent symbol (BNB/USDT) must be rejected when max_concurrent_positions=3
            fourth = await broker.place_order(
                Signal(
                    symbol="BNB/USDT",
                    action="BUY",
                    entry_price=600.0,
                    stop_loss=570.0,
                    reason="4th",
                    timestamp=1_000,
                ),
                size=1.0,
            )
            self.assertEqual(fourth.status, "REJECTED")
            self.assertEqual(len(await broker.get_positions()), 3)

            # Advance BTC candle only -> ETH and SOL positions must remain untouched
            btc_c1 = Candle(
                symbol="BTC/USDT",
                timestamp=2_000,
                open=50_025.0,
                high=55_000.0,
                low=49_500.0,
                close=54_000.0,
                volume=100.0,
            )
            closed_1 = broker.process_candle(btc_c1, curr_atr=1_000.0)
            self.assertEqual(len(closed_1), 0)
            positions = {p.symbol: p for p in await broker.get_positions()}
            # BTC trailing stop lifted to 55,000 - 2.5*1,000 = 52,500; ETH SL stays 2,850
            self.assertAlmostEqual(float(positions["BTC/USDT"].stop_loss), 52_500.0, places=4)
            self.assertAlmostEqual(float(positions["ETH/USDT"].stop_loss), 2_850.0, places=4)

            # Next BTC candle hits 52,500 (> entry 50,025) -> exits TRAILING_STOP and frees 1 slot (3 -> 2)
            btc_c2 = Candle(
                symbol="BTC/USDT",
                timestamp=3_000,
                open=53_500.0,
                high=53_600.0,
                low=52_000.0,
                close=52_200.0,
                volume=100.0,
            )
            closed_2 = broker.process_candle(btc_c2, curr_atr=1_000.0)
            self.assertEqual(len(closed_2), 1)
            self.assertEqual(closed_2[0].symbol, "BTC/USDT")
            self.assertEqual(closed_2[0].exit_reason, "TRAILING_STOP")
            self.assertEqual(len(await broker.get_positions()), 2)

            # Now BNB/USDT can open because active positions dropped to 2/3
            bnb_ok = await broker.place_order(
                Signal(
                    symbol="BNB/USDT",
                    action="BUY",
                    entry_price=600.0,
                    stop_loss=570.0,
                    trailing_stop_mult=2.5,
                    reason="Now slot free",
                    timestamp=3_000,
                ),
                size=1.0,
            )
            self.assertEqual(bnb_ok.status, "FILLED")
            self.assertEqual(len(await broker.get_positions()), 3)

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
