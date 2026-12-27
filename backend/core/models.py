from __future__ import annotations

from typing import Literal
from pydantic import BaseModel, Field


SignalAction = Literal["BUY", "SELL", "HOLD"]
OrderSide = Literal["BUY", "SELL"]
OrderStatus = Literal["FILLED", "REJECTED", "CANCELLED"]
PositionSide = Literal["LONG", "SHORT"]


class Candle(BaseModel):
    """Single OHLCV candlestick bar."""

    symbol: str = Field(default="BTC/USDT", description="Trading pair symbol")
    timestamp: int = Field(..., description="Candle open timestamp in UTC milliseconds")
    open: float
    high: float
    low: float
    close: float
    volume: float
    is_closed: bool = Field(default=True, description="True only when bar is fully closed")


class Signal(BaseModel):
    """Trading signal emitted by BaseStrategy.generate_signal()."""

    symbol: str = Field(default="BTC/USDT", description="Trading pair symbol")
    action: SignalAction
    entry_price: float
    stop_loss: float | None = None
    take_profit: float | None = None
    trailing_stop_mult: float | None = Field(
        default=None,
        description="ATR multiplier for trailing stop when take_profit is None",
    )
    reason: str
    timestamp: int = Field(..., description="Closed candle timestamp in UTC milliseconds")


class Order(BaseModel):
    """Executed or rejected broker order."""

    id: str
    symbol: str
    side: OrderSide
    size: float
    requested_price: float
    filled_price: float
    fee: float = 0.0
    stop_loss: float | None = None
    take_profit: float | None = None
    status: OrderStatus = "FILLED"
    timestamp: int
    reason: str = ""


class Position(BaseModel):
    """Active open position tracked by a broker."""

    id: str
    db_trade_id: int | None = None
    symbol: str
    side: PositionSide
    size: float
    entry_price: float
    initial_stop_loss: float | None = None
    stop_loss: float | None = None
    take_profit: float | None = None
    trailing_stop_mult: float | None = None
    highest_high: float | None = None
    lowest_low: float | None = None
    entry_fee: float = 0.0
    opened_at: int
    unrealized_pnl: float = 0.0
    reason: str = ""


class ClosedTrade(BaseModel):
    """Completed round-trip trade record."""

    id: str
    symbol: str
    side: PositionSide
    size: float
    entry_price: float
    exit_price: float
    stop_loss: float | None = None
    take_profit: float | None = None
    gross_pnl: float
    fees: float
    net_pnl: float
    return_pct: float
    opened_at: int
    closed_at: int
    entry_reason: str = ""
    exit_reason: str = ""


class BacktestResult(BaseModel):
    """Aggregated performance summary from a single-symbol or multi-symbol portfolio backtest."""

    strategy_name: str = "V4-EMA100"
    symbol: str
    timeframe: str
    start_timestamp: int
    end_timestamp: int
    initial_capital: float
    final_equity: float
    total_return_pct: float
    win_rate_pct: float
    profit_factor: float
    max_drawdown_pct: float
    return_mdd_ratio: float = 0.0
    total_trades: int
    winning_trades: int
    losing_trades: int
    avg_win: float = 0.0
    avg_loss: float = 0.0
    realized_rr: float = 0.0
    max_single_win: float = 0.0
    total_fees: float
    circuit_breaker_halts: int = 0
    trades: list[ClosedTrade] = Field(default_factory=list)
