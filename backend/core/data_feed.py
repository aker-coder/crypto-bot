from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from typing import Literal

import ccxt
import ccxt.async_support as ccxt_async
import pandas as pd

from backend.config import settings

logger = logging.getLogger(__name__)

OHLCV_COLUMNS = ["timestamp", "open", "high", "low", "close", "volume"]


def timeframe_to_ms(timeframe: str, exchange: ccxt.Exchange | None = None) -> int:
    """Convert a CCXT timeframe string (e.g. '1h', '4h') to milliseconds."""
    if exchange is not None:
        return int(exchange.parse_timeframe(timeframe) * 1000)
    return int(ccxt.Exchange.parse_timeframe(timeframe) * 1000)


class DataFeed:
    """Historical and live OHLCV market data fetcher via CCXT with local CSV/Parquet cache."""

    CCXT_TIMEOUT_MS = 10_000
    ASYNC_TIMEOUT_SEC = 10.0

    def __init__(
        self,
        exchange_id: str = settings.exchange_id,
        data_dir: Path | str = settings.data_dir,
    ) -> None:
        self.exchange_id = exchange_id.lower()
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)

        if not hasattr(ccxt, self.exchange_id):
            raise ValueError(f"Unsupported CCXT exchange: '{self.exchange_id}'")

        exchange_cls = getattr(ccxt, self.exchange_id)
        self.exchange: ccxt.Exchange = exchange_cls(
            {"enableRateLimit": True, "timeout": self.CCXT_TIMEOUT_MS}
        )
        self._async_exchange: ccxt_async.Exchange | None = None
        self._markets_lock = asyncio.Lock()

    def _get_async_exchange(self) -> ccxt_async.Exchange:
        if self._async_exchange is None:
            async_cls = getattr(ccxt_async, self.exchange_id)
            self._async_exchange = async_cls(
                {"enableRateLimit": True, "timeout": self.CCXT_TIMEOUT_MS}
            )
        return self._async_exchange

    async def _ensure_async_markets(self) -> ccxt_async.Exchange:
        ex = self._get_async_exchange()
        if not getattr(ex, "markets", None):
            async with self._markets_lock:
                if not getattr(ex, "markets", None):
                    await asyncio.wait_for(ex.load_markets(), timeout=self.ASYNC_TIMEOUT_SEC)
        return ex

    async def close_async(self) -> None:
        """Close underlying aiohttp session of the async CCXT exchange."""
        if self._async_exchange is not None:
            try:
                await self._async_exchange.close()
            finally:
                self._async_exchange = None

    def _get_server_time_ms(self) -> int:
        """Fetch authoritative exchange server time in ms, falling back to local UTC clock."""
        try:
            server_time = self.exchange.fetch_time()
            if server_time is not None:
                return int(server_time)
        except Exception as exc:
            logger.debug("fetch_time() unavailable on %s (%s); using local clock.", self.exchange_id, exc)
        return int(time.time() * 1000)

    def _build_cache_path(
        self,
        symbol: str,
        timeframe: str,
        days: int,
        cache_format: Literal["parquet", "csv"],
    ) -> Path:
        safe_symbol = symbol.replace("/", "_").replace(":", "_")
        ext = "parquet" if cache_format == "parquet" else "csv"
        filename = f"{self.exchange_id}_{safe_symbol}_{timeframe}_{days}d.{ext}"
        return self.data_dir / filename

    def save_cache(
        self,
        df: pd.DataFrame,
        cache_path: Path,
        cache_format: Literal["parquet", "csv"] = "parquet",
    ) -> Path:
        """Persist OHLCV DataFrame to local Parquet or CSV file."""
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        if cache_format == "parquet":
            df.to_parquet(cache_path, index=False)
        else:
            df.to_csv(cache_path, index=False)
        return cache_path

    def load_cache(
        self,
        cache_path: Path,
        symbol: str,
        cache_format: Literal["parquet", "csv"] = "parquet",
    ) -> pd.DataFrame:
        """Load cached OHLCV DataFrame from local Parquet or CSV file."""
        if cache_format == "parquet":
            df = pd.read_parquet(cache_path)
        else:
            df = pd.read_csv(cache_path)
        return self._normalize_df(df, symbol=symbol)

    @staticmethod
    def _normalize_df(df: pd.DataFrame, symbol: str | None = None) -> pd.DataFrame:
        """Ensure consistent column types, symbol column, ascending order, and deduplication."""
        df = df.copy()
        if symbol is not None:
            df["symbol"] = symbol
        elif "symbol" not in df.columns:
            df["symbol"] = settings.default_symbol

        df["timestamp"] = df["timestamp"].astype("int64")
        for col in ["open", "high", "low", "close", "volume"]:
            df[col] = df[col].astype("float64")
        if "is_closed" not in df.columns:
            df["is_closed"] = True
        else:
            df["is_closed"] = df["is_closed"].astype(bool)

        df = (
            df.drop_duplicates(subset=["timestamp"], keep="last")
            .sort_values("timestamp", ascending=True)
            .reset_index(drop=True)
        )
        return df

    def fetch_historical_ohlcv(
        self,
        symbol: str = settings.default_symbol,
        timeframe: str = settings.default_timeframe,
        days: int = 730,
        cache_format: Literal["parquet", "csv"] = "parquet",
        use_cache: bool = True,
        force_refresh: bool = False,
        batch_limit: int = 1000,
    ) -> pd.DataFrame:
        """
        Fetch historical closed OHLCV candles for `days` (default 730 = 2 years)
        and cache locally as Parquet/CSV.
        """
        cache_path = self._build_cache_path(symbol, timeframe, days, cache_format)

        if use_cache and not force_refresh and cache_path.exists():
            logger.info("Loading cached OHLCV data from %s", cache_path)
            return self.load_cache(cache_path, symbol=symbol, cache_format=cache_format)

        tf_ms = timeframe_to_ms(timeframe, self.exchange)
        server_now_ms = self._get_server_time_ms()
        since_ms = server_now_ms - int(days * 86_400 * 1000)

        logger.info(
            "Fetching %d days of %s (%s) from %s...",
            days,
            symbol,
            timeframe,
            self.exchange_id,
        )

        all_rows: list[list[float | int]] = []
        cursor_ms = since_ms

        while cursor_ms < server_now_ms:
            batch = self.exchange.fetch_ohlcv(
                symbol=symbol,
                timeframe=timeframe,
                since=cursor_ms,
                limit=batch_limit,
            )
            if not batch:
                break

            all_rows.extend(batch)
            last_ts = int(batch[-1][0])

            if last_ts < cursor_ms:
                break
            next_cursor = last_ts + tf_ms
            if next_cursor <= cursor_ms:
                break
            cursor_ms = next_cursor

            if len(batch) < batch_limit and last_ts + tf_ms >= server_now_ms:
                break

        if not all_rows:
            raise RuntimeError(
                f"No OHLCV candles returned from {self.exchange_id} for {symbol} ({timeframe})."
            )

        df = pd.DataFrame(all_rows, columns=OHLCV_COLUMNS)

        cutoff_ms = self._get_server_time_ms()
        df = df[df["timestamp"] + tf_ms <= cutoff_ms].copy()
        df["is_closed"] = True
        df = self._normalize_df(df, symbol=symbol)

        if use_cache:
            self.save_cache(df, cache_path, cache_format=cache_format)
            if cache_format == "parquet":
                csv_companion = cache_path.with_suffix(".csv")
                self.save_cache(df, csv_companion, cache_format="csv")
            logger.info("Cached %d closed candles to %s", len(df), cache_path)

        return df

    def fetch_multi_historical_ohlcv(
        self,
        symbols: list[str] | None = None,
        timeframe: str = settings.default_timeframe,
        days: int = 730,
        cache_format: Literal["parquet", "csv"] = "parquet",
        use_cache: bool = True,
        force_refresh: bool = False,
        align_timestamps: bool = True,
    ) -> dict[str, pd.DataFrame]:
        """
        Fetch and locally cache historical closed OHLCV candles for multiple symbols.
        - Gracefully skips any symbol with missing/unavailable data.
        - Aligns all valid symbols to their common overlapping timestamp window so
          portfolio simulation steps through a synchronized timeline.
        """
        target_symbols = symbols if symbols is not None else list(settings.default_symbols)
        datasets: dict[str, pd.DataFrame] = {}

        for sym in target_symbols:
            try:
                df = self.fetch_historical_ohlcv(
                    symbol=sym,
                    timeframe=timeframe,
                    days=days,
                    cache_format=cache_format,
                    use_cache=use_cache,
                    force_refresh=force_refresh,
                )
                if df.empty:
                    logger.warning("Skipping %s (%s): empty OHLCV dataset.", sym, timeframe)
                    continue
                datasets[sym] = df
            except Exception as exc:
                logger.warning("Skipping %s (%s): failed to fetch data (%s).", sym, timeframe, exc)

        if align_timestamps and len(datasets) > 1:
            common_start = max(int(df["timestamp"].min()) for df in datasets.values())
            common_end = min(int(df["timestamp"].max()) for df in datasets.values())
            aligned: dict[str, pd.DataFrame] = {}
            for sym, df in datasets.items():
                trimmed = df[(df["timestamp"] >= common_start) & (df["timestamp"] <= common_end)].reset_index(
                    drop=True
                )
                if trimmed.empty:
                    logger.warning("Skipping %s (%s): no overlapping candles after alignment.", sym, timeframe)
                    continue
                aligned[sym] = trimmed
            return aligned

        return datasets

    def fetch_latest_ohlcv(
        self,
        symbol: str = settings.default_symbol,
        timeframe: str = settings.default_timeframe,
        limit: int = 300,
    ) -> pd.DataFrame:
        """
        Fetch recent candles for live/paper evaluation, explicitly tagging `is_closed`
        so forming candles (`is_closed == False`) are never evaluated for signals.
        """
        tf_ms = timeframe_to_ms(timeframe, self.exchange)
        raw = self.exchange.fetch_ohlcv(symbol=symbol, timeframe=timeframe, limit=limit)
        if not raw:
            raise RuntimeError(f"Empty OHLCV response for {symbol} ({timeframe})")

        server_now_ms = self._get_server_time_ms()
        df = pd.DataFrame(raw, columns=OHLCV_COLUMNS)
        df["is_closed"] = (df["timestamp"] + tf_ms) <= server_now_ms
        return self._normalize_df(df, symbol=symbol)

    async def _get_server_time_async_ms(self) -> int:
        ex = self._get_async_exchange()
        try:
            server_time = await asyncio.wait_for(ex.fetch_time(), timeout=self.ASYNC_TIMEOUT_SEC)
            if server_time is not None:
                return int(server_time)
        except Exception as exc:
            logger.debug("Async fetch_time() unavailable (%s); using local clock.", exc)
        return int(time.time() * 1000)

    async def fetch_tickers_async(self, symbols: list[str]) -> dict[str, float]:
        """
        Non-blocking live ticker fetch for multiple symbols (strictly bounded by 10s timeout).
        Uses batch `fetch_tickers` when supported, falling back to per-symbol `fetch_ticker`.
        """
        ex = await self._ensure_async_markets()
        prices: dict[str, float] = {}
        try:
            tickers = await asyncio.wait_for(
                ex.fetch_tickers(symbols),
                timeout=self.ASYNC_TIMEOUT_SEC,
            )
            for sym in symbols:
                t = tickers.get(sym)
                if t:
                    px = t.get("last") or t.get("close") or t.get("bid")
                    if px is not None and float(px) > 0:
                        prices[sym] = float(px)
        except Exception:
            for sym in symbols:
                t = await asyncio.wait_for(
                    ex.fetch_ticker(sym),
                    timeout=self.ASYNC_TIMEOUT_SEC,
                )
                px = t.get("last") or t.get("close") or t.get("bid")
                if px is not None and float(px) > 0:
                    prices[sym] = float(px)
        return prices

    async def fetch_latest_ohlcv_async(
        self,
        symbol: str = settings.default_symbol,
        timeframe: str = settings.default_timeframe,
        limit: int = 250,
    ) -> pd.DataFrame:
        """
        Non-blocking OHLCV fetch (strictly bounded by 10s timeout) tagging `is_closed`
        against exchange server time.
        """
        ex = await self._ensure_async_markets()
        tf_ms = timeframe_to_ms(timeframe, self.exchange)
        raw = await asyncio.wait_for(
            ex.fetch_ohlcv(symbol=symbol, timeframe=timeframe, limit=limit),
            timeout=self.ASYNC_TIMEOUT_SEC,
        )
        if not raw:
            raise RuntimeError(f"Empty async OHLCV response for {symbol} ({timeframe})")

        server_now_ms = await self._get_server_time_async_ms()
        df = pd.DataFrame(raw, columns=OHLCV_COLUMNS)
        df["is_closed"] = (df["timestamp"] + tf_ms) <= server_now_ms
        return self._normalize_df(df, symbol=symbol)
