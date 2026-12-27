from __future__ import annotations

from abc import ABC, abstractmethod
import pandas as pd

from backend.core.models import Signal


class BaseStrategy(ABC):
    """
    Abstract base class for all trading strategies.

    Strict Architectural Principles:
    1. Strategy Parity: Runs unmodified across BacktestBroker, PaperBroker, and LiveBroker.
    2. Zero Look-ahead Bias: Signals must ONLY be evaluated on confirmed closed candles
       (never on an unclosed forming candle).
    """

    @staticmethod
    def get_closed_candles(df: pd.DataFrame) -> pd.DataFrame:
        """
        Return only confirmed closed candles.
        - If `is_closed` column exists, filter `df[df["is_closed"]]`.
        - Otherwise (raw exchange OHLCV where last bar may still be forming),
          drop the last row (`df.iloc[:-1]`) so evaluation happens on `df.iloc[-2]`.
        """
        if df.empty:
            return df
        if "is_closed" in df.columns:
            return df[df["is_closed"].astype(bool)]
        return df.iloc[:-1]

    @abstractmethod
    def calculate_indicators(self, df: pd.DataFrame) -> pd.DataFrame:
        """Compute and attach strategy indicator columns onto a copy of `df`."""
        raise NotImplementedError

    @abstractmethod
    def generate_signal(self, df: pd.DataFrame) -> Signal:
        """Evaluate the latest confirmed closed candle and return BUY / SELL / HOLD."""
        raise NotImplementedError
