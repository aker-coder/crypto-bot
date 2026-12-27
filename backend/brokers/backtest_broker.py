from __future__ import annotations

from backend.config import settings
from backend.brokers.base import BaseBroker
from backend.core.models import Candle, ClosedTrade, Order, Position, Signal


class BacktestBroker(BaseBroker):
    """
    Simulated order matching engine supporting both Single-Symbol and Multi-Symbol Portfolio Mode:
    - Shared capital & dynamic mark-to-market equity pool across all symbols
    - At most 1 active position per symbol (no duplicate entries on the same pair)
    - Enforces portfolio-wide `max_concurrent_positions` (default 3)
    - Realistic trading friction on BOTH entry and exit:
      0.06% taker fee + 0.05% adverse slippage per side
    - Strict Zero Look-ahead Trailing Stop updates (intrabar check with old SL first,
      ratchet SL after candle close only if position survives)
    """

    def __init__(
        self,
        symbol: str = settings.default_symbol,
        initial_capital: float = settings.initial_capital,
        taker_fee_rate: float = settings.taker_fee_rate,
        slippage_rate: float = settings.slippage_rate,
        enable_trailing_stop: bool = True,
        trail_mult: float = settings.atr_trail_multiplier,
        max_concurrent_positions: int = settings.max_concurrent_positions,
    ) -> None:
        self.symbol = symbol
        self.initial_capital = float(initial_capital)
        self.balance = float(initial_capital)
        self.taker_fee_rate = float(taker_fee_rate)
        self.slippage_rate = float(slippage_rate)
        self.enable_trailing_stop = enable_trailing_stop
        self.trail_mult = float(trail_mult)
        self.max_concurrent_positions = int(max_concurrent_positions)

        self._positions: list[Position] = []
        self.orders: list[Order] = []
        self.closed_trades: list[ClosedTrade] = []
        self.equity_curve: list[tuple[int, float]] = []

        self._order_seq: int = 0
        self._trade_seq: int = 0
        self._last_prices: dict[str, float] = {}
        self._last_timestamp: int = 0

    async def get_balance(self) -> float:
        return self.balance

    async def get_positions(self) -> list[Position]:
        return list(self._positions)

    def has_open_position(self, symbol: str) -> bool:
        """Return True if an active position already exists for `symbol`."""
        return any(pos.symbol == symbol for pos in self._positions)

    def update_mark_price(self, symbol: str, mark_price: float, timestamp_ms: int | None = None) -> None:
        """Update latest known mark price for `symbol`."""
        if mark_price > 0:
            self._last_prices[symbol] = float(mark_price)
        if timestamp_ms is not None and timestamp_ms > self._last_timestamp:
            self._last_timestamp = timestamp_ms

    def get_equity(self, mark_price: float | dict[str, float] | None = None) -> float:
        """Calculate shared portfolio mark-to-market equity (cash balance + all unrealized PnL)."""
        unrealized = 0.0
        for pos in self._positions:
            if isinstance(mark_price, dict):
                px = mark_price.get(pos.symbol, self._last_prices.get(pos.symbol, pos.entry_price))
            elif isinstance(mark_price, (int, float)) and len(self._positions) == 1 and pos.symbol == self.symbol:
                px = float(mark_price)
            else:
                px = self._last_prices.get(pos.symbol, pos.entry_price)

            if px > 0:
                if pos.side == "LONG":
                    unrealized += (px - pos.entry_price) * pos.size
                else:
                    unrealized += (pos.entry_price - px) * pos.size
        return self.balance + unrealized

    def record_portfolio_equity(self, timestamp_ms: int) -> float:
        """Refresh unrealized PnL across all open positions and append a portfolio equity snapshot."""
        if timestamp_ms > self._last_timestamp:
            self._last_timestamp = timestamp_ms
        for pos in self._positions:
            px = self._last_prices.get(pos.symbol, pos.entry_price)
            if pos.side == "LONG":
                pos.unrealized_pnl = (px - pos.entry_price) * pos.size
            else:
                pos.unrealized_pnl = (pos.entry_price - px) * pos.size
        eq = self.get_equity()
        self.equity_curve.append((timestamp_ms, eq))
        return eq

    def record_equity(self, timestamp_ms: int, mark_price: float, symbol: str | None = None) -> float:
        """Single-symbol convenience wrapper updating mark price and recording portfolio equity."""
        target_sym = symbol or self.symbol
        self.update_mark_price(target_sym, mark_price, timestamp_ms)
        return self.record_portfolio_equity(timestamp_ms)

    async def place_order(self, signal: Signal, size: float) -> Order:
        """Open a simulated LONG or SHORT position with per-symbol and portfolio exposure checks."""
        self._order_seq += 1
        order_id = f"BT-ORD-{self._order_seq:05d}"
        order_symbol = signal.symbol or self.symbol

        reject_reason: str | None = None
        if signal.action not in ("BUY", "SELL") or size <= 0.0:
            reject_reason = "Invalid signal action or non-positive order size"
        elif self.has_open_position(order_symbol):
            reject_reason = f"Position already open for {order_symbol}"
        elif len(self._positions) >= self.max_concurrent_positions:
            reject_reason = (
                f"Portfolio max concurrent positions reached "
                f"({len(self._positions)}/{self.max_concurrent_positions})"
            )

        if reject_reason is not None:
            rejected = Order(
                id=order_id,
                symbol=order_symbol,
                side="BUY" if signal.action != "SELL" else "SELL",
                size=max(size, 0.0),
                requested_price=signal.entry_price,
                filled_price=0.0,
                fee=0.0,
                stop_loss=signal.stop_loss,
                take_profit=signal.take_profit,
                status="REJECTED",
                timestamp=signal.timestamp,
                reason=reject_reason,
            )
            self.orders.append(rejected)
            return rejected

        if signal.action == "BUY":
            filled_price = signal.entry_price * (1.0 + self.slippage_rate)
            pos_side = "LONG"
        else:
            filled_price = signal.entry_price * (1.0 - self.slippage_rate)
            pos_side = "SHORT"

        entry_fee = size * filled_price * self.taker_fee_rate
        self.balance -= entry_fee
        self.update_mark_price(order_symbol, signal.entry_price, signal.timestamp)

        order = Order(
            id=order_id,
            symbol=order_symbol,
            side=signal.action,
            size=size,
            requested_price=signal.entry_price,
            filled_price=filled_price,
            fee=entry_fee,
            stop_loss=signal.stop_loss,
            take_profit=signal.take_profit,
            status="FILLED",
            timestamp=signal.timestamp,
            reason=signal.reason,
        )
        self.orders.append(order)

        eff_trail_mult = signal.trailing_stop_mult
        if eff_trail_mult is None and self.enable_trailing_stop and signal.take_profit is None:
            eff_trail_mult = self.trail_mult

        position = Position(
            id=f"BT-POS-{self._order_seq:05d}",
            symbol=order_symbol,
            side=pos_side,
            size=size,
            entry_price=filled_price,
            stop_loss=signal.stop_loss,
            take_profit=signal.take_profit,
            trailing_stop_mult=eff_trail_mult if signal.take_profit is None else None,
            highest_high=filled_price,
            lowest_low=filled_price,
            entry_fee=entry_fee,
            opened_at=signal.timestamp,
            unrealized_pnl=0.0,
            reason=signal.reason,
        )
        self._positions.append(position)
        return order

    def _close_position(
        self,
        pos: Position,
        raw_exit_price: float,
        timestamp_ms: int,
        exit_reason: str,
    ) -> ClosedTrade:
        """Close a position applying adverse exit slippage and taker fee."""
        if pos.side == "LONG":
            filled_exit = raw_exit_price * (1.0 - self.slippage_rate)
            gross_pnl = (filled_exit - pos.entry_price) * pos.size
        else:
            filled_exit = raw_exit_price * (1.0 + self.slippage_rate)
            gross_pnl = (pos.entry_price - filled_exit) * pos.size

        exit_fee = pos.size * filled_exit * self.taker_fee_rate
        total_fees = pos.entry_fee + exit_fee
        net_pnl = gross_pnl - total_fees

        # Entry fee was already deducted on entry; apply gross_pnl and deduct exit_fee
        self.balance += gross_pnl - exit_fee

        notional = pos.entry_price * pos.size
        return_pct = (net_pnl / notional * 100.0) if notional > 0 else 0.0

        self._trade_seq += 1
        trade = ClosedTrade(
            id=f"BT-TRD-{self._trade_seq:05d}",
            symbol=pos.symbol,
            side=pos.side,
            size=pos.size,
            entry_price=pos.entry_price,
            exit_price=filled_exit,
            stop_loss=pos.stop_loss,
            take_profit=pos.take_profit,
            gross_pnl=gross_pnl,
            fees=total_fees,
            net_pnl=net_pnl,
            return_pct=return_pct,
            opened_at=pos.opened_at,
            closed_at=timestamp_ms,
            entry_reason=pos.reason,
            exit_reason=exit_reason,
        )
        self.closed_trades.append(trade)
        return trade

    def process_candle(self, candle: Candle, curr_atr: float | None = None) -> list[ClosedTrade]:
        """
        Evaluate SL and TP triggers for already-open positions matching `candle.symbol`.
        - Strict Zero Look-ahead Bias: Intrabar stop triggers are evaluated FIRST against the OLD
          `pos.stop_loss` (`current_sl`). Only if the position survives the candle do we update
          `highest_high` / `lowest_low` and ratchet `pos.stop_loss` at candle close for the NEXT bar.
        """
        candle_sym = candle.symbol or self.symbol
        self.update_mark_price(candle_sym, candle.close, candle.timestamp)

        if not self._positions:
            return []

        remaining: list[Position] = []
        closed_this_bar: list[ClosedTrade] = []

        for pos in self._positions:
            # Only process positions belonging to this candle's symbol and opened on a prior bar
            if pos.symbol != candle_sym or candle.timestamp <= pos.opened_at:
                remaining.append(pos)
                continue

            if pos.side == "LONG":
                sl_hit = pos.stop_loss is not None and candle.low <= pos.stop_loss
                tp_hit = pos.take_profit is not None and candle.high >= pos.take_profit

                if sl_hit:
                    current_sl = float(pos.stop_loss)
                    trigger_price = min(candle.open, current_sl)
                    exit_reason = "TRAILING_STOP" if current_sl > pos.entry_price else "STOP_LOSS"
                    closed_this_bar.append(
                        self._close_position(pos, trigger_price, candle.timestamp, exit_reason)
                    )
                elif tp_hit:
                    trigger_price = max(candle.open, float(pos.take_profit))
                    closed_this_bar.append(
                        self._close_position(pos, trigger_price, candle.timestamp, "TAKE_PROFIT")
                    )
                else:
                    if (
                        pos.take_profit is None
                        and pos.trailing_stop_mult is not None
                        and curr_atr is not None
                        and curr_atr > 0.0
                    ):
                        prev_high = pos.highest_high if pos.highest_high is not None else pos.entry_price
                        pos.highest_high = max(prev_high, candle.high)
                        new_sl = pos.highest_high - (pos.trailing_stop_mult * curr_atr)
                        pos.stop_loss = max(pos.stop_loss, new_sl) if pos.stop_loss is not None else new_sl
                    remaining.append(pos)
            else:  # SHORT
                sl_hit = pos.stop_loss is not None and candle.high >= pos.stop_loss
                tp_hit = pos.take_profit is not None and candle.low <= pos.take_profit

                if sl_hit:
                    current_sl = float(pos.stop_loss)
                    trigger_price = max(candle.open, current_sl)
                    exit_reason = "TRAILING_STOP" if current_sl < pos.entry_price else "STOP_LOSS"
                    closed_this_bar.append(
                        self._close_position(pos, trigger_price, candle.timestamp, exit_reason)
                    )
                elif tp_hit:
                    trigger_price = min(candle.open, float(pos.take_profit))
                    closed_this_bar.append(
                        self._close_position(pos, trigger_price, candle.timestamp, "TAKE_PROFIT")
                    )
                else:
                    if (
                        pos.take_profit is None
                        and pos.trailing_stop_mult is not None
                        and curr_atr is not None
                        and curr_atr > 0.0
                    ):
                        prev_low = pos.lowest_low if pos.lowest_low is not None else pos.entry_price
                        pos.lowest_low = min(prev_low, candle.low)
                        new_sl = pos.lowest_low + (pos.trailing_stop_mult * curr_atr)
                        pos.stop_loss = min(pos.stop_loss, new_sl) if pos.stop_loss is not None else new_sl
                    remaining.append(pos)

        self._positions = remaining
        return closed_this_bar

    async def close_all_positions(self) -> None:
        """Flatten all open positions across all symbols at their latest known mark price (Kill Switch)."""
        if not self._positions:
            return
        ts = self._last_timestamp
        for pos in list(self._positions):
            px = self._last_prices.get(pos.symbol, pos.entry_price)
            exit_px = px if px > 0 else pos.entry_price
            self._close_position(pos, exit_px, ts, "KILL_SWITCH")
        self._positions.clear()
