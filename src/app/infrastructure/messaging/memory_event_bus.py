from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from src.app.application.common.ports.event_bus import EventBus, Signal

if TYPE_CHECKING:
    from collections.abc import Collection


class SignalBoard:
    def __init__(self) -> None:
        self._raised = {signal: asyncio.Event() for signal in Signal}
        self._keyed: dict[tuple[Signal, str], asyncio.Event] = {}
        self._waiting: dict[tuple[Signal, str], int] = {}

    def raise_(self, signal: Signal, key: str | None = None) -> None:
        if key is None:
            self._raised[signal].set()
            return
        keyed = self._keyed.get((signal, key))
        if keyed is not None:
            keyed.set()

    async def wait(
        self, signals: Collection[Signal], timeout: float, key: str | None = None
    ) -> bool:
        if key is not None:
            return await self._wait_keyed(signals, timeout, key)
        if any(self._raised[signal].is_set() for signal in signals):
            self._clear(signals)
            return True
        done = await _first([self._raised[signal] for signal in signals], timeout)
        self._clear(signals)
        return done

    def keys_waited_on(self) -> int:
        return len(self._keyed)

    async def _wait_keyed(self, signals: Collection[Signal], timeout: float, key: str) -> bool:
        names = [(signal, key) for signal in signals]
        for name in names:
            self._keyed.setdefault(name, asyncio.Event())
            self._waiting[name] = self._waiting.get(name, 0) + 1
        try:
            return await _first([self._keyed[name] for name in names], timeout)
        finally:
            for name in names:
                self._waiting[name] -= 1
                if self._waiting[name] == 0:
                    del self._waiting[name]
                    del self._keyed[name]

    def _clear(self, signals: Collection[Signal]) -> None:
        for signal in signals:
            self._raised[signal].clear()


async def _first(events: list[asyncio.Event], timeout: float) -> bool:
    waiters = [asyncio.ensure_future(event.wait()) for event in events]
    try:
        done, _ = await asyncio.wait(waiters, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for waiter in waiters:
            waiter.cancel()
    return bool(done)


class MemoryEventBus(EventBus):
    def __init__(self) -> None:
        self._board = SignalBoard()

    async def publish(self, signal: Signal, key: str | None = None) -> None:
        self._board.raise_(signal, key)

    async def wait(
        self, signals: Collection[Signal], timeout: float, key: str | None = None
    ) -> bool:
        return await self._board.wait(signals, timeout, key)
