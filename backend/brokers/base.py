from __future__ import annotations

from abc import ABC, abstractmethod

from backend.core.models import Order, Position, Signal


class BaseBroker(ABC):
    """Abstract broker contract shared across BacktestBroker, PaperBroker, and LiveBroker."""

    @abstractmethod
    async def get_balance(self) -> float:
        """Return current realized cash balance in quote currency."""
        raise NotImplementedError

    @abstractmethod
    async def get_positions(self) -> list[Position]:
        """Return currently open positions."""
        raise NotImplementedError

    @abstractmethod
    async def place_order(self, signal: Signal, size: float) -> Order:
        """Execute an entry order from a strategy signal and risk-sized quantity."""
        raise NotImplementedError

    @abstractmethod
    async def close_all_positions(self) -> None:
        """Emergency flatten all open positions (used by Kill Switch)."""
        raise NotImplementedError
