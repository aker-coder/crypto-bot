from __future__ import annotations

import numpy as np
import pandas as pd

from backend.config import settings
from backend.core.models import Signal
from backend.strategies.base import BaseStrategy


class EmaRsiAtrStrategy(BaseStrategy):
    """
    Official Baseline Strategy (V4-EMA100):
    Trend (EMA 100) + Trend Strength (Wilder ADX 14 >= 20) + Momentum Pullback (Wilder RSI 14)
    + ATR(14) Initial Stop (2.0x) & Chandelier Trailing Stop (2.5x).

    Entry Rules (Evaluated strictly on confirmed closed candles):
    - LONG:  Close > EMA_100 AND ADX_14 >= 20 AND RSI_14 crosses above 40 (prev_rsi <= 40, curr_rsi > 40)
             Initial SL = entry - 2.0 * ATR_14, TP = None, Trailing Stop = 2.5 * ATR_14
    - SHORT: Close < EMA_100 AND ADX_14 >= 20 AND RSI_14 crosses below 60 (prev_rsi >= 60, curr_rsi < 60)
             Initial SL = entry + 2.0 * ATR_14, TP = None, Trailing Stop = 2.5 * ATR_14
    """

    REQUIRED_COLUMNS = ("ema_100", "rsi_14", "atr_14", "adx_14")

    def __init__(
        self,
        ema_period: int = settings.ema_period,
        rsi_period: int = settings.rsi_period,
        atr_period: int = settings.atr_period,
        adx_period: int = settings.adx_period,
        adx_threshold: float = settings.adx_threshold,
        rsi_long_threshold: float = settings.rsi_long_threshold,
        rsi_short_threshold: float = settings.rsi_short_threshold,
        atr_sl_multiplier: float = settings.atr_sl_multiplier,
        trail_mult: float = settings.atr_trail_multiplier,
    ) -> None:
        self.ema_period = ema_period
        self.rsi_period = rsi_period
        self.atr_period = atr_period
        self.adx_period = adx_period
        self.adx_threshold = float(adx_threshold)
        self.rsi_long_threshold = float(rsi_long_threshold)
        self.rsi_short_threshold = float(rsi_short_threshold)
        self.atr_sl_multiplier = float(atr_sl_multiplier)
        self.trail_mult = float(trail_mult)

    def calculate_indicators(self, df: pd.DataFrame) -> pd.DataFrame:
        """
        Compute causal EMA(100), Wilder's RSI(14), Wilder's ATR(14), and Wilder's +DI/-DI/ADX(14).
        Uses `adjust=False` recursive smoothing so value at index `t` depends strictly on `0..t`.
        """
        out = df.copy()
        if out.empty:
            for col in (*self.REQUIRED_COLUMNS, "plus_di", "minus_di"):
                out[col] = pd.Series(dtype="float64")
            return out

        close = out["close"].astype("float64")
        high = out["high"].astype("float64")
        low = out["low"].astype("float64")

        # 1. Directional Trend: EMA(100)
        out["ema_100"] = close.ewm(
            span=self.ema_period,
            adjust=False,
            min_periods=self.ema_period,
        ).mean()

        # 2. Momentum: Wilder's RSI(14)
        delta = close.diff()
        gain = delta.clip(lower=0.0)
        loss = (-delta).clip(lower=0.0)

        avg_gain = gain.ewm(
            alpha=1.0 / self.rsi_period,
            adjust=False,
            min_periods=self.rsi_period,
        ).mean()
        avg_loss = loss.ewm(
            alpha=1.0 / self.rsi_period,
            adjust=False,
            min_periods=self.rsi_period,
        ).mean()

        rs = avg_gain / avg_loss.replace(0.0, np.nan)
        rsi = 100.0 - (100.0 / (1.0 + rs))
        rsi = np.where(
            avg_loss.isna() | avg_gain.isna(),
            np.nan,
            np.where((avg_loss == 0.0) & (avg_gain > 0.0), 100.0, np.where(avg_loss == 0.0, 50.0, rsi)),
        )
        out["rsi_14"] = pd.Series(rsi, index=out.index, dtype="float64")

        # 3. Volatility: Wilder's ATR(14)
        prev_close = close.shift(1)
        tr = pd.concat(
            [
                high - low,
                (high - prev_close).abs(),
                (low - prev_close).abs(),
            ],
            axis=1,
        ).max(axis=1)
        out["atr_14"] = tr.ewm(
            alpha=1.0 / self.atr_period,
            adjust=False,
            min_periods=self.atr_period,
        ).mean()

        # 4. Trend Strength: Wilder's +DI, -DI, and ADX(14)
        up_move = high - high.shift(1)
        down_move = low.shift(1) - low

        plus_dm = pd.Series(
            np.where((up_move > down_move) & (up_move > 0.0), up_move, 0.0),
            index=out.index,
            dtype="float64",
        )
        minus_dm = pd.Series(
            np.where((down_move > up_move) & (down_move > 0.0), down_move, 0.0),
            index=out.index,
            dtype="float64",
        )

        atr_adx = tr.ewm(
            alpha=1.0 / self.adx_period,
            adjust=False,
            min_periods=self.adx_period,
        ).mean()
        smooth_plus_dm = plus_dm.ewm(
            alpha=1.0 / self.adx_period,
            adjust=False,
            min_periods=self.adx_period,
        ).mean()
        smooth_minus_dm = minus_dm.ewm(
            alpha=1.0 / self.adx_period,
            adjust=False,
            min_periods=self.adx_period,
        ).mean()

        denom_atr = atr_adx.replace(0.0, np.nan)
        plus_di = 100.0 * (smooth_plus_dm / denom_atr)
        minus_di = 100.0 * (smooth_minus_dm / denom_atr)
        di_sum = (plus_di + minus_di).replace(0.0, np.nan)
        dx = 100.0 * ((plus_di - minus_di).abs() / di_sum)

        out["plus_di"] = plus_di
        out["minus_di"] = minus_di
        out["adx_14"] = dx.ewm(
            alpha=1.0 / self.adx_period,
            adjust=False,
            min_periods=self.adx_period,
        ).mean()

        return out

    def generate_signal(self, df: pd.DataFrame) -> Signal:
        """
        Evaluate entry rules strictly on confirmed closed candles.
        Never reads from an unclosed forming bar.
        """
        closed_df = self.get_closed_candles(df)
        symbol = (
            str(closed_df["symbol"].iloc[-1])
            if (not closed_df.empty and "symbol" in closed_df.columns)
            else settings.default_symbol
        )

        if len(closed_df) < 2:
            ts = int(df["timestamp"].iloc[-1]) if not df.empty else 0
            price = float(df["close"].iloc[-1]) if not df.empty else 0.0
            return Signal(
                symbol=symbol,
                action="HOLD",
                entry_price=price,
                reason="Insufficient closed candles for signal evaluation",
                timestamp=ts,
            )

        if not all(col in closed_df.columns for col in self.REQUIRED_COLUMNS):
            closed_df = self.calculate_indicators(closed_df)

        prev = closed_df.iloc[-2]
        curr = closed_df.iloc[-1]

        curr_ts = int(curr["timestamp"])
        close_price = float(curr["close"])
        ema_val = curr["ema_100"]
        curr_rsi = curr["rsi_14"]
        prev_rsi = prev["rsi_14"]
        atr_val = curr["atr_14"]
        adx_val = curr["adx_14"]

        if (
            pd.isna(ema_val)
            or pd.isna(curr_rsi)
            or pd.isna(prev_rsi)
            or pd.isna(atr_val)
            or pd.isna(adx_val)
            or atr_val <= 0
        ):
            return Signal(
                symbol=symbol,
                action="HOLD",
                entry_price=close_price,
                reason="Indicators warming up",
                timestamp=curr_ts,
            )

        ema_f = float(ema_val)
        curr_rsi_f = float(curr_rsi)
        prev_rsi_f = float(prev_rsi)
        atr_f = float(atr_val)
        adx_f = float(adx_val)

        # LONG: Close > EMA_100 AND ADX >= 20 AND RSI crosses above 40
        if (
            close_price > ema_f
            and prev_rsi_f <= self.rsi_long_threshold
            and curr_rsi_f > self.rsi_long_threshold
        ):
            if adx_f < self.adx_threshold:
                return Signal(
                    symbol=symbol,
                    action="HOLD",
                    entry_price=close_price,
                    reason=f"Filtered by ADX({self.adx_period}) ({adx_f:.1f} < {self.adx_threshold:g})",
                    timestamp=curr_ts,
                )
            sl = close_price - self.atr_sl_multiplier * atr_f
            return Signal(
                symbol=symbol,
                action="BUY",
                entry_price=close_price,
                stop_loss=sl,
                take_profit=None,
                trailing_stop_mult=self.trail_mult,
                reason=(
                    f"EMA{self.ema_period} bullish ({close_price:.2f} > {ema_f:.2f}) "
                    f"+ RSI crossed above {self.rsi_long_threshold:g} ({prev_rsi_f:.1f}->{curr_rsi_f:.1f}) "
                    f"+ ADX={adx_f:.1f}"
                ),
                timestamp=curr_ts,
            )

        # SHORT: Close < EMA_100 AND ADX >= 20 AND RSI crosses below 60
        if (
            close_price < ema_f
            and prev_rsi_f >= self.rsi_short_threshold
            and curr_rsi_f < self.rsi_short_threshold
        ):
            if adx_f < self.adx_threshold:
                return Signal(
                    symbol=symbol,
                    action="HOLD",
                    entry_price=close_price,
                    reason=f"Filtered by ADX({self.adx_period}) ({adx_f:.1f} < {self.adx_threshold:g})",
                    timestamp=curr_ts,
                )
            sl = close_price + self.atr_sl_multiplier * atr_f
            return Signal(
                symbol=symbol,
                action="SELL",
                entry_price=close_price,
                stop_loss=sl,
                take_profit=None,
                trailing_stop_mult=self.trail_mult,
                reason=(
                    f"EMA{self.ema_period} bearish ({close_price:.2f} < {ema_f:.2f}) "
                    f"+ RSI crossed below {self.rsi_short_threshold:g} ({prev_rsi_f:.1f}->{curr_rsi_f:.1f}) "
                    f"+ ADX={adx_f:.1f}"
                ),
                timestamp=curr_ts,
            )

        return Signal(
            symbol=symbol,
            action="HOLD",
            entry_price=close_price,
            reason="No entry conditions met",
            timestamp=curr_ts,
        )
