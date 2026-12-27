from __future__ import annotations

import logging
import time
from datetime import datetime, timezone

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.brokers.base import BaseBroker
from backend.config import settings
from backend.core.models import Candle, ClosedTrade, Order, Position, Signal
from backend.db.database import AsyncSessionLocal
from backend.db.schemas import TradeORM

logger = logging.getLogger(__name__)


class PaperBroker(BaseBroker):
    """
    Live-market simulated broker with full SQLite state persistence & crash recovery.
    - Strategy Parity: consumes the exact same Signal objects emitted by EmaRsiAtrStrategy.
    - Zero Amnesia: restores realized balance, open positions, post-entry extremes
      (`highest_high` / `lowest_low`), and `current_sl` from SQLite upon startup.
    - Friction: applies 0.06% taker fee + 0.05% adverse slippage per side.
    """

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession] = AsyncSessionLocal,
        initial_capital: float = settings.initial_capital,
        taker_fee_rate: float = settings.taker_fee_rate,
        slippage_rate: float = settings.slippage_rate,
        trail_mult: float = settings.atr_trail_multiplier,
        max_concurrent_positions: int = settings.max_concurrent_positions,
    ) -> None:
        self.session_factory = session_factory
        self.broker_mode = "paper"
        self.initial_capital = float(initial_capital)
        self.balance = float(initial_capital)
        self.taker_fee_rate = float(taker_fee_rate)
        self.slippage_rate = float(slippage_rate)
        self.trail_mult = float(trail_mult)
        self.max_concurrent_positions = int(max_concurrent_positions)

        self._positions: list[Position] = []
        self._last_prices: dict[str, float] = {}
        self._last_timestamp: int = int(time.time() * 1000)
        self._order_seq: int = 0

    async def initialize(self) -> float:
        """
        Restore account balance, open positions, and today's UTC realized PnL from SQLite.
        Returns today's UTC realized PnL so RiskManager can restore daily drawdown state.
        """
        now_dt = datetime.now(timezone.utc)
        today_start_dt = datetime(now_dt.year, now_dt.month, now_dt.day, tzinfo=timezone.utc)
        today_start_ms = int(today_start_dt.timestamp() * 1000)

        async with self.session_factory() as session:
            # 1. Sum net PnL of all historical CLOSED trades
            closed_sum_stmt = select(func.coalesce(func.sum(TradeORM.pnl), 0.0)).where(
                TradeORM.status == "CLOSED"
            )
            closed_pnl_sum = float((await session.execute(closed_sum_stmt)).scalar_one())

            # 2. Sum today's UTC realized PnL
            today_pnl_stmt = select(func.coalesce(func.sum(TradeORM.pnl), 0.0)).where(
                TradeORM.status == "CLOSED",
                TradeORM.closed_at >= today_start_ms,
            )
            today_realized_pnl = float((await session.execute(today_pnl_stmt)).scalar_one())

            # 3. Restore all currently OPEN positions
            open_stmt = select(TradeORM).where(TradeORM.status == "OPEN").order_by(TradeORM.id.asc())
            open_rows = (await session.execute(open_stmt)).scalars().all()

            max_id_stmt = select(func.coalesce(func.max(TradeORM.id), 0))
            self._order_seq = int((await session.execute(max_id_stmt)).scalar_one())

        restored: list[Position] = []
        open_entry_fees = 0.0
        for row in open_rows:
            open_entry_fees += float(row.entry_fee or 0.0)
            pos = Position(
                id=f"PP-POS-{row.id:05d}",
                db_trade_id=row.id,
                symbol=row.symbol,
                side=row.side,  # type: ignore[arg-type]
                size=float(row.size),
                entry_price=float(row.entry_price),
                initial_stop_loss=row.sl,
                stop_loss=row.current_sl if row.current_sl is not None else row.sl,
                take_profit=row.take_profit,
                trailing_stop_mult=row.trailing_stop_mult,
                highest_high=row.highest_high if row.highest_high is not None else float(row.entry_price),
                lowest_low=row.lowest_low if row.lowest_low is not None else float(row.entry_price),
                entry_fee=float(row.entry_fee or 0.0),
                opened_at=int(row.opened_at),
                unrealized_pnl=0.0,
                reason=row.entry_reason or "",
            )
            restored.append(pos)
            self._last_prices.setdefault(row.symbol, float(row.entry_price))

        self._positions = restored
        # Exact accounting identity: initial + sum(closed.net_pnl) - sum(open.entry_fee)
        self.balance = self.initial_capital + closed_pnl_sum - open_entry_fees

        logger.info(
            "PaperBroker initialized | Balance: $%.2f | Open Positions: %d | Today Realized PnL: $%+.2f",
            self.balance,
            len(self._positions),
            today_realized_pnl,
        )
        return today_realized_pnl

    async def get_balance(self) -> float:
        return self.balance

    async def get_positions(self) -> list[Position]:
        return list(self._positions)

    def has_open_position(self, symbol: str) -> bool:
        return any(p.symbol == symbol for p in self._positions)

    def get_unrealized_pnl(self) -> float:
        total = 0.0
        for pos in self._positions:
            px = self._last_prices.get(pos.symbol, pos.entry_price)
            if pos.side == "LONG":
                total += (px - pos.entry_price) * pos.size
            else:
                total += (pos.entry_price - px) * pos.size
        return total

    def get_equity(self) -> float:
        return self.balance + self.get_unrealized_pnl()

    def update_mark_prices(self, prices: dict[str, float], timestamp_ms: int | None = None) -> None:
        for sym, px in prices.items():
            if px > 0:
                self._last_prices[sym] = float(px)
        if timestamp_ms is not None:
            self._last_timestamp = timestamp_ms

        for pos in self._positions:
            px = self._last_prices.get(pos.symbol, pos.entry_price)
            if pos.side == "LONG":
                pos.unrealized_pnl = (px - pos.entry_price) * pos.size
            else:
                pos.unrealized_pnl = (pos.entry_price - px) * pos.size

    async def place_order(self, signal: Signal, size: float) -> Order:
        """Open a simulated position and persist immediately to SQLite `trades` table."""
        self._order_seq += 1
        order_symbol = signal.symbol or settings.default_symbol
        now_ms = int(time.time() * 1000)

        reject_reason: str | None = None
        if signal.action not in ("BUY", "SELL") or size <= 0.0:
            reject_reason = "Invalid signal action or non-positive order size"
        elif self.has_open_position(order_symbol):
            reject_reason = f"Position already open for {order_symbol}"
        elif len(self._positions) >= self.max_concurrent_positions:
            reject_reason = (
                f"Max concurrent positions reached ({len(self._positions)}/{self.max_concurrent_positions})"
            )

        if reject_reason is not None:
            return Order(
                id=f"PP-ORD-REJ-{self._order_seq:05d}",
                symbol=order_symbol,
                side="BUY" if signal.action != "SELL" else "SELL",
                size=max(size, 0.0),
                requested_price=signal.entry_price,
                filled_price=0.0,
                fee=0.0,
                stop_loss=signal.stop_loss,
                take_profit=signal.take_profit,
                status="REJECTED",
                timestamp=now_ms,
                reason=reject_reason,
            )

        # Reference live ticker if available, else signal's closed candle price
        ref_price = self._last_prices.get(order_symbol, signal.entry_price)
        if signal.action == "BUY":
            filled_price = ref_price * (1.0 + self.slippage_rate)
            pos_side = "LONG"
        else:
            filled_price = ref_price * (1.0 - self.slippage_rate)
            pos_side = "SHORT"

        entry_fee = size * filled_price * self.taker_fee_rate
        eff_trail = signal.trailing_stop_mult if signal.take_profit is None else None
        if eff_trail is None and signal.take_profit is None:
            eff_trail = self.trail_mult

        trade_row = TradeORM(
            symbol=order_symbol,
            side=pos_side,
            entry_price=filled_price,
            exit_price=None,
            size=size,
            sl=signal.stop_loss,
            current_sl=signal.stop_loss,
            take_profit=signal.take_profit,
            trailing_stop_mult=eff_trail,
            highest_high=filled_price,
            lowest_low=filled_price,
            entry_fee=entry_fee,
            fee=entry_fee,
            pnl=0.0,
            entry_reason=signal.reason,
            exit_reason=None,
            opened_at=now_ms,
            closed_at=None,
            status="OPEN",
        )

        async with self.session_factory() as session:
            session.add(trade_row)
            await session.commit()
            await session.refresh(trade_row)

        self.balance -= entry_fee
        self._last_prices[order_symbol] = ref_price

        pos = Position(
            id=f"PP-POS-{trade_row.id:05d}",
            db_trade_id=trade_row.id,
            symbol=order_symbol,
            side=pos_side,  # type: ignore[arg-type]
            size=size,
            entry_price=filled_price,
            initial_stop_loss=signal.stop_loss,
            stop_loss=signal.stop_loss,
            take_profit=signal.take_profit,
            trailing_stop_mult=eff_trail,
            highest_high=filled_price,
            lowest_low=filled_price,
            entry_fee=entry_fee,
            opened_at=now_ms,
            unrealized_pnl=0.0,
            reason=signal.reason,
        )
        self._positions.append(pos)

        return Order(
            id=f"PP-ORD-{trade_row.id:05d}",
            symbol=order_symbol,
            side=signal.action,
            size=size,
            requested_price=ref_price,
            filled_price=filled_price,
            fee=entry_fee,
            stop_loss=signal.stop_loss,
            take_profit=signal.take_profit,
            status="FILLED",
            timestamp=now_ms,
            reason=signal.reason,
        )

    async def _close_and_persist(
        self,
        pos: Position,
        raw_exit_price: float,
        timestamp_ms: int,
        exit_reason: str,
    ) -> ClosedTrade:
        if pos.side == "LONG":
            filled_exit = raw_exit_price * (1.0 - self.slippage_rate)
            gross_pnl = (filled_exit - pos.entry_price) * pos.size
        else:
            filled_exit = raw_exit_price * (1.0 + self.slippage_rate)
            gross_pnl = (pos.entry_price - filled_exit) * pos.size

        exit_fee = pos.size * filled_exit * self.taker_fee_rate
        total_fees = pos.entry_fee + exit_fee
        net_pnl = gross_pnl - total_fees

        if pos.db_trade_id is not None:
            async with self.session_factory() as session:
                stmt = (
                    update(TradeORM)
                    .where(TradeORM.id == pos.db_trade_id)
                    .values(
                        exit_price=filled_exit,
                        current_sl=pos.stop_loss,
                        highest_high=pos.highest_high,
                        lowest_low=pos.lowest_low,
                        fee=total_fees,
                        pnl=net_pnl,
                        exit_reason=exit_reason,
                        closed_at=timestamp_ms,
                        status="CLOSED",
                    )
                )
                await session.execute(stmt)
                await session.commit()

        self.balance += gross_pnl - exit_fee
        notional = pos.entry_price * pos.size
        return_pct = (net_pnl / notional * 100.0) if notional > 0 else 0.0

        return ClosedTrade(
            id=f"PP-TRD-{pos.db_trade_id or 0:05d}",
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

    async def check_price_triggers(
        self,
        prices: dict[str, float],
        timestamp_ms: int,
    ) -> list[ClosedTrade]:
        """
        10-second live ticker check:
        Updates unrealized PnL and immediately closes any position whose `current_sl`
        (or `take_profit`) has been breached by the live ticker price.
        """
        self.update_mark_prices(prices, timestamp_ms)
        if not self._positions:
            return []

        remaining: list[Position] = []
        closed_trades: list[ClosedTrade] = []

        for pos in self._positions:
            px = self._last_prices.get(pos.symbol)
            if px is None or px <= 0:
                remaining.append(pos)
                continue

            if pos.side == "LONG":
                if pos.stop_loss is not None and px <= pos.stop_loss:
                    reason = "TRAILING_STOP" if pos.stop_loss > pos.entry_price else "STOP_LOSS"
                    closed_trades.append(await self._close_and_persist(pos, px, timestamp_ms, reason))
                elif pos.take_profit is not None and px >= pos.take_profit:
                    closed_trades.append(await self._close_and_persist(pos, px, timestamp_ms, "TAKE_PROFIT"))
                else:
                    remaining.append(pos)
            else:  # SHORT
                if pos.stop_loss is not None and px >= pos.stop_loss:
                    reason = "TRAILING_STOP" if pos.stop_loss < pos.entry_price else "STOP_LOSS"
                    closed_trades.append(await self._close_and_persist(pos, px, timestamp_ms, reason))
                elif pos.take_profit is not None and px <= pos.take_profit:
                    closed_trades.append(await self._close_and_persist(pos, px, timestamp_ms, "TAKE_PROFIT"))
                else:
                    remaining.append(pos)

        self._positions = remaining
        return closed_trades

    async def update_trailing_stop_on_closed_candle(
        self,
        candle: Candle,
        curr_atr: float,
    ) -> tuple[Position, float, float] | None:
        """
        Update post-entry extremes and ratchet `current_sl` strictly AFTER a 4H candle closes.
        Persists updated `current_sl`, `highest_high`, and `lowest_low` to SQLite.
        """
        if not candle.is_closed or curr_atr <= 0:
            return None

        target_pos = next((p for p in self._positions if p.symbol == candle.symbol), None)
        if target_pos is None:
            return None
        if target_pos.take_profit is not None or target_pos.trailing_stop_mult is None:
            return None

        # Only consider closed candles whose close time is after position entry
        old_sl = float(target_pos.stop_loss) if target_pos.stop_loss is not None else 0.0
        changed = False

        if target_pos.side == "LONG":
            prev_high = target_pos.highest_high if target_pos.highest_high is not None else target_pos.entry_price
            new_high = max(prev_high, candle.high)
            candidate_sl = new_high - (target_pos.trailing_stop_mult * curr_atr)
            new_sl = max(old_sl, candidate_sl) if target_pos.stop_loss is not None else candidate_sl
            if new_high != prev_high or new_sl != old_sl:
                target_pos.highest_high = new_high
                target_pos.stop_loss = new_sl
                changed = True
        else:
            prev_low = target_pos.lowest_low if target_pos.lowest_low is not None else target_pos.entry_price
            new_low = min(prev_low, candle.low)
            candidate_sl = new_low + (target_pos.trailing_stop_mult * curr_atr)
            new_sl = min(old_sl, candidate_sl) if target_pos.stop_loss is not None else candidate_sl
            if new_low != prev_low or new_sl != old_sl:
                target_pos.lowest_low = new_low
                target_pos.stop_loss = new_sl
                changed = True

        if changed and target_pos.db_trade_id is not None:
            async with self.session_factory() as session:
                stmt = (
                    update(TradeORM)
                    .where(TradeORM.id == target_pos.db_trade_id)
                    .values(
                        current_sl=target_pos.stop_loss,
                        highest_high=target_pos.highest_high,
                        lowest_low=target_pos.lowest_low,
                    )
                )
                await session.execute(stmt)
                await session.commit()

            if float(target_pos.stop_loss or 0.0) != old_sl:
                return target_pos, old_sl, float(target_pos.stop_loss or 0.0)

        return None

    async def flatten_all_positions(self, timestamp_ms: int | None = None) -> list[ClosedTrade]:
        """Flatten all open positions at latest live mark price and return closed trade records."""
        if not self._positions:
            return []
        ts = timestamp_ms if timestamp_ms is not None else int(time.time() * 1000)
        closed_list: list[ClosedTrade] = []
        for pos in list(self._positions):
            px = self._last_prices.get(pos.symbol, pos.entry_price)
            exit_px = px if px > 0 else pos.entry_price
            closed_list.append(await self._close_and_persist(pos, exit_px, ts, "KILL_SWITCH"))
        self._positions.clear()
        return closed_list

    async def close_all_positions(self) -> None:
        """BaseBroker contract method invoked by emergency Kill Switch."""
        await self.flatten_all_positions()
