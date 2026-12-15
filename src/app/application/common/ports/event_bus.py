from __future__ import annotations

from abc import ABC, abstractmethod
from enum import StrEnum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Collection


class Signal(StrEnum):
    TASKS = "tasks"
    NOTIFICATIONS = "notifications"
    JOBS = "jobs"
    ASSISTANT = "assistant"
    ASSISTANT_SESSION = "assistant_session"
    MACHINE_LIVE = "machine_live"


class EventBus(ABC):
    @abstractmethod
    async def publish(self, signal: Signal, key: str | None = None) -> None: ...

    @abstractmethod
    async def wait(
        self, signals: Collection[Signal], timeout: float, key: str | None = None
    ) -> bool: ...
