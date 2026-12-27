from __future__ import annotations

import asyncio
import inspect
import logging
import time
from datetime import datetime, timezone
from typing import Any

import ccxt.async_support as ccxt_async
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.brokers.base import BaseBroker
from backend.config import (
    LiveTradingSafetyError,
    settings,
    validate_live_trading_interlock,
)
from backend.core.models import Candle, ClosedTrade, Order, Position, Signal
from backend.db.database import AsyncSessionLocal
from backend.db.schemas import TradeORM

logger = logging.getLogger(__name__)


def _normalize_internal_symbol(raw_symbol: str) -> str:
    """Convert CCXT swap symbol ('BTC/USDT:USDT', 'BTCUSDT') to internal 'BTC/USDT'."""
    s = str(raw_symbol or "").strip().upper()
    if ":" in s:
        s = s.split(":", 1)[0]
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


class LiveBroker(BaseBroker):
    """
    USDT Perpetual (Linear Swap) Broker via `ccxt.async_support` for Testnet & Live execution.
    Safety & Risk Features:
    - Dual Safety Interlock: refuses to instantiate in `live` mode unless
      `LIVE_TRADING_CONFIRM == 'YES_REAL_MONEY'`.
    - Testnet Sandbox Isolation: enforces `exchange.set_sandbox_mode(True)` when `broker_mode == 'testnet'`.
    - Strict 10s Network Timeout on all exchange calls.
    - Hard Position Cap (`MAX_POSITION_USDT`): clamps order size so single-trade notional never exceeds cap.
    - Exchange Precision & Min Lot Validation: formats every amount/price through
      `amount_to_precision()` / `price_to_precision()` and checks `limits.amount.min` & `limits.cost.min`.
    - Exchange-Native Stop-Loss: immediately places a `reduceOnly` Stop-Market order on entry, and
      atomically cancels & replaces it whenever Trailing Stop ratchets on a closed candle.
    - Startup Reconciliation: syncs real exchange positions (`fetch_positions()`) with local SQLite.
    - Kill Switch (`close_all_positions`): cancels all open orders and flattens all positions via
      `reduceOnly` market orders.
    """

    CCXT_TIMEOUT_MS = 10_000
    ASYNC_TIMEOUT_SEC = 10.0

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession] = AsyncSessionLocal,
        broker_mode: str = settings.broker_mode,
        live_trading_confirm: str = settings.live_trading_confirm,
        exchange_id: str = settings.exchange_id,
        api_key: str = settings.api_key,
        api_secret: str = settings.api_secret,
        max_position_usdt: float = settings.max_position_usdt,
        taker_fee_rate: float = settings.taker_fee_rate,
        slippage_rate: float = 0.0,
        trail_mult: float = settings.atr_trail_multiplier,
        max_concurrent_positions: int = settings.max_concurrent_positions,
        exchange: Any | None = None,
    ) -> None:
        self.broker_mode = str(broker_mode).strip().lower()
        self.live_trading_confirm = str(live_trading_confirm).strip()

        # 1. Enforce Dual Safety Interlock immediately before touching exchange/network
        validate_live_trading_interlock(self.broker_mode, self.live_trading_confirm)

        if self.broker_mode not in ("testnet", "live"):
            raise ValueError(
                f"LiveBroker requires broker_mode in ('testnet', 'live'), got '{self.broker_mode}'"
            )
        if float(max_position_usdt) <= 0.0:
            raise ValueError(f"max_position_usdt must be > 0, got {max_position_usdt}")

        self.session_factory = session_factory
        self.exchange_id = str(exchange_id).strip().lower()
        self.api_key = str(api_key).strip()
        self.api_secret = str(api_secret).strip()
        self.max_position_usdt = float(max_position_usdt)

        self.taker_fee_rate = float(taker_fee_rate)
        self.slippage_rate = float(slippage_rate)
        self.trail_mult = float(trail_mult)
        self.max_concurrent_positions = int(max_concurrent_positions)

        self.balance: float = 0.0
        self._positions: list[Position] = []
        self._sl_order_ids: dict[str, str] = {}
        self._last_prices: dict[str, float] = {}
        self._last_timestamp: int = int(time.time() * 1000)
        self._order_seq: int = 0
        self._markets_lock = asyncio.Lock()

        # 2. Instantiate or bind CCXT async USDT Perpetual client with strict 10s timeout
        if exchange is not None:
            self.exchange = exchange
            if getattr(self.exchange, "timeout", None) is None or isinstance(
                getattr(self.exchange, "timeout", None), int
            ):
                try:
                    self.exchange.timeout = self.CCXT_TIMEOUT_MS
                except Exception:
                    pass
        else:
            if not self.api_key or not self.api_secret:
                raise LiveTradingSafetyError(
                    f"API_KEY and API_SECRET are required in .env when BROKER_MODE={self.broker_mode}"
                )
            if not hasattr(ccxt_async, self.exchange_id):
                raise ValueError(f"Unsupported CCXT async exchange: '{self.exchange_id}'")

            exchange_cls = getattr(ccxt_async, self.exchange_id)
            self.exchange = exchange_cls(
                {
                    "apiKey": self.api_key,
                    "secret": self.api_secret,
                    "enableRateLimit": True,
                    "timeout": self.CCXT_TIMEOUT_MS,
                    "options": {
                        "defaultType": "swap",
                        "defaultSubType": "linear",
                    },
                }
            )

        # 3. Force sandbox mode whenever running in Testnet
        if self.broker_mode == "testnet":
            self.exchange.set_sandbox_mode(True)

    async def _call_exchange(self, fn: Any, *args: Any, **kwargs: Any) -> Any:
        """Execute an exchange API call bounded by a strict 10-second timeout."""
        result = fn(*args, **kwargs)
        if inspect.isawaitable(result):
            return await asyncio.wait_for(result, timeout=self.ASYNC_TIMEOUT_SEC)
        return result

    async def _ensure_markets(self) -> None:
        if not getattr(self.exchange, "markets", None):
            async with self._markets_lock:
                if not getattr(self.exchange, "markets", None):
                    await self._call_exchange(self.exchange.load_markets)

    def _to_exchange_symbol(self, symbol: str) -> str:
        """Resolve internal 'BTC/USDT' to exchange perpetual symbol (e.g. 'BTC/USDT:USDT')."""
        norm = _normalize_internal_symbol(symbol)
        markets = getattr(self.exchange, "markets", None) or {}
        if ":" not in norm and norm.endswith("/USDT"):
            swap_sym = f"{norm}:USDT"
            if swap_sym in markets:
                return swap_sym
        if norm in markets:
            return norm
        return norm

    def _get_market_info(self, ex_symbol: str, internal_symbol: str) -> dict[str, Any]:
        markets = getattr(self.exchange, "markets", None) or {}
        if ex_symbol in markets and isinstance(markets[ex_symbol], dict):
            return markets[ex_symbol]
        if internal_symbol in markets and isinstance(markets[internal_symbol], dict):
            return markets[internal_symbol]
        return {}

    def _format_amount(self, ex_symbol: str, amount: float) -> float:
        prec_str = self.exchange.amount_to_precision(ex_symbol, float(amount))
        return float(prec_str)

    def _format_price(self, ex_symbol: str, price: float) -> float:
        prec_str = self.exchange.price_to_precision(ex_symbol, float(price))
        return float(prec_str)

    def _validate_order_limits(
        self,
        ex_symbol: str,
        internal_symbol: str,
        prec_amount: float,
        prec_price: float,
    ) -> str | None:
        """Return rejection reason if formatted order violates exchange minimum lot or notional limits."""
        if prec_amount <= 0.0:
            return f"Formatted order amount is non-positive ({prec_amount})"

        market = self._get_market_info(ex_symbol, internal_symbol)
        limits = market.get("limits") or {}
        amount_limits = limits.get("amount") or {}
        cost_limits = limits.get("cost") or {}

        min_amount = amount_limits.get("min")
        if min_amount is not None and float(min_amount) > 0:
            if prec_amount < float(min_amount):
                return (
                    f"Order size {prec_amount} is below exchange minimum order amount "
                    f"{float(min_amount)} for {ex_symbol}"
                )

        min_cost = cost_limits.get("min")
        if min_cost is not None and float(min_cost) > 0 and prec_price > 0:
            notional = prec_amount * prec_price
            if notional < float(min_cost):
                return (
                    f"Order notional ${notional:.2f} is below exchange minimum cost "
                    f"${float(min_cost):.2f} for {ex_symbol}"
                )

        return None

    async def _fetch_active_exchange_positions(self) -> dict[str, dict[str, Any]]:
        """
        Fetch live USDT Perpetual positions via `exchange.fetch_positions()` and normalize
        into a mapping keyed by internal symbol (e.g. 'BTC/USDT').
        """
        raw_positions = await self._call_exchange(self.exchange.fetch_positions)
        active: dict[str, dict[str, Any]] = {}
        if not raw_positions:
            return active

        for p in raw_positions:
            if not isinstance(p, dict):
                continue
            raw_sym = p.get("symbol") or (p.get("info") or {}).get("symbol")
            if not raw_sym:
                continue

            contracts_val = p.get("contracts")
            if contracts_val is None:
                contracts_val = p.get("amount") if p.get("amount") is not None else p.get("size")
            if contracts_val is None:
                info = p.get("info") or {}
                contracts_val = info.get("positionAmt") or info.get("size") or 0.0

            signed_qty = float(contracts_val or 0.0)
            abs_contracts = abs(signed_qty)
            if abs_contracts <= 1e-12:
                continue

            contract_size = float(p.get("contractSize") or 1.0)
            base_size = abs_contracts * contract_size

            raw_side = str(p.get("side") or "").strip().lower()
            if raw_side in ("long", "buy"):
                side = "LONG"
            elif raw_side in ("short", "sell"):
                side = "SHORT"
            else:
                side = "LONG" if signed_qty > 0 else "SHORT"

            internal_sym = _normalize_internal_symbol(str(raw_sym))
            entry_px = float(p.get("entryPrice") or p.get("markPrice") or 0.0)
            mark_px = float(p.get("markPrice") or entry_px or 0.0)
            upnl = float(p.get("unrealizedPnl") or 0.0)
            ts = int(p.get("timestamp") or int(time.time() * 1000))

            active[internal_sym] = {
                "symbol": internal_sym,
                "exchange_symbol": str(raw_sym),
                "side": side,
                "size": base_size,
                "entry_price": entry_px,
                "mark_price": mark_px,
                "unrealized_pnl": upnl,
                "timestamp": ts,
            }

        return active

    async def _discover_existing_sl_orders(self, symbols: list[str]) -> None:
        """Recover existing exchange-side `reduceOnly` stop-loss order IDs upon startup."""
        if not hasattr(self.exchange, "fetch_open_orders"):
            return
        for sym in symbols:
            ex_sym = self._to_exchange_symbol(sym)
            try:
                open_orders = await self._call_exchange(self.exchange.fetch_open_orders, ex_sym)
                for ord_item in open_orders or []:
                    if not isinstance(ord_item, dict):
                        continue
                    is_reduce = bool(
                        ord_item.get("reduceOnly")
                        or (ord_item.get("info") or {}).get("reduceOnly")
                    )
                    has_stop = (
                        ord_item.get("stopPrice") is not None
                        or ord_item.get("triggerPrice") is not None
                        or ord_item.get("stopLossPrice") is not None
                        or "stop" in str(ord_item.get("type") or "").lower()
                    )
                    if (is_reduce or has_stop) and ord_item.get("id"):
                        self._sl_order_ids[sym] = str(ord_item["id"])
                        break
            except Exception as exc:
                logger.debug("Could not inspect open orders for %s during reconciliation: %s", sym, exc)

    async def initialize(self) -> float:
        """
        Startup State Reconciliation:
        1. Loads exchange markets & fetches real USDT balance.
        2. Calls `fetch_positions()` on the exchange and reconciles open positions with local SQLite:
           - Stale SQLite `OPEN` rows missing on exchange -> closed as `EXCHANGE_RECONCILED_CLOSE`.
           - Live exchange positions missing in SQLite -> inserted as `OPEN` (`EXCHANGE_RECONCILED`).
           - Matching positions -> synchronized size/entry_price while preserving trailing stop state.
        3. Recovers active stop-loss order IDs and returns today's UTC realized PnL.
        """
        await self._ensure_markets()
        await self.get_balance()

        now_dt = datetime.now(timezone.utc)
        now_ms = int(now_dt.timestamp() * 1000)
        today_start_dt = datetime(now_dt.year, now_dt.month, now_dt.day, tzinfo=timezone.utc)
        today_start_ms = int(today_start_dt.timestamp() * 1000)

        ex_positions = await self._fetch_active_exchange_positions()

        async with self.session_factory() as session:
            open_stmt = select(TradeORM).where(TradeORM.status == "OPEN").order_by(TradeORM.id.asc())
            db_open_rows = list((await session.execute(open_stmt)).scalars().all())

            matched_symbols: set[str] = set()
            reconciled_rows: list[TradeORM] = []

            for row in db_open_rows:
                ex_pos = ex_positions.get(row.symbol)
                if ex_pos is not None and ex_pos["side"] == row.side and row.symbol not in matched_symbols:
                    matched_symbols.add(row.symbol)
                    row.size = float(ex_pos["size"])
                    if ex_pos["entry_price"] > 0:
                        row.entry_price = float(ex_pos["entry_price"])
                    reconciled_rows.append(row)
                else:
                    # Position no longer open on exchange (e.g. exchange SL triggered while offline)
                    exit_px = float(
                        self._last_prices.get(row.symbol)
                        or row.current_sl
                        or row.entry_price
                    )
                    if row.side == "LONG":
                        gross_pnl = (exit_px - float(row.entry_price)) * float(row.size)
                    else:
                        gross_pnl = (float(row.entry_price) - exit_px) * float(row.size)
                    est_exit_fee = float(row.size) * exit_px * self.taker_fee_rate
                    total_fee = float(row.entry_fee or 0.0) + est_exit_fee
                    row.exit_price = exit_px
                    row.fee = total_fee
                    row.pnl = gross_pnl - total_fee
                    row.exit_reason = "EXCHANGE_RECONCILED_CLOSE"
                    row.closed_at = now_ms
                    row.status = "CLOSED"
                    logger.warning(
                        "Reconciliation closed stale local position %s (%s) missing on exchange.",
                        row.symbol,
                        row.side,
                    )

            # Insert any live exchange positions not yet tracked in local SQLite
            for sym, ex_pos in ex_positions.items():
                if sym in matched_symbols:
                    continue
                entry_px = float(ex_pos["entry_price"])
                new_row = TradeORM(
                    symbol=sym,
                    side=ex_pos["side"],
                    entry_price=entry_px,
                    exit_price=None,
                    size=float(ex_pos["size"]),
                    sl=None,
                    current_sl=None,
                    take_profit=None,
                    trailing_stop_mult=self.trail_mult,
                    highest_high=entry_px,
                    lowest_low=entry_px,
                    entry_fee=0.0,
                    fee=0.0,
                    pnl=0.0,
                    entry_reason="EXCHANGE_RECONCILED",
                    exit_reason=None,
                    opened_at=int(ex_pos["timestamp"]),
                    closed_at=None,
                    status="OPEN",
                )
                session.add(new_row)
                await session.flush()
                reconciled_rows.append(new_row)
                logger.info(
                    "Reconciliation imported live exchange position into SQLite: %s %s size=%.6f @ %.4f",
                    ex_pos["side"],
                    sym,
                    ex_pos["size"],
                    entry_px,
                )

            await session.commit()
            for r in reconciled_rows:
                await session.refresh(r)

            max_id_stmt = select(func.coalesce(func.max(TradeORM.id), 0))
            self._order_seq = int((await session.execute(max_id_stmt)).scalar_one())

            today_pnl_stmt = select(func.coalesce(func.sum(TradeORM.pnl), 0.0)).where(
                TradeORM.status == "CLOSED",
                TradeORM.closed_at >= today_start_ms,
            )
            today_realized_pnl = float((await session.execute(today_pnl_stmt)).scalar_one())

        restored: list[Position] = []
        for row in reconciled_rows:
            ex_pos = ex_positions.get(row.symbol, {})
            mark_px = float(ex_pos.get("mark_price") or row.entry_price)
            if mark_px > 0:
                self._last_prices[row.symbol] = mark_px
            upnl = float(ex_pos.get("unrealized_pnl") or 0.0)
            restored.append(
                Position(
                    id=f"LV-POS-{row.id:05d}",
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
                    unrealized_pnl=upnl,
                    reason=row.entry_reason or "",
                )
            )

        self._positions = restored
        if self._positions:
            await self._discover_existing_sl_orders([p.symbol for p in self._positions])

        logger.info(
            "LiveBroker (%s/%s) initialized | Balance: $%.2f | Reconciled Positions: %d | Today Realized PnL: $%+.2f",
            self.exchange_id,
            self.broker_mode.upper(),
            self.balance,
            len(self._positions),
            today_realized_pnl,
        )
        return today_realized_pnl

    async def close(self) -> None:
        """Close underlying CCXT async HTTP session."""
        if hasattr(self.exchange, "close"):
            try:
                await self._call_exchange(self.exchange.close)
            except Exception as exc:
                logger.debug("Error closing CCXT async exchange: %s", exc)

    async def get_balance(self) -> float:
        """Fetch realized USDT wallet balance from the exchange."""
        bal = await self._call_exchange(self.exchange.fetch_balance)
        if isinstance(bal, dict):
            usdt_bucket = bal.get("USDT") or {}
            total_map = bal.get("total") or {}
            free_map = bal.get("free") or {}
            val = (
                usdt_bucket.get("total")
                if usdt_bucket.get("total") is not None
                else total_map.get("USDT")
            )
            if val is None:
                val = (
                    usdt_bucket.get("free")
                    if usdt_bucket.get("free") is not None
                    else free_map.get("USDT")
                )
            if val is not None:
                self.balance = float(val)
        return self.balance

    async def get_positions(self) -> list[Position]:
        return list(self._positions)

    def has_open_position(self, symbol: str) -> bool:
        norm = _normalize_internal_symbol(symbol)
        return any(p.symbol == norm for p in self._positions)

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
                self._last_prices[_normalize_internal_symbol(sym)] = float(px)
        if timestamp_ms is not None:
            self._last_timestamp = timestamp_ms

        for pos in self._positions:
            px = self._last_prices.get(pos.symbol, pos.entry_price)
            if pos.side == "LONG":
                pos.unrealized_pnl = (px - pos.entry_price) * pos.size
            else:
                pos.unrealized_pnl = (pos.entry_price - px) * pos.size

    async def _place_native_stop_loss(
        self,
        ex_symbol: str,
        pos_side: str,
        size: float,
        stop_price: float,
    ) -> str:
        """
        Place an exchange-native `reduceOnly` Stop-Market order so the position remains
        protected on the exchange matching engine even if the local bot crashes.
        """
        sl_side = "sell" if pos_side == "LONG" else "buy"
        prec_amount = self._format_amount(ex_symbol, size)
        prec_stop_price = self._format_price(ex_symbol, stop_price)

        sl_resp = await self._call_exchange(
            self.exchange.create_order,
            ex_symbol,
            "market",
            sl_side,
            prec_amount,
            None,
            {
                "stopLossPrice": prec_stop_price,
                "reduceOnly": True,
            },
        )
        sl_id = str((sl_resp or {}).get("id") or "")
        logger.info(
            "Placed exchange-native reduceOnly Stop-Market | %s %s size=%s @ stop=%s (id=%s)",
            sl_side.upper(),
            ex_symbol,
            prec_amount,
            prec_stop_price,
            sl_id,
        )
        return sl_id

    async def _cancel_stop_order_for_symbol(self, internal_symbol: str, ex_symbol: str) -> None:
        """Cancel the currently tracked stop-loss order (or open reduceOnly trigger orders) for a symbol."""
        old_sl_id = self._sl_order_ids.pop(internal_symbol, None)
        if old_sl_id:
            try:
                await self._call_exchange(self.exchange.cancel_order, old_sl_id, ex_symbol)
                return
            except Exception as exc:
                logger.warning(
                    "cancel_order(%s, %s) returned warning (%s); checking open orders fallback.",
                    old_sl_id,
                    ex_symbol,
                    exc,
                )

        if hasattr(self.exchange, "fetch_open_orders"):
            try:
                open_orders = await self._call_exchange(self.exchange.fetch_open_orders, ex_symbol)
                for ord_item in open_orders or []:
                    if isinstance(ord_item, dict) and ord_item.get("id"):
                        is_reduce = bool(
                            ord_item.get("reduceOnly")
                            or (ord_item.get("info") or {}).get("reduceOnly")
                        )
                        has_stop = (
                            ord_item.get("stopPrice") is not None
                            or ord_item.get("triggerPrice") is not None
                            or ord_item.get("stopLossPrice") is not None
                        )
                        if is_reduce or has_stop:
                            await self._call_exchange(
                                self.exchange.cancel_order, str(ord_item["id"]), ex_symbol
                            )
            except Exception as exc:
                logger.warning("Fallback stop-order cleanup warning for %s: %s", ex_symbol, exc)

    async def _cancel_all_symbol_orders(self, internal_symbol: str, ex_symbol: str) -> None:
        """Cancel ALL resting / conditional open orders for a symbol (used by Kill Switch)."""
        self._sl_order_ids.pop(internal_symbol, None)
        if hasattr(self.exchange, "cancel_all_orders"):
            try:
                await self._call_exchange(self.exchange.cancel_all_orders, ex_symbol)
                return
            except Exception as exc:
                logger.warning(
                    "cancel_all_orders(%s) failed (%s); falling back to per-order cancel.",
                    ex_symbol,
                    exc,
                )

        if hasattr(self.exchange, "fetch_open_orders"):
            open_orders = await self._call_exchange(self.exchange.fetch_open_orders, ex_symbol)
            for ord_item in open_orders or []:
                if isinstance(ord_item, dict) and ord_item.get("id"):
                    await self._call_exchange(
                        self.exchange.cancel_order, str(ord_item["id"]), ex_symbol
                    )

    async def place_order(self, signal: Signal, size: float) -> Order:
        """
        Execute a USDT Perpetual market entry order with:
        1. `MAX_POSITION_USDT` notional clamping
        2. `amount_to_precision()` & `price_to_precision()` formatting + minimum lot checks
        3. Immediate exchange-native `reduceOnly` Stop-Market order placement
        4. Local SQLite persistence
        """
        self._order_seq += 1
        order_symbol = _normalize_internal_symbol(signal.symbol or settings.default_symbol)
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
                id=f"LV-ORD-REJ-{self._order_seq:05d}",
                symbol=order_symbol,
                side="BUY" if signal.action != "SELL" else "SELL",
                size=max(float(size), 0.0),
                requested_price=signal.entry_price,
                filled_price=0.0,
                fee=0.0,
                stop_loss=signal.stop_loss,
                take_profit=signal.take_profit,
                status="REJECTED",
                timestamp=now_ms,
                reason=reject_reason,
            )

        await self._ensure_markets()
        ex_symbol = self._to_exchange_symbol(order_symbol)

        raw_ref_price = self._last_prices.get(order_symbol, signal.entry_price)
        if raw_ref_price <= 0:
            raw_ref_price = signal.entry_price
        prec_ref_price = self._format_price(ex_symbol, raw_ref_price)

        # Enforce hard MAX_POSITION_USDT notional cap to prevent over-sizing bugs
        capped_size = float(size)
        if self.max_position_usdt > 0 and prec_ref_price > 0:
            notional_usdt = capped_size * prec_ref_price
            if notional_usdt > self.max_position_usdt:
                capped_size = self.max_position_usdt / prec_ref_price
                logger.warning(
                    "Clamped %s order notional $%.2f -> MAX_POSITION_USDT ($%.2f) | size %.6f -> %.6f",
                    order_symbol,
                    notional_usdt,
                    self.max_position_usdt,
                    size,
                    capped_size,
                )

        prec_size = self._format_amount(ex_symbol, capped_size)
        prec_sl = (
            self._format_price(ex_symbol, signal.stop_loss)
            if signal.stop_loss is not None
            else None
        )
        prec_tp = (
            self._format_price(ex_symbol, signal.take_profit)
            if signal.take_profit is not None
            else None
        )

        limit_err = self._validate_order_limits(ex_symbol, order_symbol, prec_size, prec_ref_price)
        if limit_err is not None:
            logger.warning("Order rejected before submission (%s): %s", order_symbol, limit_err)
            return Order(
                id=f"LV-ORD-REJ-{self._order_seq:05d}",
                symbol=order_symbol,
                side=signal.action,
                size=max(prec_size, 0.0),
                requested_price=prec_ref_price,
                filled_price=0.0,
                fee=0.0,
                stop_loss=prec_sl,
                take_profit=prec_tp,
                status="REJECTED",
                timestamp=now_ms,
                reason=limit_err,
            )

        entry_side = "buy" if signal.action == "BUY" else "sell"
        pos_side = "LONG" if signal.action == "BUY" else "SHORT"

        entry_resp = await self._call_exchange(
            self.exchange.create_order,
            ex_symbol,
            "market",
            entry_side,
            prec_size,
        )

        raw_order_id = (entry_resp or {}).get("id")
        filled_size = float(
            (entry_resp or {}).get("filled")
            or (entry_resp or {}).get("amount")
            or prec_size
        )
        filled_price = float(
            (entry_resp or {}).get("average")
            or (entry_resp or {}).get("price")
            or prec_ref_price
        )
        fee_dict = (entry_resp or {}).get("fee") or {}
        if fee_dict.get("cost") is not None:
            entry_fee = float(fee_dict["cost"])
        else:
            entry_fee = filled_size * filled_price * self.taker_fee_rate

        # Immediately attach exchange-native reduceOnly Stop-Market order
        if prec_sl is not None and prec_sl > 0:
            try:
                sl_id = await self._place_native_stop_loss(
                    ex_symbol=ex_symbol,
                    pos_side=pos_side,
                    size=filled_size,
                    stop_price=prec_sl,
                )
                if sl_id:
                    self._sl_order_ids[order_symbol] = sl_id
            except Exception as sl_exc:
                logger.critical(
                    "CRITICAL: Native Stop-Loss placement failed for %s (%s). Emergency closing position!",
                    order_symbol,
                    sl_exc,
                )
                emergency_side = "sell" if pos_side == "LONG" else "buy"
                emergency_qty = self._format_amount(ex_symbol, filled_size)
                try:
                    await self._call_exchange(
                        self.exchange.create_order,
                        ex_symbol,
                        "market",
                        emergency_side,
                        emergency_qty,
                        None,
                        {"reduceOnly": True},
                    )
                except Exception as close_exc:
                    logger.critical("CRITICAL: Emergency close also failed for %s: %s", order_symbol, close_exc)
                raise

        eff_trail = signal.trailing_stop_mult if prec_tp is None else None
        if eff_trail is None and prec_tp is None:
            eff_trail = self.trail_mult

        trade_row = TradeORM(
            symbol=order_symbol,
            side=pos_side,
            entry_price=filled_price,
            exit_price=None,
            size=filled_size,
            sl=prec_sl,
            current_sl=prec_sl,
            take_profit=prec_tp,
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

        self._last_prices[order_symbol] = filled_price

        pos = Position(
            id=f"LV-POS-{trade_row.id:05d}",
            db_trade_id=trade_row.id,
            symbol=order_symbol,
            side=pos_side,  # type: ignore[arg-type]
            size=filled_size,
            entry_price=filled_price,
            initial_stop_loss=prec_sl,
            stop_loss=prec_sl,
            take_profit=prec_tp,
            trailing_stop_mult=eff_trail,
            highest_high=filled_price,
            lowest_low=filled_price,
            entry_fee=entry_fee,
            opened_at=now_ms,
            unrealized_pnl=0.0,
            reason=signal.reason,
        )
        self._positions.append(pos)

        try:
            await self.get_balance()
        except Exception:
            self.balance = max(0.0, self.balance - entry_fee)

        return Order(
            id=str(raw_order_id or f"LV-ORD-{trade_row.id:05d}"),
            symbol=order_symbol,
            side=signal.action,
            size=filled_size,
            requested_price=prec_ref_price,
            filled_price=filled_price,
            fee=entry_fee,
            stop_loss=prec_sl,
            take_profit=prec_tp,
            status="FILLED",
            timestamp=now_ms,
            reason=signal.reason,
        )

    async def _persist_closed_position(
        self,
        pos: Position,
        filled_exit: float,
        timestamp_ms: int,
        exit_reason: str,
        exit_fee: float | None = None,
    ) -> ClosedTrade:
        if pos.side == "LONG":
            gross_pnl = (filled_exit - pos.entry_price) * pos.size
        else:
            gross_pnl = (pos.entry_price - filled_exit) * pos.size

        eff_exit_fee = (
            float(exit_fee)
            if exit_fee is not None
            else (pos.size * filled_exit * self.taker_fee_rate)
        )
        total_fees = pos.entry_fee + eff_exit_fee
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

        notional = pos.entry_price * pos.size
        return_pct = (net_pnl / notional * 100.0) if notional > 0 else 0.0

        return ClosedTrade(
            id=f"LV-TRD-{pos.db_trade_id or 0:05d}",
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
        10-second live monitor:
        Updates mark prices and checks `fetch_positions()` on the exchange to detect
        positions closed natively on the exchange (e.g. Stop-Market triggered), syncing SQLite.
        """
        self.update_mark_prices(prices, timestamp_ms)
        if not self._positions:
            return []

        ex_positions = await self._fetch_active_exchange_positions()
        remaining: list[Position] = []
        closed_trades: list[ClosedTrade] = []

        for pos in self._positions:
            ex_pos = ex_positions.get(pos.symbol)
            if ex_pos is not None and ex_pos["side"] == pos.side:
                pos.size = float(ex_pos["size"])
                remaining.append(pos)
                continue

            # Position was closed on the exchange (e.g. native Stop-Loss filled)
            self._sl_order_ids.pop(pos.symbol, None)
            exit_px = float(
                self._last_prices.get(pos.symbol)
                or pos.stop_loss
                or pos.entry_price
            )
            if pos.side == "LONG":
                reason = (
                    "TRAILING_STOP"
                    if (pos.stop_loss is not None and pos.stop_loss > pos.entry_price)
                    else "STOP_LOSS"
                )
            else:
                reason = (
                    "TRAILING_STOP"
                    if (pos.stop_loss is not None and pos.stop_loss < pos.entry_price)
                    else "STOP_LOSS"
                )
            closed_trades.append(
                await self._persist_closed_position(pos, exit_px, timestamp_ms, reason)
            )

        self._positions = remaining
        if closed_trades:
            try:
                await self.get_balance()
            except Exception as exc:
                logger.debug("Balance refresh after native stop trigger failed: %s", exc)

        return closed_trades

    async def update_trailing_stop_on_closed_candle(
        self,
        candle: Candle,
        curr_atr: float,
    ) -> tuple[Position, float, float] | None:
        """
        Ratchet trailing stop strictly AFTER a 4H candle closes:
        1. Calculates new trailing stop and formats with `exchange.price_to_precision()`.
        2. If stop-loss improved, cancels old exchange stop-loss order and immediately
           places a new `reduceOnly` Stop-Market order at the updated price.
        3. Persists updated `current_sl`, `highest_high`, `lowest_low` to SQLite.
        """
        if not candle.is_closed or curr_atr <= 0:
            return None

        norm_sym = _normalize_internal_symbol(candle.symbol)
        target_pos = next((p for p in self._positions if p.symbol == norm_sym), None)
        if target_pos is None:
            return None
        if target_pos.take_profit is not None or target_pos.trailing_stop_mult is None:
            return None

        await self._ensure_markets()
        ex_symbol = self._to_exchange_symbol(norm_sym)

        old_sl = float(target_pos.stop_loss) if target_pos.stop_loss is not None else 0.0
        extreme_changed = False
        sl_changed = False
        new_sl = old_sl

        if target_pos.side == "LONG":
            prev_high = (
                target_pos.highest_high
                if target_pos.highest_high is not None
                else target_pos.entry_price
            )
            new_high = max(prev_high, candle.high)
            raw_candidate_sl = new_high - (target_pos.trailing_stop_mult * curr_atr)
            prec_candidate_sl = self._format_price(ex_symbol, raw_candidate_sl)
            if target_pos.stop_loss is None or prec_candidate_sl > old_sl:
                new_sl = prec_candidate_sl
                sl_changed = True
            if new_high != prev_high:
                target_pos.highest_high = new_high
                extreme_changed = True
        else:
            prev_low = (
                target_pos.lowest_low
                if target_pos.lowest_low is not None
                else target_pos.entry_price
            )
            new_low = min(prev_low, candle.low)
            raw_candidate_sl = new_low + (target_pos.trailing_stop_mult * curr_atr)
            prec_candidate_sl = self._format_price(ex_symbol, raw_candidate_sl)
            if target_pos.stop_loss is None or prec_candidate_sl < old_sl:
                new_sl = prec_candidate_sl
                sl_changed = True
            if new_low != prev_low:
                target_pos.lowest_low = new_low
                extreme_changed = True

        if sl_changed:
            await self._cancel_stop_order_for_symbol(norm_sym, ex_symbol)
            new_sl_id = await self._place_native_stop_loss(
                ex_symbol=ex_symbol,
                pos_side=target_pos.side,
                size=target_pos.size,
                stop_price=new_sl,
            )
            if new_sl_id:
                self._sl_order_ids[norm_sym] = new_sl_id
            target_pos.stop_loss = new_sl

        if (sl_changed or extreme_changed) and target_pos.db_trade_id is not None:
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

        if sl_changed:
            return target_pos, old_sl, float(target_pos.stop_loss or 0.0)

        return None

    async def flatten_all_positions(self, timestamp_ms: int | None = None) -> list[ClosedTrade]:
        """
        Emergency Kill Switch implementation:
        1. Fetches live exchange positions to ensure no untracked exposure is missed.
        2. Cancels ALL open orders for every affected symbol.
        3. Submits `reduceOnly` market orders to flatten all open positions immediately.
        4. Updates SQLite trade records to `CLOSED` (`KILL_SWITCH`).
        """
        await self._ensure_markets()
        ts = timestamp_ms if timestamp_ms is not None else int(time.time() * 1000)

        ex_positions = await self._fetch_active_exchange_positions()
        local_by_sym: dict[str, Position] = {p.symbol: p for p in self._positions}

        all_symbols: list[str] = list(
            dict.fromkeys(
                list(local_by_sym.keys())
                + list(ex_positions.keys())
                + list(self._sl_order_ids.keys())
            )
        )
        if not all_symbols:
            return []

        closed_list: list[ClosedTrade] = []

        for sym in all_symbols:
            ex_symbol = self._to_exchange_symbol(sym)
            # 1. Cancel all open orders (including native Stop-Market orders) for this symbol
            await self._cancel_all_symbol_orders(sym, ex_symbol)

            # 2. Determine live position to flatten (prefer live exchange size if present)
            ex_pos = ex_positions.get(sym)
            local_pos = local_by_sym.get(sym)

            active_side: str | None = None
            raw_size: float = 0.0
            if ex_pos is not None and ex_pos["size"] > 0:
                active_side = ex_pos["side"]
                raw_size = float(ex_pos["size"])
            elif local_pos is not None and local_pos.size > 0 and not ex_positions:
                # Fallback when fetch_positions returned empty mock list while local state holds position
                active_side = local_pos.side
                raw_size = float(local_pos.size)

            filled_exit_px = self._last_prices.get(
                sym,
                float(ex_pos["mark_price"])
                if ex_pos and ex_pos.get("mark_price")
                else (local_pos.entry_price if local_pos else 0.0),
            )
            exit_fee: float | None = None

            if active_side is not None and raw_size > 0:
                close_side = "sell" if active_side == "LONG" else "buy"
                prec_close_size = self._format_amount(ex_symbol, raw_size)
                if prec_close_size > 0:
                    close_resp = await self._call_exchange(
                        self.exchange.create_order,
                        ex_symbol,
                        "market",
                        close_side,
                        prec_close_size,
                        None,
                        {"reduceOnly": True},
                    )
                    resp_px = (close_resp or {}).get("average") or (close_resp or {}).get("price")
                    if resp_px is not None and float(resp_px) > 0:
                        filled_exit_px = float(resp_px)
                    fee_dict = (close_resp or {}).get("fee") or {}
                    if fee_dict.get("cost") is not None:
                        exit_fee = float(fee_dict["cost"])

            if local_pos is not None:
                if raw_size > 0:
                    local_pos.size = raw_size
                closed_list.append(
                    await self._persist_closed_position(
                        local_pos,
                        filled_exit_px if filled_exit_px > 0 else local_pos.entry_price,
                        ts,
                        "KILL_SWITCH",
                        exit_fee=exit_fee,
                    )
                )

        self._positions.clear()
        self._sl_order_ids.clear()

        try:
            await self.get_balance()
        except Exception as exc:
            logger.debug("Balance refresh after Kill Switch failed: %s", exc)

        return closed_list

    async def close_all_positions(self) -> None:
        """BaseBroker contract method invoked by emergency Kill Switch."""
        await self.flatten_all_positions()
