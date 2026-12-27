from __future__ import annotations

import logging
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncGenerator

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select
import uvicorn

from backend.api.routes import router as api_router
from backend.api.ws import ws_broadcaster
from backend.config import settings, validate_live_trading_interlock
from backend.core.engine import TradingEngine
from backend.db.database import AsyncSessionLocal, close_db, init_db
from backend.db.schemas import SystemLogORM

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Enforce live safety interlock, initialize ORM tables, reconcile broker state, and run Engine."""
    validate_live_trading_interlock(settings.broker_mode, settings.live_trading_confirm)
    await init_db()
    trading_engine = TradingEngine(
        session_factory=AsyncSessionLocal,
        broadcaster=ws_broadcaster,
    )
    await trading_engine.initialize()
    app.state.trading_engine = trading_engine
    trading_engine.start()
    logger.info("FastAPI & 24/7 Trading Engine started [mode=%s].", trading_engine.broker_mode.upper())
    logger.info(
        ">>> Open dashboard in browser: http://127.0.0.1:%d  (do NOT use 0.0.0.0) <<<",
        settings.api_port,
    )
    try:
        yield
    finally:
        logger.info("Shutting down TradingEngine and database pool...")
        await trading_engine.shutdown()
        await close_db()


app = FastAPI(
    title="Crypto Automated Trading System API",
    version="2.0.0",
    description="Phase 2 Paper Trading Engine, SQLite Persistence & Real-Time WebSocket Backend",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_origin_regex=settings.cors_origin_regex,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(api_router)

FRONTEND_DIST = PROJECT_ROOT / "frontend" / "dist"
if (FRONTEND_DIST / "assets").is_dir():
    app.mount("/assets", StaticFiles(directory=str(FRONTEND_DIST / "assets")), name="frontend-assets")


@app.websocket("/ws/live")
async def websocket_live_endpoint(websocket: WebSocket) -> None:
    """Push real-time prices, positions, unrealized PnL, heartbeat, and logs to frontend clients."""
    await ws_broadcaster.connect(websocket)
    trading_engine: TradingEngine | None = getattr(app.state, "trading_engine", None)
    try:
        if trading_engine is not None:
            async with AsyncSessionLocal() as session:
                log_rows = (
                    await session.execute(
                        select(SystemLogORM).order_by(SystemLogORM.id.desc()).limit(30)
                    )
                ).scalars().all()
            recent_logs = [
                {
                    "id": r.id,
                    "timestamp": r.timestamp,
                    "level": r.level,
                    "event_type": r.event_type,
                    "symbol": r.symbol,
                    "message": r.message,
                }
                for r in reversed(log_rows)
            ]
            await ws_broadcaster.send_personal(
                websocket,
                {
                    "type": "SNAPSHOT",
                    "data": {
                        "status": trading_engine.get_status_snapshot(),
                        "positions": trading_engine.get_serialized_positions(),
                        "logs": recent_logs,
                    },
                },
            )

        while True:
            msg = await websocket.receive_text()
            if msg.strip().lower() == "ping":
                await ws_broadcaster.send_personal(websocket, {"type": "PONG"})
    except WebSocketDisconnect:
        ws_broadcaster.disconnect(websocket)
    except Exception:
        ws_broadcaster.disconnect(websocket)


@app.get("/{full_path:path}", include_in_schema=False)
async def serve_spa_or_root_info(full_path: str):
    """
    Serve the built React/PWA dashboard directly from FastAPI when `frontend/dist` exists,
    so opening http://127.0.0.1:8000/ works out-of-the-box without 404.
    """
    if full_path.startswith("api/"):
        raise HTTPException(status_code=404, detail="API endpoint not found")

    index_file = FRONTEND_DIST / "index.html"
    if index_file.is_file():
        if full_path:
            candidate = (FRONTEND_DIST / full_path).resolve()
            if str(candidate).startswith(str(FRONTEND_DIST.resolve())) and candidate.is_file():
                return FileResponse(str(candidate))
        return FileResponse(str(index_file))

    return {
        "service": "Crypto Automated Trading System API",
        "docs": "/docs",
        "status_endpoint": "/api/status",
        "frontend_dev_url": "http://localhost:5173",
    }


if __name__ == "__main__":
    uvicorn.run(
        "backend.main:app",
        host=settings.api_host,
        port=settings.api_port,
        reload=False,
    )
