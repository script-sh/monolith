from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from src.app.application.common.ports.blob_store import BlobStore
from src.app.infrastructure.persistence.sqlalchemy.models.blob_model import BlobModel

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession


class PostgresBlobStore(BlobStore):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def put(self, data: bytes) -> str:
        digest = hashlib.sha256(data).hexdigest()
        statement = insert(BlobModel).values(hash=digest, size=len(data), data=data)
        await self._session.execute(
            statement.on_conflict_do_update(
                index_elements=[BlobModel.hash], set_={"touched_at": func.now()}
            )
        )
        return digest

    async def get(self, digest: str) -> bytes | None:
        data: bytes | None = await self._session.scalar(
            select(BlobModel.data).where(BlobModel.hash == digest)
        )
        return data
