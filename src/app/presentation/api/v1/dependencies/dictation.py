from __future__ import annotations

from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

from src.app.domain.assistant.errors import DictationBusyError

if TYPE_CHECKING:
    from collections.abc import AsyncIterator


class DictationSlots:
    def __init__(self, concurrency: int) -> None:
        self._free = concurrency

    @property
    def free(self) -> int:
        return self._free

    @asynccontextmanager
    async def take(self) -> AsyncIterator[None]:
        if self._free <= 0:
            raise DictationBusyError
        self._free -= 1
        try:
            yield
        finally:
            self._free += 1
