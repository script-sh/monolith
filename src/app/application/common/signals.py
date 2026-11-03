from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from src.app.application.common.ports.event_bus import EventBus, Signal
    from src.app.application.common.ports.unit_of_work import UnitOfWork


class CommitSignals:
    def __init__(self, unit_of_work: UnitOfWork, bus: EventBus) -> None:
        self._unit_of_work = unit_of_work
        self._bus = bus

    def after_commit(self, signal: Signal, key: str | None = None) -> None:
        async def publish() -> None:
            await self._bus.publish(signal, key)

        self._unit_of_work.after_commit(publish)
