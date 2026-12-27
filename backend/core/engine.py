from __future__ import annotations

import asyncio
import logging
import math
import time
from datetime import datetime, timezone
from typing import Any, Literal

import pandas as pd
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.api.ws import WebSocketBroadcaster, ws_broadcaster
from backend.brokers.live_broker import LiveBroker
from backend.brokers.paper_broker import PaperBroker
from backend.config import settings, validate_live_trading_interlock
from backend.core.data_feed import DataFeed, timeframe_to_ms
from backend.core.models import Candle, ClosedTrade
from backend.core.notifier import TelegramNotifier
from backend.core.risk_manager import RiskManager
from backend.db.database import AsyncSessionLocal
from backend.db.schemas import EquitySnapshotORM, SystemLogORM, TradeORM
from backend.strategies.ema_rsi_atr import EmaRsiAtrStrategy

logger = logging.getLogger(__name__)

EngineState = Literal["RUNNING", "PAUSED", "KILLED"]


def normalize_symbol(raw_symbol: str) -> str:
    """Normalize URL/CLI symbol formats ('BTC-USDT', 'BTC_USDT', 'BTCUSDT') -> 'BTC/USDT'."""
    s = raw_symbol.strip().upper()
    if "/" in s:
        return s
    if "-" in s:
        return s.replace("-", "/")
    if "_" in s:
        return s.replace("_", "/")
    for quote in ("USDT", "USDC", "USD", "BTC"):
        if s.endswith(quote) and len(s) > len(quote):
            return f"{s[: -len(quote)]}/{quote}"
    return s


def _clean_float(val: Any) -> float | None:
    if val is None or pd.isna(val):
        return None
    f = float(val)
    return None if (math.isnan(f) or math.isinf(f)) else f


def build_broker_from_settings(
    session_factory: async_sessionmaker[AsyncSession] = AsyncSessionLocal,
) -> PaperBroker | LiveBroker:
    """Instantiate PaperBroker or LiveBroker according to `settings.broker_mode` & safety interlock."""
    validate_live_trading_interlock(settings.broker_mode, settings.live_trading_confirm)
    if settings.broker_mode == "paper":
        return PaperBroker(session_factory=session_factory)
    return LiveBroker(
        session_factory=session_factory,
        broker_mode=settings.broker_mode,
        live_trading_confirm=settings.live_trading_confirm,
        exchange_id=settings.exchange_id,
        api_key=settings.api_key,
        api_secret=settings.api_secret,
        max_position_usdt=settings.max_position_usdt,
    )


