from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from datetime import timedelta


class BlobStore(ABC):
    @abstractmethod
    async def put(self, data: bytes) -> str: ...

    @abstractmethod
    async def get(self, digest: str) -> bytes | None: ...


class BlobSweep(ABC):
    @abstractmethod
    async def sweep(self, grace: timedelta) -> int: ...
