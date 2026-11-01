from __future__ import annotations

from abc import ABC, abstractmethod


class BlobStore(ABC):
    @abstractmethod
    async def put(self, data: bytes) -> str: ...

    @abstractmethod
    async def get(self, digest: str) -> bytes | None: ...
