from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from src.app.application.common.ports.event_bus import EventBus, Signal

if TYPE_CHECKING:
    from collections.abc import Collection


class SignalBoard:
    def __init__(self) -> None:
        self._raised = {signal: asyncio.Event() for signal in Signal}

    def raise_(self, signal: Signal) -> None:
        self._raised[signal].set()

    async def wait(self, signals: Collection[Signal], timeout: float) -> bool:
        if any(self._raised[signal].is_set() for signal in signals):
            self._clear(signals)
            return True
        waiters = [asyncio.ensure_future(self._raised[signal].wait()) for signal in signals]
        try:
            done, _ = await asyncio.wait(
                waiters, timeout=timeout, return_when=asyncio.FIRST_COMPLETED
            )
        finally:
            for waiter in waiters:
                waiter.cancel()
        self._clear(signals)
        return bool(done)

    def _clear(self, signals: Collection[Signal]) -> None:
        for signal in signals:
            self._raised[signal].clear()


class MemoryEventBus(EventBus):
    def __init__(self) -> None:
        self._board = SignalBoard()

    async def publish(self, signal: Signal) -> None:
        self._board.raise_(signal)

    async def wait(self, signals: Collection[Signal], timeout: float) -> bool:
        return await self._board.wait(signals, timeout)
