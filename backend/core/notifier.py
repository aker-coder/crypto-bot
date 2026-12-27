from __future__ import annotations

import logging
import httpx

from backend.config import settings
from backend.core.models import ClosedTrade, Order, Position

logger = logging.getLogger(__name__)


class TelegramNotifier:
    """
    Async Telegram Bot alert dispatcher.
    Automatically degrades to console logging without errors when credentials are unset.
    """

    def __init__(
        self,
        bot_token: str = settings.telegram_bot_token,
        chat_id: str = settings.telegram_chat_id,
    ) -> None:
        self.bot_token = (bot_token or "").strip()
        self.chat_id = (chat_id or "").strip()
        self._client: httpx.AsyncClient | None = None

    @property
    def is_enabled(self) -> bool:
        return bool(self.bot_token and self.chat_id)

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(timeout=10.0)
        return self._client

    async def close(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()

    async def send_message(self, text: str) -> bool:
        """Send an async Telegram alert, or log cleanly to console if unconfigured."""
        if not self.is_enabled:
            logger.info("[Telegram Console Fallback] %s", text.replace("\n", " | "))
            return False

        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        payload = {
            "chat_id": self.chat_id,
            "text": text,
            "disable_web_page_preview": True,
        }
        try:
            client = await self._get_client()
            resp = await client.post(url, json=payload)
            resp.raise_for_status()
            return True
        except Exception as exc:
            logger.warning("Telegram notification delivery failed (non-fatal): %s", exc)
            return False

    async def notify_trade_open(self, order: Order, position: Position) -> None:
        sl_str = f"{position.stop_loss:.4f}" if position.stop_loss is not None else "N/A"
        msg = (
            f"[PAPER OPEN] {position.side} {position.symbol}\n"
            f"Fill Price: {order.filled_price:.4f} | Size: {order.size:.6f}\n"
            f"Initial SL: {sl_str} (Trail: {position.trailing_stop_mult or 'Off'}x ATR)\n"
            f"Reason: {position.reason}"
        )
        await self.send_message(msg)

    async def notify_trade_close(self, trade: ClosedTrade) -> None:
        tag = "WIN" if trade.net_pnl > 0 else "LOSS"
        msg = (
            f"[PAPER CLOSE - {tag}] {trade.side} {trade.symbol} ({trade.exit_reason})\n"
            f"Entry: {trade.entry_price:.4f} -> Exit: {trade.exit_price:.4f}\n"
            f"Net PnL: ${trade.net_pnl:+,.2f} ({trade.return_pct:+.2f}%) | Fees: ${trade.fees:.2f}"
        )
        await self.send_message(msg)

    async def notify_circuit_breaker(self, reason: str, current_equity: float) -> None:
        msg = (
            f"[RISK CIRCUIT BREAKER] Trading halted for current UTC day!\n"
            f"Reason: {reason}\n"
            f"Current Equity: ${current_equity:,.2f}"
        )
        await self.send_message(msg)

    async def notify_kill_switch(self, closed_trades: list[ClosedTrade], current_equity: float) -> None:
        total_pnl = sum(t.net_pnl for t in closed_trades)
        msg = (
            f"[EMERGENCY KILL SWITCH ACTIVATED]\n"
            f"Flattened Positions: {len(closed_trades)} (Realized PnL: ${total_pnl:+,.2f})\n"
            f"Current Equity: ${current_equity:,.2f}"
        )
        await self.send_message(msg)

    async def notify_error(self, context: str, error_msg: str) -> None:
        msg = f"[ENGINE ERROR] {context}: {error_msg}"
        await self.send_message(msg)
