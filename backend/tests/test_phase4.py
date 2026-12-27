from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.brokers.live_broker import LiveBroker
from backend.config import LiveTradingSafetyError, Settings
from backend.core.engine import TradingEngine
from backend.core.models import Candle, Signal
from backend.db.database import build_async_engine, close_db, init_db
from backend.db.schemas import TradeORM


def _make_mock_exchange() -> MagicMock:
    """Build a deterministic mock `ccxt.async_support` USDT Perpetual exchange."""
    ex = MagicMock()
    ex.timeout = 10_000
    ex.markets = {
        "BTC/USDT:USDT": {
            "id": "BTCUSDT",
            "symbol": "BTC/USDT:USDT",
            "limits": {
                "amount": {"min": 0.001},
                "cost": {"min": 5.0},
            },
        },
        "SOL/USDT:USDT": {
            "id": "SOLUSDT",
            "symbol": "SOL/USDT:USDT",
            "limits": {
                "amount": {"min": 0.1},
                "cost": {"min": 5.0},
            },
        },
    }

    ex.set_sandbox_mode = MagicMock()
    ex.amount_to_precision = MagicMock(side_effect=lambda sym, amt: f"{float(amt):.3f}")
    ex.price_to_precision = MagicMock(side_effect=lambda sym, px: f"{float(px):.1f}")

    ex.load_markets = AsyncMock(return_value=ex.markets)
    ex.fetch_balance = AsyncMock(
        return_value={"USDT": {"free": 10_000.0, "total": 10_000.0}, "total": {"USDT": 10_000.0}}
    )
    ex.fetch_positions = AsyncMock(return_value=[])
    ex.fetch_open_orders = AsyncMock(return_value=[])
    ex.cancel_order = AsyncMock(return_value={"id": "cancelled"})
    ex.cancel_all_orders = AsyncMock(return_value=[])
    ex.close = AsyncMock(return_value=None)

    order_counter = {"n": 0}

    async def _fake_create_order(
        symbol: str,
        order_type: str,
        side: str,
        amount: float,
        price: float | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        order_counter["n"] += 1
        p = params or {}
        if "stopLossPrice" in p:
            return {
                "id": f"SL-ORD-{order_counter['n']:03d}",
                "symbol": symbol,
                "type": order_type,
                "side": side,
                "amount": amount,
                "stopLossPrice": p["stopLossPrice"],
                "reduceOnly": p.get("reduceOnly", False),
                "status": "open",
            }
        return {
            "id": f"MKT-ORD-{order_counter['n']:03d}",
            "symbol": symbol,
            "type": order_type,
            "side": side,
            "amount": amount,
            "filled": amount,
            "average": 50_000.0 if "BTC" in symbol else 145.0,
            "fee": {"cost": round(amount * (50_000.0 if "BTC" in symbol else 145.0) * 0.0006, 4)},
            "status": "closed",
        }

    ex.create_order = AsyncMock(side_effect=_fake_create_order)
    return ex


class Phase4VerificationTests(unittest.TestCase):
    def test_1_dual_safety_interlock_blocks_unconfirmed_live_mode(self) -> None:
        """BROKER_MODE=live MUST refuse startup unless LIVE_TRADING_CONFIRM=YES_REAL_MONEY."""
        # 1. Settings validation fails when confirmation is missing or wrong
        with self.assertRaises(ValidationError):
            Settings(broker_mode="live", live_trading_confirm="")

        with self.assertRaises(ValidationError):
            Settings(broker_mode="live", live_trading_confirm="YES_I_CONFIRM")

        # 2. LiveBroker direct instantiation also enforces the dual safety lock
        mock_ex = _make_mock_exchange()
        with self.assertRaises(LiveTradingSafetyError):
            LiveBroker(
                broker_mode="live",
                live_trading_confirm="",
                exchange=mock_ex,
            )

        with self.assertRaises(LiveTradingSafetyError):
            LiveBroker(
                broker_mode="live",
                live_trading_confirm="false",
                exchange=mock_ex,
            )

        # 3. Exact confirmation token unlocks live mode without sandbox flag
        valid_settings = Settings(
            broker_mode="live",
            live_trading_confirm="YES_REAL_MONEY",
        )
        self.assertEqual(valid_settings.broker_mode, "live")

        live_broker = LiveBroker(
            broker_mode="live",
            live_trading_confirm="YES_REAL_MONEY",
            exchange=mock_ex,
        )
        self.assertEqual(live_broker.broker_mode, "live")
        mock_ex.set_sandbox_mode.assert_not_called()

    def test_2_testnet_enforces_sandbox_and_10s_ccxt_timeout(self) -> None:
        """BROKER_MODE=testnet must force set_sandbox_mode(True) and 10s network timeout."""
        mock_ex = _make_mock_exchange()
        tb = LiveBroker(
            broker_mode="testnet",
            exchange_id="bybit",
            exchange=mock_ex,
        )
        mock_ex.set_sandbox_mode.assert_called_once_with(True)
        self.assertEqual(tb.exchange.timeout, 10_000)
        self.assertEqual(tb.ASYNC_TIMEOUT_SEC, 10.0)

        # Verify real ccxt.async_support instantiation (offline config check + clean close)
        async def _verify_real_ccxt_init() -> None:
            real_tb = LiveBroker(
                broker_mode="testnet",
                exchange_id="bybit",
                api_key="dummy_testnet_key",
                api_secret="dummy_testnet_secret",
            )
            try:
                self.assertEqual(real_tb.exchange.timeout, 10_000)
                self.assertEqual(real_tb.exchange.options.get("defaultType"), "swap")
            finally:
                await real_tb.close()

        asyncio.run(_verify_real_ccxt_init())

    def test_3_precision_min_lot_and_max_position_usdt_cap(self) -> None:
        """Verify amount_to_precision, price_to_precision, min lot rejection, and MAX_POSITION_USDT cap."""

        async def _run() -> None:
            with tempfile.TemporaryDirectory() as tmpdir:
                db_file = (Path(tmpdir) / "phase4_prec.db").as_posix()
                eng = build_async_engine(f"sqlite+aiosqlite:///{db_file}")
                await init_db(eng)
                sf = async_sessionmaker(bind=eng, class_=AsyncSession, expire_on_commit=False)

                try:
                    mock_ex = _make_mock_exchange()
                    broker = LiveBroker(
                        session_factory=sf,
                        broker_mode="testnet",
                        max_position_usdt=1_000.0,
                        exchange=mock_ex,
                    )
                    await broker.initialize()

                    # Case A1: Order rounds down to 0.000 -> REJECTED
                    rej_zero = await broker.place_order(
                        Signal(
                            symbol="BTC/USDT",
                            action="BUY",
                            entry_price=50_000.0,
                            stop_loss=48_000.0,
                            reason="Zero rounded lot test",
                            timestamp=1_700_000_000_000,
                        ),
                        size=0.0003,
                    )
                    self.assertEqual(rej_zero.status, "REJECTED")

                    # Case A2: Non-zero precision size still below exchange min lot (0.050 < 0.1 SOL) -> REJECTED
                    rej_min_lot = await broker.place_order(
                        Signal(
                            symbol="SOL/USDT",
                            action="BUY",
                            entry_price=145.0,
                            stop_loss=138.0,
                            reason="Below min lot test",
                            timestamp=1_700_000_000_000,
                        ),
                        size=0.05,
                    )
                    self.assertEqual(rej_min_lot.status, "REJECTED")
                    self.assertIn("below exchange minimum order amount", rej_min_lot.reason)
                    mock_ex.create_order.assert_not_called()

                    # Case B: Oversized order (2.0 BTC = $100,000 > MAX_POSITION_USDT=$1,000)
                    # Must clamp to $1,000 / $50,000 = 0.020 BTC and pass through precision methods
                    filled_order = await broker.place_order(
                        Signal(
                            symbol="BTC/USDT",
                            action="BUY",
                            entry_price=50_000.0,
                            stop_loss=48_123.456,
                            reason="Hard cap clamp test",
                            timestamp=1_700_000_000_000,
                        ),
                        size=2.0,
                    )
                    self.assertEqual(filled_order.status, "FILLED")
                    self.assertAlmostEqual(filled_order.size, 0.020, places=6)
                    self.assertAlmostEqual(float(filled_order.stop_loss or 0.0), 48_123.5, places=4)
                    self.assertGreaterEqual(mock_ex.amount_to_precision.call_count, 2)
                    self.assertGreaterEqual(mock_ex.price_to_precision.call_count, 2)
                finally:
                    await close_db(eng)

        asyncio.run(_run())

    def test_4_entry_native_stop_loss_and_trailing_stop_replacement_flow(self) -> None:
        """
        Verify full order lifecycle:
        1. Entry market order -> immediate reduceOnly Stop-Market order on exchange.
        2. Closed 4H candle trailing stop ratchet -> cancels old SL order & places new reduceOnly SL order.
        """

        async def _run() -> None:
            with tempfile.TemporaryDirectory() as tmpdir:
                db_file = (Path(tmpdir) / "phase4_trail.db").as_posix()
                eng = build_async_engine(f"sqlite+aiosqlite:///{db_file}")
                await init_db(eng)
                sf = async_sessionmaker(bind=eng, class_=AsyncSession, expire_on_commit=False)

                try:
                    mock_ex = _make_mock_exchange()
                    broker = LiveBroker(
                        session_factory=sf,
                        broker_mode="testnet",
                        max_position_usdt=2_000.0,
                        exchange=mock_ex,
                    )
                    await broker.initialize()

                    # 1. Place entry order (0.01567 BTC -> formatted to 0.016 BTC; SL 48000.56 -> 48000.6)
                    order = await broker.place_order(
                        Signal(
                            symbol="BTC/USDT",
                            action="BUY",
                            entry_price=50_000.12,
                            stop_loss=48_000.56,
                            trailing_stop_mult=2.5,
                            reason="V4-EMA100 Long Entry",
                            timestamp=1_700_000_000_000,
                        ),
                        size=0.01567,
                    )
                    self.assertEqual(order.status, "FILLED")
                    self.assertAlmostEqual(order.size, 0.016, places=6)
                    self.assertEqual(mock_ex.create_order.call_count, 2)

                    # Inspect Call 1 (Market Entry) & Call 2 (Native reduceOnly Stop-Market)
                    entry_call = mock_ex.create_order.call_args_list[0]
                    sl_call = mock_ex.create_order.call_args_list[1]

                    self.assertEqual(entry_call.args, ("BTC/USDT:USDT", "market", "buy", 0.016))
                    self.assertEqual(sl_call.args[:5], ("BTC/USDT:USDT", "market", "sell", 0.016, None))
                    self.assertEqual(
                        sl_call.args[5],
                        {"stopLossPrice": 48_000.6, "reduceOnly": True},
                    )
                    initial_sl_order_id = broker._sl_order_ids.get("BTC/USDT")
                    self.assertEqual(initial_sl_order_id, "SL-ORD-002")

                    # 2. Closed 4H candle pushes high to 54,000 with ATR=1,000 -> new SL = 54,000 - 2,500 = 51,500.0
                    update_res = await broker.update_trailing_stop_on_closed_candle(
                        Candle(
                            symbol="BTC/USDT",
                            timestamp=1_700_014_400_000,
                            open=50_200.0,
                            high=54_000.0,
                            low=50_100.0,
                            close=53_600.0,
                            volume=250.0,
                            is_closed=True,
                        ),
                        curr_atr=1_000.0,
                    )
                    self.assertIsNotNone(update_res)
                    pos, old_sl, new_sl = update_res  # type: ignore[misc]
                    self.assertAlmostEqual(old_sl, 48_000.6, places=4)
                    self.assertAlmostEqual(new_sl, 51_500.0, places=4)

                    # Verify old SL order was cancelled and new reduceOnly SL order was placed
                    mock_ex.cancel_order.assert_awaited_once_with("SL-ORD-002", "BTC/USDT:USDT")
                    self.assertEqual(mock_ex.create_order.call_count, 3)
                    new_sl_call = mock_ex.create_order.call_args_list[2]
                    self.assertEqual(
                        new_sl_call.args,
                        (
                            "BTC/USDT:USDT",
                            "market",
                            "sell",
                            0.016,
                            None,
                            {"stopLossPrice": 51_500.0, "reduceOnly": True},
                        ),
                    )
                    self.assertEqual(broker._sl_order_ids.get("BTC/USDT"), "SL-ORD-003")

                    # Verify SQLite persisted updated current_sl
                    async with sf() as session:
                        db_trade = (
                            await session.execute(select(TradeORM).where(TradeORM.id == pos.db_trade_id))
                        ).scalar_one()
                        self.assertAlmostEqual(float(db_trade.current_sl or 0.0), 51_500.0, places=4)
                finally:
                    await close_db(eng)

        asyncio.run(_run())

    def test_5_startup_reconciliation_and_kill_switch_close_all(self) -> None:
        """
        Verify Startup Reconciliation (`fetch_positions`) syncs exchange positions into SQLite,
        and Kill Switch (`close_all_positions`) cancels all open orders + flattens with reduceOnly market order.
        """

        async def _run() -> None:
            with tempfile.TemporaryDirectory() as tmpdir:
                db_file = (Path(tmpdir) / "phase4_recon.db").as_posix()
                eng = build_async_engine(f"sqlite+aiosqlite:///{db_file}")
                await init_db(eng)
                sf = async_sessionmaker(bind=eng, class_=AsyncSession, expire_on_commit=False)

                try:
                    # Seed a stale OPEN position in SQLite that no longer exists on exchange
                    async with sf() as session:
                        session.add(
                            TradeORM(
                                symbol="ETH/USDT",
                                side="LONG",
                                entry_price=2_500.0,
                                size=0.5,
                                sl=2_400.0,
                                current_sl=2_400.0,
                                opened_at=1_700_000_000_000,
                                status="OPEN",
                            )
                        )
                        await session.commit()

                    mock_ex = _make_mock_exchange()
                    # Exchange holds an active SOL/USDT:USDT LONG position not yet in SQLite
                    mock_ex.fetch_positions = AsyncMock(
                        return_value=[
                            {
                                "symbol": "SOL/USDT:USDT",
                                "side": "long",
                                "contracts": 5.0,
                                "contractSize": 1.0,
                                "entryPrice": 140.0,
                                "markPrice": 145.0,
                                "unrealizedPnl": 25.0,
                                "timestamp": 1_700_005_000_000,
                            }
                        ]
                    )

                    broker = LiveBroker(
                        session_factory=sf,
                        broker_mode="testnet",
                        exchange=mock_ex,
                    )
                    await broker.initialize()

                    # Verify reconciliation results in memory & SQLite
                    open_positions = await broker.get_positions()
                    self.assertEqual(len(open_positions), 1)
                    self.assertEqual(open_positions[0].symbol, "SOL/USDT")
                    self.assertEqual(open_positions[0].side, "LONG")
                    self.assertAlmostEqual(open_positions[0].size, 5.0, places=4)

                    async with sf() as session:
                        eth_row = (
                            await session.execute(select(TradeORM).where(TradeORM.symbol == "ETH/USDT"))
                        ).scalar_one()
                        self.assertEqual(eth_row.status, "CLOSED")
                        self.assertEqual(eth_row.exit_reason, "EXCHANGE_RECONCILED_CLOSE")

                        sol_row = (
                            await session.execute(select(TradeORM).where(TradeORM.symbol == "SOL/USDT"))
                        ).scalar_one()
                        self.assertEqual(sol_row.status, "OPEN")
                        self.assertEqual(sol_row.entry_reason, "EXCHANGE_RECONCILED")

                    # Execute Kill Switch (`close_all_positions`)
                    await broker.close_all_positions()

                    mock_ex.cancel_all_orders.assert_awaited_once_with("SOL/USDT:USDT")
                    mock_ex.create_order.assert_awaited_once_with(
                        "SOL/USDT:USDT",
                        "market",
                        "sell",
                        5.0,
                        None,
                        {"reduceOnly": True},
                    )
                    self.assertEqual(len(await broker.get_positions()), 0)

                    async with sf() as session:
                        sol_closed = (
                            await session.execute(select(TradeORM).where(TradeORM.symbol == "SOL/USDT"))
                        ).scalar_one()
                        self.assertEqual(sol_closed.status, "CLOSED")
                        self.assertEqual(sol_closed.exit_reason, "KILL_SWITCH")
                finally:
                    await close_db(eng)

        asyncio.run(_run())

    def test_6_engine_status_exposes_broker_mode_for_header_badge(self) -> None:
        """TradingEngine.get_status_snapshot() must expose broker_mode for Frontend Top Header."""

        async def _run() -> None:
            with tempfile.TemporaryDirectory() as tmpdir:
                db_file = (Path(tmpdir) / "phase4_engine.db").as_posix()
                eng = build_async_engine(f"sqlite+aiosqlite:///{db_file}")
                await init_db(eng)
                sf = async_sessionmaker(bind=eng, class_=AsyncSession, expire_on_commit=False)

                try:
                    mock_ex = _make_mock_exchange()
                    testnet_broker = LiveBroker(
                        session_factory=sf,
                        broker_mode="testnet",
                        exchange_id="bybit",
                        exchange=mock_ex,
                    )
                    trading_engine = TradingEngine(
                        session_factory=sf,
                        broker=testnet_broker,
                    )
                    await trading_engine.initialize()
                    snap = trading_engine.get_status_snapshot()
                    self.assertEqual(snap["broker_mode"], "testnet")
                    self.assertEqual(snap["exchange_id"], "bybit")
                    self.assertIn("max_position_usdt", snap["config"])
                    await trading_engine.shutdown()
                finally:
                    await close_db(eng)

        asyncio.run(_run())


def run_with_hard_timeout(max_seconds: float = 20.0) -> None:
    """Execute Phase 4 verification suite with a hard watchdog timer so it exits immediately."""
    start = time.perf_counter()

    def _watchdog() -> None:
        print(f"\n[TIMEOUT] test_phase4 exceeded {max_seconds:.0f}s hard limit; forcing exit.", file=sys.stderr)
        os._exit(2)

    timer = threading.Timer(max_seconds, _watchdog)
    timer.daemon = True
    timer.start()
    try:
        suite = unittest.defaultTestLoader.loadTestsFromTestCase(Phase4VerificationTests)
        runner = unittest.TextTestRunner(verbosity=2)
        result = runner.run(suite)
        elapsed = time.perf_counter() - start
        print(f"\nPhase 4 verification finished cleanly in {elapsed:.2f}s.")
        sys.exit(0 if result.wasSuccessful() else 1)
    finally:
        timer.cancel()


if __name__ == "__main__":
    run_with_hard_timeout(20.0)
