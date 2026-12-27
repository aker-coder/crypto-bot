from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.engine import TradingEngine, normalize_symbol
from backend.db.database import get_db_session
from backend.db.schemas import EquitySnapshotORM, SystemLogORM, TradeORM

router = APIRouter(prefix="/api", tags=["trading"])


def get_engine(request: Request) -> TradingEngine:
    engine: TradingEngine | None = getattr(request.app.state, "trading_engine", None)
    if engine is None:
        raise HTTPException(status_code=503, detail="TradingEngine is not initialized")
    return engine


class EngineToggleRequest(BaseModel):
    state: Literal["RUNNING", "PAUSED"] | None = Field(
        default=None,
        description="Optional target state; toggles RUNNING <-> PAUSED when omitted",
    )


class ConfigPatchRequest(BaseModel):
    risk_per_trade: float | None = Field(default=None, gt=0.0, le=0.20)
    max_daily_loss_pct: float | None = Field(default=None, gt=0.0, le=0.50)
    max_concurrent_positions: int | None = Field(default=None, ge=1, le=10)
    ema_period: int | None = Field(default=None, ge=10, le=500)
    adx_threshold: float | None = Field(default=None, ge=0.0, le=60.0)
    atr_sl_multiplier: float | None = Field(default=None, ge=0.5, le=10.0)
    atr_trail_multiplier: float | None = Field(default=None, ge=0.5, le=10.0)


@router.get("/status")
async def get_status(engine: TradingEngine = Depends(get_engine)) -> dict[str, Any]:
    """Return engine state, heartbeat, balance, daily PnL, live prices, and active config."""
    return engine.get_status_snapshot()


@router.get("/positions")
async def get_positions(engine: TradingEngine = Depends(get_engine)) -> dict[str, Any]:
    """Return currently open simulated positions with live unrealized PnL."""
    positions = engine.get_serialized_positions()
    return {
        "count": len(positions),
        "positions": positions,
    }


@router.get("/trades")
async def get_trades(
    limit: int = Query(default=100, ge=1, le=1000),
    status: str | None = Query(default=None, description="Filter by OPEN or CLOSED"),
    symbol: str | None = Query(default=None, description="Optional symbol filter, e.g. BTC-USDT"),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    """Return historical and/or open trade records from SQLite."""
    stmt = select(TradeORM).order_by(TradeORM.id.desc()).limit(limit)
    if status:
        stmt = stmt.where(TradeORM.status == status.upper())
    if symbol:
        stmt = stmt.where(TradeORM.symbol == normalize_symbol(symbol))

    rows = (await session.execute(stmt)).scalars().all()
    trades = [
        {
            "id": r.id,
            "symbol": r.symbol,
            "side": r.side,
            "entry_price": r.entry_price,
            "exit_price": r.exit_price,
            "size": r.size,
            "sl": r.sl,
            "current_sl": r.current_sl,
            "take_profit": r.take_profit,
            "trailing_stop_mult": r.trailing_stop_mult,
            "pnl": r.pnl,
            "fee": r.fee,
            "entry_reason": r.entry_reason,
            "exit_reason": r.exit_reason,
            "opened_at": r.opened_at,
            "closed_at": r.closed_at,
            "status": r.status,
        }
        for r in rows
    ]
    return {"count": len(trades), "trades": trades}


@router.get("/equity")
async def get_equity_curve(
    limit: int = Query(default=500, ge=1, le=5000),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    """Return chronological equity snapshots for charting the account equity curve."""
    stmt = select(EquitySnapshotORM).order_by(EquitySnapshotORM.timestamp.desc()).limit(limit)
    rows = list((await session.execute(stmt)).scalars().all())
    rows.reverse()

    snapshots = [
        {
            "id": r.id,
            "timestamp": r.timestamp,
            "time": r.timestamp // 1000,
            "total_equity": r.total_equity,
            "available_balance": r.available_balance,
            "unrealized_pnl": r.unrealized_pnl,
        }
        for r in rows
    ]
    return {"count": len(snapshots), "snapshots": snapshots}


@router.get("/logs")
async def get_system_logs(
    limit: int = Query(default=100, ge=1, le=1000),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    """Return recent system audit logs."""
    stmt = select(SystemLogORM).order_by(SystemLogORM.id.desc()).limit(limit)
    rows = (await session.execute(stmt)).scalars().all()
    logs = [
        {
            "id": r.id,
            "timestamp": r.timestamp,
            "level": r.level,
            "event_type": r.event_type,
            "symbol": r.symbol,
            "message": r.message,
        }
        for r in rows
    ]
    return {"count": len(logs), "logs": logs}


@router.get("/candles/{symbol:path}")
async def get_candles(
    symbol: str,
    limit: int = Query(default=200, ge=20, le=500),
    engine: TradingEngine = Depends(get_engine),
) -> dict[str, Any]:
    """
    Return recent 4H candlesticks + EMA(100) + RSI(14) + ADX(14) + historical trade markers.
    Accepts 'BTC-USDT', 'BTC_USDT', or 'BTC/USDT'.
    """
    try:
        return await engine.get_chart_payload(raw_symbol=symbol, limit=limit)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Failed to load candles for '{symbol}': {exc}") from exc


@router.post("/engine/toggle")
async def toggle_engine(
    body: EngineToggleRequest | None = None,
    engine: TradingEngine = Depends(get_engine),
) -> dict[str, Any]:
    """Start or pause the trading engine (or resume from KILLED state)."""
    target = body.state if body is not None else None
    new_state = await engine.set_state(target)
    return {
        "engine_state": new_state,
        "status": engine.get_status_snapshot(),
    }


@router.post("/engine/kill-switch")
async def activate_kill_switch(engine: TradingEngine = Depends(get_engine)) -> dict[str, Any]:
    """Emergency pause engine and immediately flatten all open positions at market."""
    closed = await engine.trigger_kill_switch()
    return {
        "engine_state": engine.state,
        "flattened_count": len(closed),
        "closed_trades": [t.model_dump() for t in closed],
        "status": engine.get_status_snapshot(),
    }


@router.patch("/config")
async def patch_config(
    patch: ConfigPatchRequest,
    engine: TradingEngine = Depends(get_engine),
) -> dict[str, Any]:
    """Dynamically adjust runtime risk & strategy parameters."""
    updates = patch.model_dump(exclude_none=True)
    updated_cfg = await engine.update_runtime_config(updates)
    return {
        "updated": list(updates.keys()),
        "config": updated_cfg,
    }
