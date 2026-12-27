import json
from pathlib import Path
import re
from typing import Literal
from pydantic import AliasChoices, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent
DATA_DIR = BACKEND_DIR / "data"
DEFAULT_DB_PATH = (DATA_DIR / "trading.db").as_posix()

BrokerMode = Literal["paper", "testnet", "live"]
LIVE_CONFIRM_TOKEN = "YES_REAL_MONEY"


class LiveTradingSafetyError(RuntimeError, ValueError):
    """Raised when BROKER_MODE=live is requested without explicit real-money confirmation."""


def validate_live_trading_interlock(broker_mode: str, live_trading_confirm: str) -> None:
    """
    Dual safety interlock for live real-money execution:
    Refuses startup unless LIVE_TRADING_CONFIRM is strictly set to 'YES_REAL_MONEY'.
    """
    if str(broker_mode).strip().lower() == "live":
        if str(live_trading_confirm).strip() != LIVE_CONFIRM_TOKEN:
            raise LiveTradingSafetyError(
                "LIVE TRADING BLOCKED BY SAFETY INTERLOCK: "
                "BROKER_MODE=live requires LIVE_TRADING_CONFIRM=YES_REAL_MONEY in .env / environment."
            )


class Settings(BaseSettings):
    """Application & trading configuration loaded from environment / .env."""

    model_config = SettingsConfigDict(
        env_file=str(BACKEND_DIR.parent / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Broker Environment & Dual Safety Interlock
    broker_mode: BrokerMode = Field(
        default="paper",
        description="Execution environment: paper | testnet | live",
    )
    live_trading_confirm: str = Field(
        default="",
        description="Must be 'YES_REAL_MONEY' when BROKER_MODE=live",
    )

    # Exchange Credentials & Hard Position Cap
    exchange_id: str = Field(default="binance", description="CCXT exchange ID (e.g. binance, bybit)")
    api_key: str = Field(default="", description="Exchange API key for testnet/live trading")
    api_secret: str = Field(default="", description="Exchange API secret for testnet/live trading")
    max_position_usdt: float = Field(
        default=1_000.0,
        gt=0.0,
        description="Hard notional cap (USDT) per single position opening",
    )

    # Market defaults
    default_symbol: str = Field(default="BTC/USDT", description="Primary trading pair")
    default_symbols: list[str] = Field(
        default=["BTC/USDT", "ETH/USDT", "SOL/USDT", "BNB/USDT"],
        description="Target multi-symbol portfolio universe",
    )
    default_timeframe: str = Field(default="4h", description="Default OHLCV timeframe")

    # Official Strategy Baseline (V4-EMA100: EMA 100 + RSI 14 + ADX 14 + ATR 14 Trailing Stop)
    ema_period: int = Field(default=100)
    rsi_period: int = Field(default=14)
    atr_period: int = Field(default=14)
    adx_period: int = Field(default=14)
    adx_threshold: float = Field(default=20.0)
    rsi_long_threshold: float = Field(default=40.0)
    rsi_short_threshold: float = Field(default=60.0)
    atr_sl_multiplier: float = Field(default=2.0)
    atr_trail_multiplier: float = Field(default=2.5)

    # Risk & Portfolio defaults (Phase 2 finalized baseline: 2.0% risk/trade, max 3 positions, 6.0% daily breaker)
    initial_capital: float = Field(default=10_000.0)
    risk_per_trade: float = Field(default=0.02, description="2.0% equity risk per trade")
    max_daily_loss_pct: float = Field(default=0.06, description="6.0% daily max loss circuit breaker")
    max_concurrent_positions: int = Field(
        default=3,
        description="Maximum simultaneous open positions across the portfolio",
    )
    taker_fee_rate: float = Field(default=0.0006, description="0.06% taker fee per side")
    slippage_rate: float = Field(default=0.0005, description="0.05% slippage per side")

    # Storage & Database (SQLite MVP; swap to mysql+aiomysql://... for MySQL migration)
    data_dir: Path = Field(default=DATA_DIR)
    database_url: str = Field(
        default="",
        description="Async SQLAlchemy database URL (defaults to sqlite+aiosqlite:///<DATA_DIR>/trading.db)",
    )

    # Engine runtime settings
    auto_start_engine: bool = Field(default=True)
    ticker_poll_interval_sec: float = Field(default=10.0)
    equity_snapshot_interval_sec: float = Field(default=60.0)
    candle_warmup_limit: int = Field(default=250)

    # Telegram Notification settings (gracefully falls back to console logging if unset)
    telegram_bot_token: str = Field(default="")
    telegram_chat_id: str = Field(default="")

    # FastAPI Server & CORS
    api_host: str = Field(default="0.0.0.0")
    api_port: int = Field(default=8000)
    allowed_origins: str = Field(
        default="*",
        validation_alias=AliasChoices("ALLOWED_ORIGINS", "CORS_ORIGINS", "allowed_origins", "cors_origins"),
        description="Comma-separated allowed CORS origins (e.g. https://my-app.vercel.app,http://localhost:5173) or *",
    )

    @field_validator("allowed_origins", mode="before")
    @classmethod
    def _normalize_allowed_origins(cls, val: object) -> str:
        if isinstance(val, (list, tuple, set)):
            return ",".join(str(item).strip() for item in val if str(item).strip())
        if val is None:
            return "*"
        return str(val).strip() or "*"

    def _parsed_origin_entries(self) -> list[str]:
        raw = (self.allowed_origins or "*").strip()
        if not raw or raw == "*":
            return ["*"]
        if raw.startswith("[") and raw.endswith("]"):
            try:
                loaded = json.loads(raw)
                if isinstance(loaded, list):
                    entries = [str(item).strip().rstrip("/") for item in loaded if str(item).strip()]
                    return entries or ["*"]
            except json.JSONDecodeError:
                pass
        entries = [
            item.strip() if item.strip() == "*" else item.strip().rstrip("/")
            for item in raw.split(",")
            if item.strip()
        ]
        return entries or ["*"]

    @property
    def cors_origins(self) -> list[str]:
        """Exact origin list for FastAPI CORSMiddleware (supports ALLOWED_ORIGINS in .env)."""
        entries = self._parsed_origin_entries()
        if "*" in entries:
            return ["*"]
        return [entry for entry in entries if "*" not in entry]

    @property
    def cors_origin_regex(self) -> str | None:
        """Optional regex for wildcard subdomain entries such as https://*.vercel.app."""
        entries = self._parsed_origin_entries()
        if "*" in entries:
            return None
        wildcards = [entry for entry in entries if "*" in entry]
        if not wildcards:
            return None
        patterns = [re.escape(w).replace(r"\*", r"[a-zA-Z0-9-]+") for w in wildcards]
        return f"^({'|'.join(patterns)})$"

    @field_validator("broker_mode", mode="before")
    @classmethod
    def _normalize_broker_mode(cls, val: object) -> object:
        if isinstance(val, str):
            return val.strip().lower()
        return val

    @field_validator("exchange_id", mode="before")
    @classmethod
    def _normalize_exchange_id(cls, val: object) -> object:
        if isinstance(val, str):
            return val.strip().lower()
        return val

    @model_validator(mode="after")
    def _enforce_live_safety_interlock(self) -> "Settings":
        if not self.database_url.strip():
            db_path = (Path(self.data_dir).resolve() / "trading.db").as_posix()
            self.database_url = f"sqlite+aiosqlite:///{db_path}"
        validate_live_trading_interlock(self.broker_mode, self.live_trading_confirm)
        return self


settings = Settings()
