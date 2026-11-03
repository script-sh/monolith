from __future__ import annotations

from typing import TYPE_CHECKING, Final

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from src.app.application.common.ports.blob_store import BlobSweep
from src.app.core.logging.logger import get_logger

if TYPE_CHECKING:
    from datetime import timedelta

    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

logger = get_logger(__name__)

REFERENCES: Final = (
    ("machines", "facts_hash"),
    ("compiled_scripts", "content_hash"),
    ("jobs", "log_hash"),
)
KEY_PENDING: Final = frozenset({("jobs", "log_hash")})
BATCH: Final = 500

_UNREFERENCED: Final = " ".join(
    f"AND NOT EXISTS (SELECT 1 FROM {table} r WHERE r.{column} = b.hash)"
    for table, column in REFERENCES
)

SWEEP: Final = text(
    "DELETE FROM blobs WHERE hash IN ("
    "SELECT b.hash FROM blobs b "
    "WHERE b.touched_at < now() - make_interval(secs => :grace) "
    f"{_UNREFERENCED} "
    "LIMIT :batch FOR UPDATE SKIP LOCKED) "
    "AND touched_at < now() - make_interval(secs => :grace)"
)


class PostgresBlobSweep(BlobSweep):
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def sweep(self, grace: timedelta) -> int:
        deleted = 0
        while True:
            batch = await self._batch_retried_once(grace)
            deleted += batch
            if batch < BATCH:
                return deleted

    async def _batch_retried_once(self, grace: timedelta) -> int:
        try:
            return await self._batch(grace)
        except IntegrityError:
            logger.warning("A blob sweep batch met a reference written without a put; retrying")
            return await self._batch(grace)

    async def _batch(self, grace: timedelta) -> int:
        async with self._session_factory() as session, session.begin():
            result = await session.execute(SWEEP, {"grace": grace.total_seconds(), "batch": BATCH})
            return int(getattr(result, "rowcount", 0) or 0)
