# Project Specification: Custom Crypto Automated Trading System

## 1. Project Overview & Core Principles
Build a modular, extensible cryptocurrency automated trading system with a responsive web dashboard (Desktop + Mobile PWA).

**Strict Architectural Principles:**
1. **Strategy Parity**: The exact same strategy class (`BaseStrategy`) MUST run unmodified across `BacktestBroker`, `PaperBroker`, and `LiveBroker`.
2. **Zero Look-ahead Bias**: Signals must ONLY be evaluated on closed candles (`df.iloc[-2]` or confirmed closed bar), never on an unclosed forming candle.
3. **Safety First**: Include hard-coded risk limits (max risk per trade, daily max drawdown circuit breaker) and a global Kill Switch before any live execution is possible.
4. **Decoupled & Extensible**: Adding a new strategy or switching exchanges/databases must not require rewriting the core engine or UI.

---

## 2. Tech Stack
- **Backend / Trading Engine**: Python 3.11+, FastAPI, Asyncio, `ccxt` (exchange API), `pandas`, `numpy`, SQLAlchemy 2.0 (async)
- **Database**: SQLite for MVP (`sqlite+aiosqlite`), designed via SQLAlchemy ORM for zero-friction migration to MySQL later.
- **Frontend**: React 18+, Vite, TypeScript, Tailwind CSS, `shadcn/ui`, `lightweight-charts` (TradingView), `vite-plugin-pwa`
- **Real-time Comms**: FastAPI WebSocket (push live price, positions, PnL, and engine logs to frontend)
- **Notifications**: Telegram Bot API (async alerts for trades, errors, and kill-switch triggers)

---

## 3. Target Directory Structure
```text
crypto-bot/
├── backend/
│   ├── main.py                  # FastAPI entrypoint + Engine lifecycle manager
│   ├── config.py                # Pydantic Settings (.env loader)
│   ├── core/
│   │   ├── models.py            # Shared Pydantic/Dataclass schemas (Candle, Signal, Order, Position)
│   │   ├── data_feed.py         # Historical OHLCV fetcher & live stream (ccxt)
│   │   ├── risk_manager.py      # Position sizing, max daily loss circuit breaker
│   │   └── engine.py            # Main event loop: Data -> Strategy -> Risk -> Broker
│   ├── strategies/
│   │   ├── base.py              # Abstract BaseStrategy
│   │   └── ema_rsi_atr.py       # V1 Strategy implementation
│   ├── brokers/
│   │   ├── base.py              # Abstract BaseBroker
│   │   ├── backtest_broker.py   # Simulated matching engine (with fees & slippage)
│   │   ├── paper_broker.py      # Live market data, virtual balance & DB logging
│   │   └── live_broker.py       # Real exchange execution via ccxt (Phase 4)
│   ├── db/
│   │   ├── database.py          # Async SQLAlchemy engine & session
│   │   └── schemas.py           # ORM tables: trades, equity_snapshots, system_logs
│   └── api/
│       ├── routes.py            # REST endpoints (status, trades, params, kill-switch)
│       └── ws.py                # WebSocket broadcaster
├── frontend/
│   ├── src/
│   │   ├── components/
│   │   │   ├── ChartPanel.tsx   # lightweight-charts (Candles + EMA + Buy/Sell markers + RSI)
│   │   │   ├── KillSwitch.tsx   # Emergency stop & flatten positions button
│   │   │   └── ...
│   │   ├── pages/               # Overview, Chart, Positions/History, Strategy Controls
│   │   └── hooks/useWebSocket.ts
└── SPEC.md

## 4. Core Interface Contracts (Backend)
All strategies and brokers must adhere to these contracts:

Signal (Dataclass / Pydantic):

action: "BUY" | "SELL" | "HOLD"

entry_price: float

stop_loss: float | None

take_profit: float | None

reason: str (e.g., "EMA200 bullish + RSI crossed above 40")

timestamp: int

BaseStrategy (ABC):

calculate_indicators(df: pd.DataFrame) -> pd.DataFrame

generate_signal(df: pd.DataFrame) -> Signal

BaseBroker (ABC):

async get_balance() -> float

async get_positions() -> list[Position]

async place_order(signal: Signal, size: float) -> Order

async close_all_positions() -> None (used by Kill Switch)

## 5. V1 Strategy Specification (ema_rsi_atr.py)
Default Market: BTC/USDT or ETH/USDT, Timeframe: 1h (configurable).

Indicators:

Trend: EMA(200)

Momentum: RSI(14)

Volatility: ATR(14)

Entry Rules (Evaluate on Candle Close):

LONG: Close > EMA_200 AND RSI_14 crosses above 40 (prev_rsi <= 40 and curr_rsi > 40).

SHORT: Close < EMA_200 AND RSI_14 crosses below 60 (prev_rsi >= 60 and curr_rsi < 60).

Exit / Risk Rules (Attached on Entry):

LONG: SL = entry - 2 * ATR_14, TP = entry + 3 * ATR_14

SHORT: SL = entry + 2 * ATR_14, TP = entry - 3 * ATR_14

Risk Management (risk_manager.py):

Risk per trade: 1% of current equity (position_size = (equity * 0.01) / abs(entry - sl)).

Daily max loss circuit breaker: 3% (halts new entries for the rest of the UTC day).

Backtest costs: 0.06% taker fee + 0.05% slippage per side.

## 6. UI/UX Requirements (Frontend)
Theme: High-contrast Dark Mode (shadcn/ui slate/zinc palette).

Typography: Apply tabular-nums to ALL prices, PnL, balances, and percentages to prevent layout jitter on live updates.

Global Header:

Live Engine Heartbeat indicator (Green = Running / Red = Disconnected).

Prominent Kill Switch button with confirmation modal (pauses engine + closes all open positions).

Desktop Layout: Multi-column dashboard. Left/Main: lightweight-charts with EMA 200 overlay, Buy/Sell markers, and RSI sub-pane. Right: Live positions, PnL cards, strategy toggle, and scrolling log console.

Mobile Layout (RWD + PWA):

Bottom navigation bar with 4 tabs: Overview (Daily PnL, Equity curve, Master toggle), Chart (Full-screen touch-friendly K-line), Trades (Card-based list instead of wide tables), Control (Parameters & Kill Switch).

## 7. Phased Execution Plan (Agent Instructions)
IMPORTANT: Execute ONE phase at a time. Do not proceed to the next phase until the current phase is verified and approved by the user.

- Phase 1: Core Strategy & Backtest CLI

    -Initialize backend/ structure and requirements.txt.

    -Implement data_feed.py (fetch 1–2 years of historical 1h BTC/USDT data via ccxt and cache locally as CSV/Parquet).

    -Implement BaseStrategy, ema_rsi_atr.py, risk_manager.py, and backtest_broker.py.

    -Add a CLI script run_backtest.py that outputs: Total Return, Win Rate, Profit Factor, Max Drawdown, Total Trades, and a sample trade log.

- Phase 2: Paper Trading Engine, DB & FastAPI

Implement SQLite ORM models, paper_broker.py, engine.py (async loop with auto-reconnect), Telegram notifier, and FastAPI REST + WebSocket endpoints.

- Phase 3: Responsive Web Dashboard (MVP)

Scaffold frontend/ with Vite + React + TypeScript + Tailwind + shadcn/ui + lightweight-charts + PWA.

Connect to backend REST & WebSocket APIs. Verify both Desktop and Mobile viewports.

- Phase 4: Live Broker & Extensions

Implement live_broker.py (starting with Exchange Testnet support) and multi-symbol support.