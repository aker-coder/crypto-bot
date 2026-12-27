from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.brokers.paper_broker import PaperBroker
from backend.core.data_feed import DataFeed
from backend.core.models import Candle, Signal
from backend.core.notifier import TelegramNotifier
from backend.db.database import build_async_engine, close_db, init_db
from backend.main import app


class Phase2VerificationTests(unittest.TestCase):
    def test_ccxt_10s_timeout_enforced(self) -> None:
        """All CCXT sync and async exchange clients must enforce a 10-second timeout."""
        feed = DataFeed()
        self.assertEqual(feed.exchange.timeout, 10_000)
        async_ex = feed._get_async_exchange()
        self.assertEqual(async_ex.timeout, 10_000)
        asyncio.run(feed.close_async())

    def test_fastapi_inprocess_endpoints_and_engine_lifecycle(self) -> None:
        """
        In-process FastAPI TestClient verification (NO uvicorn server spawned):
        Verifies Paper Engine lifespan startup, /api/status, /api/candles/BTC-USDT,
        DB persistence endpoints, config patch, engine toggle, WebSocket /ws/live, and clean exit.
        """
        t0 = time.perf_counter()

        with TestClient(app) as client:
            # 1. Verify GET /api/status & Paper Engine initialization
            r_status = client.get("/api/status")
            self.assertEqual(r_status.status_code, 200, r_status.text)
            status = r_status.json()
            self.assertEqual(status["engine_state"], "RUNNING")
            self.assertEqual(status["timeframe"], "4h")
            self.assertAlmostEqual(status["config"]["risk_per_trade"], 0.02, places=4)
            self.assertEqual(status["config"]["max_concurrent_positions"], 3)
            self.assertAlmostEqual(status["config"]["max_daily_loss_pct"], 0.06, places=4)
            self.assertGreater(status["total_equity"], 0.0)

            # 2. Verify GET /api/candles/BTC-USDT (4H OHLCV + EMA100 + RSI14 + ADX14 + markers)
            r_candles = client.get("/api/candles/BTC-USDT?limit=120")
            self.assertEqual(r_candles.status_code, 200, r_candles.text)
            c_data = r_candles.json()
            self.assertEqual(c_data["symbol"], "BTC/USDT")
            self.assertEqual(c_data["timeframe"], "4h")
            self.assertEqual(len(c_data["candles"]), 120)
            self.assertIsInstance(c_data["markers"], list)

            closed_bars = [c for c in c_data["candles"] if c["is_closed"]]
            self.assertGreater(len(closed_bars), 0)
            last_closed = closed_bars[-1]
            self.assertIsNotNone(last_closed["ema_100"])
            self.assertIsNotNone(last_closed["rsi_14"])
            self.assertIsNotNone(last_closed["adx_14"])

            # 3. Verify SQLite-backed endpoints & runtime controls
            for path in ("/api/positions", "/api/trades", "/api/equity", "/api/logs"):
                resp = client.get(path)
                self.assertEqual(resp.status_code, 200, f"{path} failed: {resp.text}")

            r_patch = client.patch("/api/config", json={"risk_per_trade": 0.025})
            self.assertEqual(r_patch.status_code, 200)
            self.assertAlmostEqual(r_patch.json()["config"]["risk_per_trade"], 0.025, places=4)
            client.patch("/api/config", json={"risk_per_trade": 0.02})

            r_pause = client.post("/api/engine/toggle", json={"state": "PAUSED"})
            self.assertEqual(r_pause.status_code, 200)
            self.assertEqual(r_pause.json()["engine_state"], "PAUSED")
            r_resume = client.post("/api/engine/toggle", json={"state": "RUNNING"})
            self.assertEqual(r_resume.status_code, 200)
            self.assertEqual(r_resume.json()["engine_state"], "RUNNING")

            # 4. Verify WebSocket /ws/live initial SNAPSHOT & ping/pong
            with client.websocket_connect("/ws/live") as ws:
                snap = ws.receive_json()
                self.assertEqual(snap["type"], "SNAPSHOT")
                self.assertEqual(snap["data"]["status"]["engine_state"], "RUNNING")
                ws.send_text("ping")
                pong = ws.receive_json()
                self.assertEqual(pong["type"], "PONG")

        elapsed = time.perf_counter() - t0
        self.assertLess(elapsed, 30.0, f"In-process API verification exceeded 30s ({elapsed:.2f}s)")

    def test_paper_broker_sqlite_persistence_and_crash_recovery(self) -> None:
        """Verify PaperBroker persists open positions, trailing stops, and balance across restarts."""

        async def _run() -> None:
            with tempfile.TemporaryDirectory() as tmpdir:
                db_file = (Path(tmpdir) / "test_trading.db").as_posix()
                eng = build_async_engine(f"sqlite+aiosqlite:///{db_file}")
                await init_db(eng)
                session_factory = async_sessionmaker(bind=eng, class_=AsyncSession, expire_on_commit=False)

                try:
                    broker1 = PaperBroker(session_factory=session_factory, initial_capital=10_000.0)
                    await broker1.initialize()
                    await broker1.place_order(
                        Signal(
                            symbol="BTC/USDT",
                            action="BUY",
                            entry_price=50_000.0,
                            stop_loss=48_000.0,
                            trailing_stop_mult=2.5,
                            reason="BTC Long",
                            timestamp=1_700_000_000_000,
                        ),
                        size=0.1,
                    )
                    await broker1.update_trailing_stop_on_closed_candle(
                        Candle(
                            symbol="BTC/USDT",
                            timestamp=1_700_014_400_000,
                            open=50_100.0,
                            high=56_000.0,
                            low=50_000.0,
                            close=55_000.0,
                            volume=100.0,
                            is_closed=True,
                        ),
                        curr_atr=1_000.0,
                    )
                    bal_before_restart = await broker1.get_balance()

                    # Simulate crash & restart
                    broker2 = PaperBroker(session_factory=session_factory, initial_capital=10_000.0)
                    await broker2.initialize()
                    self.assertAlmostEqual(await broker2.get_balance(), bal_before_restart, places=6)
                    restored = await broker2.get_positions()
                    self.assertEqual(len(restored), 1)
                    self.assertAlmostEqual(float(restored[0].stop_loss), 53_500.0, places=4)

                    closed = await broker2.check_price_triggers({"BTC/USDT": 53_400.0}, 1_700_020_000_000)
                    self.assertEqual(len(closed), 1)
                    self.assertEqual(closed[0].exit_reason, "TRAILING_STOP")
                finally:
                    await close_db(eng)

        asyncio.run(_run())

    def test_telegram_notifier_console_fallback(self) -> None:
        """Unconfigured TelegramNotifier must degrade gracefully to console without raising."""

        async def _run() -> None:
            notifier = TelegramNotifier(bot_token="", chat_id="")
            self.assertFalse(notifier.is_enabled)
            self.assertFalse(await notifier.send_message("Fallback check"))
            await notifier.close()

        asyncio.run(_run())


def run_with_hard_timeout(max_seconds: float = 28.0) -> None:
    """Execute Phase 2 verification suite with a hard 28s watchdog so it can never hang."""
    start = time.perf_counter()

    def _watchdog() -> None:
        print(f"\n[TIMEOUT] test_phase2 exceeded {max_seconds:.0f}s hard limit; forcing exit.", file=sys.stderr)
        os._exit(2)

    timer = threading.Timer(max_seconds, _watchdog)
    timer.daemon = True
    timer.start()
    try:
        suite = unittest.defaultTestLoader.loadTestsFromTestCase(Phase2VerificationTests)
        runner = unittest.TextTestRunner(verbosity=2)
        result = runner.run(suite)
        elapsed = time.perf_counter() - start
        print(f"\nPhase 2 verification finished cleanly in {elapsed:.2f}s (< 30s limit).")
        sys.exit(0 if result.wasSuccessful() else 1)
    finally:
        timer.cancel()


if __name__ == "__main__":
    run_with_hard_timeout(28.0)
