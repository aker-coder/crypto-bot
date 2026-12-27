from __future__ import annotations

from datetime import date, datetime, timezone

from backend.config import settings
from backend.core.models import Signal


class RiskManager:
    """
    Enforces hard-coded risk limits before any order placement:
    - Fixed fractional risk per trade (default 3.0% of current shared equity)
    - Daily max drawdown circuit breaker (default 6.0% loss halts new entries for the UTC day)
    - Portfolio concurrency cap (default max 3 concurrent open positions)
    - Global Kill Switch
    """

    def __init__(
        self,
        risk_per_trade: float = settings.risk_per_trade,
        max_daily_loss_pct: float = settings.max_daily_loss_pct,
        max_concurrent_positions: int = settings.max_concurrent_positions,
    ) -> None:
        if not (0.0 < risk_per_trade <= 0.20):
            raise ValueError(f"risk_per_trade out of safe bounds: {risk_per_trade}")
        if not (0.0 < max_daily_loss_pct <= 0.50):
            raise ValueError(f"max_daily_loss_pct out of safe bounds: {max_daily_loss_pct}")
        if max_concurrent_positions < 1:
            raise ValueError(f"max_concurrent_positions must be >= 1: {max_concurrent_positions}")

        self.risk_per_trade = float(risk_per_trade)
        self.max_daily_loss_pct = float(max_daily_loss_pct)
        self.max_concurrent_positions = int(max_concurrent_positions)

        self.kill_switch_active: bool = False
        self.circuit_breaker_trigger_count: int = 0

        self._current_utc_date: date | None = None
        self._day_start_equity: float = 0.0
        self._daily_realized_pnl: float = 0.0
        self._circuit_breaker_triggered: bool = False

    @staticmethod
    def _to_utc_date(timestamp_ms: int) -> date:
        return datetime.fromtimestamp(timestamp_ms / 1000.0, tz=timezone.utc).date()

    def activate_kill_switch(self) -> None:
        """Engage global Kill Switch, blocking all new orders immediately."""
        self.kill_switch_active = True

    def deactivate_kill_switch(self) -> None:
        """Reset global Kill Switch."""
        self.kill_switch_active = False

    def sync_utc_day(self, timestamp_ms: int, current_equity: float) -> None:
        """Roll daily risk counters at 00:00 UTC."""
        utc_day = self._to_utc_date(timestamp_ms)
        if utc_day != self._current_utc_date:
            self._current_utc_date = utc_day
            self._day_start_equity = current_equity
            self._daily_realized_pnl = 0.0
            self._circuit_breaker_triggered = False

    def _evaluate_circuit_breaker(self, current_equity: float) -> None:
        if self._circuit_breaker_triggered or self._day_start_equity <= 0.0:
            return

        intraday_drawdown_pct = (self._day_start_equity - current_equity) / self._day_start_equity
        realized_loss_pct = (-self._daily_realized_pnl) / self._day_start_equity

        if max(intraday_drawdown_pct, realized_loss_pct) >= self.max_daily_loss_pct:
            self._circuit_breaker_triggered = True
            self.circuit_breaker_trigger_count += 1

    def record_trade_pnl(self, net_pnl: float, timestamp_ms: int, current_equity: float) -> None:
        """Record realized trade PnL and immediately check the daily max loss circuit breaker."""
        self.sync_utc_day(timestamp_ms, current_equity - net_pnl)
        self._daily_realized_pnl += net_pnl
        self._evaluate_circuit_breaker(current_equity)

    def can_open_position(
        self,
        timestamp_ms: int,
        current_equity: float,
        open_positions_count: int = 0,
    ) -> tuple[bool, str]:
        """Verify whether risk rules and portfolio exposure caps allow opening a new position."""
        if self.kill_switch_active:
            return False, "Global Kill Switch is active"
        if current_equity <= 0.0:
            return False, "Account equity is non-positive"
        if open_positions_count >= self.max_concurrent_positions:
            return (
                False,
                f"Max concurrent positions reached ({open_positions_count}/{self.max_concurrent_positions})",
            )

        self.sync_utc_day(timestamp_ms, current_equity)
        self._evaluate_circuit_breaker(current_equity)

        if self._circuit_breaker_triggered:
            return (
                False,
                f"Daily max loss circuit breaker triggered on {self._current_utc_date} "
                f"(limit {self.max_daily_loss_pct * 100:.1f}%)",
            )
        return True, "OK"

    def calculate_position_size(self, signal: Signal, current_equity: float) -> float:
        """
        Calculate position size in base asset units using fixed fractional risk:
            position_size = (equity * risk_per_trade) / abs(entry - sl)
        """
        if signal.action not in ("BUY", "SELL") or signal.stop_loss is None:
            return 0.0
        if current_equity <= 0.0 or signal.entry_price <= 0.0:
            return 0.0

        if signal.action == "BUY" and signal.stop_loss >= signal.entry_price:
            return 0.0
        if signal.action == "SELL" and signal.stop_loss <= signal.entry_price:
            return 0.0

        stop_distance = abs(signal.entry_price - signal.stop_loss)
        if stop_distance <= 1e-12:
            return 0.0

        risk_capital = current_equity * self.risk_per_trade
        return float(risk_capital / stop_distance)