class TradingEngine:
    """
    24/7 Asynchronous Paper Trading Engine:
    - Dual-Frequency Loop:
      1. Fast loop (every 10s): fetches live tickers, updates unrealized PnL, checks
         STOP_LOSS / TRAILING_STOP breaches, snapshots equity, and broadcasts via WebSocket.
      2. Candle-close loop (every 4H bar close): fetches newly closed 4H candles, ratchets
         trailing stops, and evaluates new `V4-EMA100` signals with strict Zero Look-ahead Bias.
    - Exponential backoff auto-reconnect on network/exchange errors.
    - Global lifecycle states: `RUNNING`, `PAUSED`, `KILLED`.
    """

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession] = AsyncSessionLocal,
        broadcaster: WebSocketBroadcaster = ws_broadcaster,
        data_feed: DataFeed | None = None,
        broker: PaperBroker | LiveBroker | None = None,
        strategy: EmaRsiAtrStrategy | None = None,
        risk_manager: RiskManager | None = None,
        notifier: TelegramNotifier | None = None,
    ) -> None:
        self.session_factory = session_factory
        self.broadcaster = broadcaster
        self.symbols: list[str] = list(settings.default_symbols)
        self.timeframe: str = settings.default_timeframe
        self.tf_ms: int = timeframe_to_ms(self.timeframe)

        self.data_feed = data_feed or DataFeed(exchange_id=settings.exchange_id)
        self.strategy = strategy or EmaRsiAtrStrategy()
        self.risk_manager = risk_manager or RiskManager()
        self.broker = broker or build_broker_from_settings(self.session_factory)
        self.notifier = notifier or TelegramNotifier()

        self.state: EngineState = "RUNNING" if settings.auto_start_engine else "PAUSED"
        self.started_at_ms: int = int(time.time() * 1000)
        self.heartbeat_ts: int = self.started_at_ms
        self.consecutive_errors: int = 0

        self.live_prices: dict[str, float] = {}
        self._candles_cache: dict[str, pd.DataFrame] = {}
        self._last_evaluated_closed_ts: dict[str, int] = {}
        self._last_snapshot_ts: int = 0
        self._circuit_breaker_notified_date: str | None = None

        self._task: asyncio.Task | None = None
        self._stop_event = asyncio.Event()
        self._lock = asyncio.Lock()

    @property
    def broker_mode(self) -> str:
        return str(getattr(self.broker, "broker_mode", settings.broker_mode)).lower()

    async def initialize(self) -> None:
        """Restore broker & daily risk state from SQLite / Exchange prior to starting background loop."""
        validate_live_trading_interlock(self.broker_mode, settings.live_trading_confirm)
        today_realized = await self.broker.initialize()
        now_ms = int(time.time() * 1000)
        baseline_equity = self.broker.get_equity() - today_realized
        self.risk_manager.sync_utc_day(now_ms, max(baseline_equity, 1.0))
        if today_realized != 0.0:
            self.risk_manager.record_trade_pnl(today_realized, now_ms, self.broker.get_equity())

        await self.log_event(
            level="INFO",
            event_type="ENGINE_INIT",
            message=(
                f"Engine initialized [{self.broker_mode.upper()}] in {self.state} state | "
                f"Balance=${self.broker.balance:,.2f} | "
                f"OpenPositions={len(await self.broker.get_positions())} | "
                f"Symbols={','.join(self.symbols)} ({self.timeframe})"
            ),
        )

    def start(self) -> None:
        """Launch the 24/7 background asyncio monitoring loop."""
        if self._task is not None and not self._task.done():
            return
        self._stop_event.clear()
        self._task = asyncio.create_task(self._run_loop(), name="trading-engine-loop")

    async def shutdown(self) -> None:
        """Gracefully stop background loop and close external network clients."""
        self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

        if hasattr(self.broker, "close"):
            await self.broker.close()
        await self.data_feed.close_async()
        await self.notifier.close()

    async def log_event(
        self,
        level: str,
        event_type: str,
        message: str,
        symbol: str | None = None,
    ) -> dict[str, Any]:
        """Persist a structured event to `system_logs` and broadcast to WebSocket clients."""
        ts = int(time.time() * 1000)
        log_row = SystemLogORM(
            timestamp=ts,
            level=level.upper(),
            event_type=event_type.upper(),
            symbol=symbol,
            message=message,
        )
        try:
            async with self.session_factory() as session:
                session.add(log_row)
                await session.commit()
                await session.refresh(log_row)
            log_id = log_row.id
        except Exception as exc:
            logger.warning("Failed to persist system log (%s): %s", message, exc)
            log_id = 0

        payload = {
            "id": log_id,
            "timestamp": ts,
            "level": level.upper(),
            "event_type": event_type.upper(),
            "symbol": symbol,
            "message": message,
        }
        logger.info("[%s] %s%s", event_type, f"({symbol}) " if symbol else "", message)
        await self.broadcaster.broadcast({"type": "LOG", "data": payload})
        return payload

    async def save_equity_snapshot(self, force: bool = False) -> None:
        """Persist account equity, cash balance, and unrealized PnL to `equity_snapshots`."""
        now_ms = int(time.time() * 1000)
        interval_ms = int(settings.equity_snapshot_interval_sec * 1000)
        if not force and (now_ms - self._last_snapshot_ts) < interval_ms:
            return

        self._last_snapshot_ts = now_ms
        snap = EquitySnapshotORM(
            timestamp=now_ms,
            total_equity=self.broker.get_equity(),
            available_balance=self.broker.balance,
            unrealized_pnl=self.broker.get_unrealized_pnl(),
        )
        async with self.session_factory() as session:
            session.add(snap)
            await session.commit()

    async def _warmup_single_symbol(self, sym: str) -> None:
        if self._stop_event.is_set():
            return
        try:
            df = await self.data_feed.fetch_latest_ohlcv_async(
                symbol=sym,
                timeframe=self.timeframe,
                limit=settings.candle_warmup_limit,
            )
            df_ind = self.strategy.calculate_indicators(df)
            self._candles_cache[sym] = df_ind

            closed_df = self.strategy.get_closed_candles(df_ind)
            if not closed_df.empty:
                last_closed_ts = int(closed_df["timestamp"].iloc[-1])
                self._last_evaluated_closed_ts[sym] = last_closed_ts
                last_close_px = float(closed_df["close"].iloc[-1])
                self.live_prices.setdefault(sym, last_close_px)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Warmup failed for %s: %s", sym, exc)

    async def _warmup_candles(self) -> None:
        """Load initial 4H history concurrently for all target symbols so indicators and chart API are ready."""
        await asyncio.gather(
            *(self._warmup_single_symbol(sym) for sym in self.symbols),
            return_exceptions=False,
        )
        if self.live_prices:
            self.broker.update_mark_prices(self.live_prices, int(time.time() * 1000))
        await self.save_equity_snapshot(force=True)

    async def _run_loop(self) -> None:
        """Main 24/7 loop with exponential backoff auto-reconnect."""
        base_backoff = 2.0
        max_backoff = 60.0

        while not self._stop_event.is_set():
            try:
                if not self._candles_cache:
                    await self._warmup_candles()

                await self.step_once()
                self.consecutive_errors = 0

                try:
                    await asyncio.wait_for(
                        self._stop_event.wait(),
                        timeout=settings.ticker_poll_interval_sec,
                    )
                except asyncio.TimeoutError:
                    pass

            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.consecutive_errors += 1
                delay = min(base_backoff * (2 ** (self.consecutive_errors - 1)), max_backoff)
                err_msg = f"Engine loop error (#{self.consecutive_errors}): {exc}. Retrying in {delay:.0f}s"
                await self.log_event(level="ERROR", event_type="RECONNECT_BACKOFF", message=err_msg)
                if self.consecutive_errors in (1, 5, 15):
                    await self.notifier.notify_error("Engine Loop", err_msg)

                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=delay)
                except asyncio.TimeoutError:
                    pass

    async def step_once(self) -> None:
        """Single dual-frequency iteration: 10s live ticker monitor + 4H candle-close check."""
        async with self._lock:
            now_ms = int(time.time() * 1000)
            self.heartbeat_ts = now_ms

            # 1. Fast Frequency (10s): Fetch live tickers & evaluate stop-loss / trailing-stop exits
            prices = await self.data_feed.fetch_tickers_async(self.symbols)
            if prices:
                self.live_prices.update(prices)

            if self.state != "KILLED":
                closed_trades = await self.broker.check_price_triggers(self.live_prices, now_ms)
                for trade in closed_trades:
                    await self._handle_closed_trade(trade, now_ms)

            # 2. Slow Frequency (4H Close): Check if a new 4H candle has closed on any symbol
            if self.state != "KILLED":
                for sym in self.symbols:
                    last_eval_open_ts = self._last_evaluated_closed_ts.get(sym)
                    # A bar opened at `T` closes at `T + tf_ms`; the NEXT bar closes at `T + 2*tf_ms`
                    if last_eval_open_ts is None or now_ms >= (last_eval_open_ts + 2 * self.tf_ms + 2_000):
                        await self._process_new_closed_candle(sym, now_ms)

            # 3. Periodic equity snapshot & real-time WebSocket broadcast
            await self.save_equity_snapshot(force=False)
            await self._broadcast_tick()

    async def _process_new_closed_candle(self, symbol: str, now_ms: int) -> None:
        """Fetch latest 4H candles, update trailing stops on closed bar, and evaluate new signals."""
        df = await self.data_feed.fetch_latest_ohlcv_async(
            symbol=symbol,
            timeframe=self.timeframe,
            limit=settings.candle_warmup_limit,
        )
        df_ind = self.strategy.calculate_indicators(df)
        self._candles_cache[symbol] = df_ind

        closed_df = self.strategy.get_closed_candles(df_ind)
        if closed_df.empty:
            return

        latest_row = closed_df.iloc[-1]
        latest_closed_ts = int(latest_row["timestamp"])
        prev_eval_ts = self._last_evaluated_closed_ts.get(symbol)

        if prev_eval_ts is not None and latest_closed_ts <= prev_eval_ts:
            # Exchange has not yet finalized the new closed bar; retry on next 10s tick
            return

        self._last_evaluated_closed_ts[symbol] = latest_closed_ts

        # First run for this symbol -> baseline recorded without back-trading stale bars
        if prev_eval_ts is None:
            return

        closed_candle = Candle(
            symbol=symbol,
            timestamp=latest_closed_ts,
            open=float(latest_row["open"]),
            high=float(latest_row["high"]),
            low=float(latest_row["low"]),
            close=float(latest_row["close"]),
            volume=float(latest_row["volume"]),
            is_closed=True,
        )
        raw_atr = latest_row.get("atr_14")
        curr_atr = float(raw_atr) if (raw_atr is not None and not pd.isna(raw_atr)) else 0.0

        # A. Update trailing stop on existing open position after confirmed 4H close
        trail_update = await self.broker.update_trailing_stop_on_closed_candle(closed_candle, curr_atr)
        if trail_update is not None:
            pos, old_sl, new_sl = trail_update
            await self.log_event(
                level="INFO",
                event_type="TRAILING_UPDATE",
                symbol=symbol,
                message=f"{pos.side} trailing stop ratcheted: {old_sl:.4f} -> {new_sl:.4f}",
            )

        # B. Evaluate new entry signals ONLY when engine state == RUNNING
        if self.state != "RUNNING" or self.broker.has_open_position(symbol):
            return

        signal = self.strategy.generate_signal(closed_df)
        if signal.action not in ("BUY", "SELL"):
            return

        await self.log_event(
            level="INFO",
            event_type="SIGNAL",
            symbol=symbol,
            message=f"Signal {signal.action} @ {signal.entry_price:.4f} | {signal.reason}",
        )

        open_positions = await self.broker.get_positions()
        eq_now = self.broker.get_equity()
        allowed, block_reason = self.risk_manager.can_open_position(
            timestamp_ms=now_ms,
            current_equity=eq_now,
            open_positions_count=len(open_positions),
        )
        if not allowed:
            await self.log_event(
                level="WARNING",
                event_type="RISK_BLOCK",
                symbol=symbol,
                message=f"Entry blocked: {block_reason}",
            )
            await self._maybe_notify_circuit_breaker(block_reason, eq_now)
            return

        size = self.risk_manager.calculate_position_size(signal, eq_now)
        if size <= 0:
            return

        order = await self.broker.place_order(signal, size)
        if order.status == "FILLED":
            new_pos = next((p for p in await self.broker.get_positions() if p.symbol == symbol), None)
            await self.save_equity_snapshot(force=True)
            await self.log_event(
                level="INFO",
                event_type="ORDER_OPEN",
                symbol=symbol,
                message=(
                    f"Opened {order.side} {symbol} | Size={order.size:.6f} @ {order.filled_price:.4f} | "
                    f"SL={order.stop_loss:.4f} | Fee=${order.fee:.2f}"
                ),
            )
            await self.broadcaster.broadcast({"type": "TRADE_OPEN", "data": order.model_dump()})
            if new_pos is not None:
                await self.notifier.notify_trade_open(order, new_pos)

    async def _handle_closed_trade(self, trade: ClosedTrade, now_ms: int) -> None:
        eq_now = self.broker.get_equity()
        prev_cb_count = self.risk_manager.circuit_breaker_trigger_count
        self.risk_manager.record_trade_pnl(trade.net_pnl, now_ms, eq_now)

        await self.save_equity_snapshot(force=True)
        await self.log_event(
            level="INFO",
            event_type="ORDER_CLOSE",
            symbol=trade.symbol,
            message=(
                f"Closed {trade.side} {trade.symbol} ({trade.exit_reason}) | "
                f"Exit={trade.exit_price:.4f} | Net PnL=${trade.net_pnl:+,.2f} ({trade.return_pct:+.2f}%)"
            ),
        )
        await self.broadcaster.broadcast({"type": "TRADE_CLOSE", "data": trade.model_dump()})
        await self.notifier.notify_trade_close(trade)

        if self.risk_manager.circuit_breaker_trigger_count > prev_cb_count:
            _, reason = self.risk_manager.can_open_position(now_ms, eq_now, 0)
            await self.log_event(level="WARNING", event_type="CIRCUIT_BREAKER", message=reason)
            await self._maybe_notify_circuit_breaker(reason, eq_now)

    async def _maybe_notify_circuit_breaker(self, reason: str, current_equity: float) -> None:
        today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if "circuit breaker" in reason.lower() and self._circuit_breaker_notified_date != today_str:
            self._circuit_breaker_notified_date = today_str
            await self.notifier.notify_circuit_breaker(reason, current_equity)

    async def set_state(self, target_state: Literal["RUNNING", "PAUSED"] | None = None) -> EngineState:
        """Toggle or explicitly set engine between `RUNNING` and `PAUSED`."""
        async with self._lock:
            if target_state is not None:
                new_state: EngineState = target_state
            else:
                new_state = "PAUSED" if self.state == "RUNNING" else "RUNNING"

            if new_state == "RUNNING":
                self.risk_manager.deactivate_kill_switch()

            self.state = new_state
            await self.log_event(
                level="INFO",
                event_type="ENGINE_STATE",
                message=f"Engine state changed to {self.state}",
            )
            await self._broadcast_tick()
            return self.state

    async def trigger_kill_switch(self) -> list[ClosedTrade]:
        """Emergency stop: engage Kill Switch, halt engine, and flatten all open positions at market."""
        async with self._lock:
            now_ms = int(time.time() * 1000)
            self.state = "KILLED"
            self.risk_manager.activate_kill_switch()

            # Refresh live tickers right before flattening if possible
            try:
                fresh_prices = await self.data_feed.fetch_tickers_async(self.symbols)
                if fresh_prices:
                    self.live_prices.update(fresh_prices)
                    self.broker.update_mark_prices(self.live_prices, now_ms)
            except Exception as exc:
                logger.warning("Kill Switch ticker refresh fallback to cached prices: %s", exc)

            closed_trades = await self.broker.flatten_all_positions(now_ms)
            for t in closed_trades:
                self.risk_manager.record_trade_pnl(t.net_pnl, now_ms, self.broker.get_equity())

            await self.save_equity_snapshot(force=True)
            eq_now = self.broker.get_equity()
            await self.log_event(
                level="WARNING",
                event_type="KILL_SWITCH",
                message=f"GLOBAL KILL SWITCH ACTIVATED | Flattened {len(closed_trades)} open position(s)",
            )
            await self.broadcaster.broadcast(
                {
                    "type": "KILL_SWITCH",
                    "data": {
                        "engine_state": self.state,
                        "flattened_count": len(closed_trades),
                        "closed_trades": [t.model_dump() for t in closed_trades],
                        "total_equity": eq_now,
                    },
                }
            )
            await self.notifier.notify_kill_switch(closed_trades, eq_now)
            await self._broadcast_tick()
            return closed_trades

    def get_serialized_positions(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for pos in self.broker._positions:
            mark_px = self.live_prices.get(pos.symbol, pos.entry_price)
            if pos.side == "LONG":
                upnl = (mark_px - pos.entry_price) * pos.size
            else:
                upnl = (pos.entry_price - mark_px) * pos.size
            notional = pos.entry_price * pos.size
            upnl_pct = (upnl / notional * 100.0) if notional > 0 else 0.0
            out.append(
                {
                    "id": pos.id,
                    "db_trade_id": pos.db_trade_id,
                    "symbol": pos.symbol,
                    "side": pos.side,
                    "size": pos.size,
                    "entry_price": pos.entry_price,
                    "mark_price": mark_px,
                    "initial_stop_loss": pos.initial_stop_loss,
                    "current_sl": pos.stop_loss,
                    "trailing_stop_mult": pos.trailing_stop_mult,
                    "highest_high": pos.highest_high,
                    "lowest_low": pos.lowest_low,
                    "unrealized_pnl": upnl,
                    "unrealized_pnl_pct": upnl_pct,
                    "opened_at": pos.opened_at,
                    "reason": pos.reason,
                }
            )
        return out

    def get_status_snapshot(self) -> dict[str, Any]:
        now_ms = int(time.time() * 1000)
        total_eq = self.broker.get_equity()
        upnl = self.broker.get_unrealized_pnl()
        self.risk_manager.sync_utc_day(now_ms, total_eq)

        day_start = self.risk_manager._day_start_equity
        daily_pnl = (total_eq - day_start) if day_start > 0 else 0.0
        daily_pnl_pct = (daily_pnl / day_start * 100.0) if day_start > 0 else 0.0

        return {
            "engine_state": self.state,
            "broker_mode": self.broker_mode,
            "exchange_id": getattr(self.broker, "exchange_id", settings.exchange_id),
            "heartbeat_ts": self.heartbeat_ts,
            "heartbeat_iso": datetime.fromtimestamp(self.heartbeat_ts / 1000.0, tz=timezone.utc).isoformat(),
            "uptime_sec": max(0.0, (now_ms - self.started_at_ms) / 1000.0),
            "symbols": self.symbols,
            "timeframe": self.timeframe,
            "balance": self.broker.balance,
            "unrealized_pnl": upnl,
            "total_equity": total_eq,
            "daily_pnl": daily_pnl,
            "daily_pnl_pct": daily_pnl_pct,
            "daily_realized_pnl": self.risk_manager._daily_realized_pnl,
            "circuit_breaker_active": self.risk_manager._circuit_breaker_triggered,
            "kill_switch_active": self.risk_manager.kill_switch_active,
            "open_positions_count": len(self.broker._positions),
            "ws_clients": self.broadcaster.client_count,
            "live_prices": dict(self.live_prices),
            "config": {
                "risk_per_trade": self.risk_manager.risk_per_trade,
                "max_daily_loss_pct": self.risk_manager.max_daily_loss_pct,
                "max_concurrent_positions": self.risk_manager.max_concurrent_positions,
                "ema_period": self.strategy.ema_period,
                "rsi_period": self.strategy.rsi_period,
                "atr_period": self.strategy.atr_period,
                "adx_period": self.strategy.adx_period,
                "adx_threshold": self.strategy.adx_threshold,
                "atr_sl_multiplier": self.strategy.atr_sl_multiplier,
                "atr_trail_multiplier": self.strategy.trail_mult,
                "taker_fee_rate": self.broker.taker_fee_rate,
                "slippage_rate": self.broker.slippage_rate,
                "max_position_usdt": getattr(self.broker, "max_position_usdt", settings.max_position_usdt),
            },
        }

    async def _broadcast_tick(self) -> None:
        if self.broadcaster.client_count == 0:
            return
        await self.broadcaster.broadcast(
            {
                "type": "TICK",
                "data": {
                    "status": self.get_status_snapshot(),
                    "positions": self.get_serialized_positions(),
                },
            }
        )

    async def update_runtime_config(self, updates: dict[str, Any]) -> dict[str, Any]:
        """Dynamically update live risk & strategy parameters without restarting."""
        async with self._lock:
            applied: list[str] = []
            recalc_indicators = False

            if "risk_per_trade" in updates and updates["risk_per_trade"] is not None:
                val = float(updates["risk_per_trade"])
                self.risk_manager.risk_per_trade = val
                settings.risk_per_trade = val
                applied.append(f"risk_per_trade={val:.4f}")

            if "max_daily_loss_pct" in updates and updates["max_daily_loss_pct"] is not None:
                val = float(updates["max_daily_loss_pct"])
                self.risk_manager.max_daily_loss_pct = val
                settings.max_daily_loss_pct = val
                applied.append(f"max_daily_loss_pct={val:.4f}")

            if "max_concurrent_positions" in updates and updates["max_concurrent_positions"] is not None:
                ival = int(updates["max_concurrent_positions"])
                self.risk_manager.max_concurrent_positions = ival
                self.broker.max_concurrent_positions = ival
                settings.max_concurrent_positions = ival
                applied.append(f"max_concurrent_positions={ival}")

            if "ema_period" in updates and updates["ema_period"] is not None:
                ival = int(updates["ema_period"])
                self.strategy.ema_period = ival
                settings.ema_period = ival
                recalc_indicators = True
                applied.append(f"ema_period={ival}")

            if "adx_threshold" in updates and updates["adx_threshold"] is not None:
                val = float(updates["adx_threshold"])
                self.strategy.adx_threshold = val
                settings.adx_threshold = val
                applied.append(f"adx_threshold={val:g}")

            if "atr_sl_multiplier" in updates and updates["atr_sl_multiplier"] is not None:
                val = float(updates["atr_sl_multiplier"])
                self.strategy.atr_sl_multiplier = val
                settings.atr_sl_multiplier = val
                applied.append(f"atr_sl_multiplier={val:g}")

            if "atr_trail_multiplier" in updates and updates["atr_trail_multiplier"] is not None:
                val = float(updates["atr_trail_multiplier"])
                self.strategy.trail_mult = val
                self.broker.trail_mult = val
                settings.atr_trail_multiplier = val
                applied.append(f"atr_trail_multiplier={val:g}")

            if recalc_indicators:
                for sym, cached_df in list(self._candles_cache.items()):
                    self._candles_cache[sym] = self.strategy.calculate_indicators(cached_df)

            if applied:
                await self.log_event(
                    level="INFO",
                    event_type="CONFIG_UPDATE",
                    message="Updated runtime config: " + ", ".join(applied),
                )
                await self._broadcast_tick()

            return self.get_status_snapshot()["config"]

    async def get_chart_payload(self, raw_symbol: str, limit: int = 200) -> dict[str, Any]:
        """
        Return recent 4H OHLCV candles + EMA(100) + RSI(14) + ADX(14) + historical trade markers
        formatted for TradingView `lightweight-charts`.
        """
        symbol = normalize_symbol(raw_symbol)
        df = self._candles_cache.get(symbol)
        if df is None or df.empty:
            df_raw = await self.data_feed.fetch_latest_ohlcv_async(
                symbol=symbol,
                timeframe=self.timeframe,
                limit=max(limit, settings.candle_warmup_limit),
            )
            df = self.strategy.calculate_indicators(df_raw)
            self._candles_cache[symbol] = df

        df_view = df.copy()
        # Reflect live ticker price on the unclosed forming bar for smooth real-time chart display
        live_px = self.live_prices.get(symbol)
        if live_px is not None and not df_view.empty and not bool(df_view["is_closed"].iloc[-1]):
            last_idx = df_view.index[-1]
            df_view.loc[last_idx, "close"] = live_px
            df_view.loc[last_idx, "high"] = max(float(df_view.loc[last_idx, "high"]), live_px)
            df_view.loc[last_idx, "low"] = min(float(df_view.loc[last_idx, "low"]), live_px)
            df_view = self.strategy.calculate_indicators(df_view)

        df_tail = df_view.tail(limit)
        candles_out: list[dict[str, Any]] = []
        for row in df_tail.to_dict("records"):
            ts = int(row["timestamp"])
            candles_out.append(
                {
                    "timestamp": ts,
                    "time": ts // 1000,
                    "open": float(row["open"]),
                    "high": float(row["high"]),
                    "low": float(row["low"]),
                    "close": float(row["close"]),
                    "volume": float(row["volume"]),
                    "is_closed": bool(row["is_closed"]),
                    "ema_100": _clean_float(row.get("ema_100")),
                    "rsi_14": _clean_float(row.get("rsi_14")),
                    "atr_14": _clean_float(row.get("atr_14")),
                    "adx_14": _clean_float(row.get("adx_14")),
                }
            )

        min_ts = candles_out[0]["timestamp"] if candles_out else 0
        async with self.session_factory() as session:
            stmt = (
                select(TradeORM)
                .where(TradeORM.symbol == symbol, TradeORM.opened_at >= min_ts)
                .order_by(TradeORM.opened_at.asc())
            )
            trade_rows = (await session.execute(stmt)).scalars().all()

        markers: list[dict[str, Any]] = []
        for tr in trade_rows:
            entry_bar_sec = (int(tr.opened_at) // self.tf_ms) * (self.tf_ms // 1000)
            markers.append(
                {
                    "trade_id": tr.id,
                    "timestamp": int(tr.opened_at),
                    "time": entry_bar_sec,
                    "type": "ENTRY",
                    "side": tr.side,
                    "action": "BUY" if tr.side == "LONG" else "SELL",
                    "price": float(tr.entry_price),
                    "size": float(tr.size),
                    "pnl": None,
                    "reason": tr.entry_reason or "",
                }
            )
            if tr.status == "CLOSED" and tr.closed_at is not None and tr.exit_price is not None:
                exit_bar_sec = (int(tr.closed_at) // self.tf_ms) * (self.tf_ms // 1000)
                markers.append(
                    {
                        "trade_id": tr.id,
                        "timestamp": int(tr.closed_at),
                        "time": exit_bar_sec,
                        "type": "EXIT",
                        "side": tr.side,
                        "action": "SELL" if tr.side == "LONG" else "BUY",
                        "price": float(tr.exit_price),
                        "size": float(tr.size),
                        "pnl": float(tr.pnl),
                        "reason": tr.exit_reason or "",
                    }
                )

        markers.sort(key=lambda m: m["timestamp"])
        return {
            "symbol": symbol,
            "timeframe": self.timeframe,
            "count": len(candles_out),
            "candles": candles_out,
            "markers": markers,
        }
