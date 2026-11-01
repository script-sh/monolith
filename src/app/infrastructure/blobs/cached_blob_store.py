from __future__ import annotations

from typing import TYPE_CHECKING

from src.app.application.common.ports.blob_store import BlobStore

if TYPE_CHECKING:
    from src.app.infrastructure.blobs.blob_lru import BlobLru


class CachedBlobStore(BlobStore):
    def __init__(self, inner: BlobStore, lru: BlobLru) -> None:
        self._inner = inner
        self._lru = lru

    async def put(self, data: bytes) -> str:
        return await self._inner.put(data)

    async def get(self, digest: str) -> bytes | None:
        cached = self._lru.get(digest)
        if cached is not None:
            return cached
        data = await self._inner.get(digest)
        if data is not None:
            self._lru.put(digest, data)
        return data
