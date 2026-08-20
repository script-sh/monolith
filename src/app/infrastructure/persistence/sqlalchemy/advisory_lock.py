from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING

from sqlalchemy import text

from src.app.application.common.ports.advisory_lock import AdvisoryLock

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

_SIGNED_64_BIT = 1 << 63


def _key_for(name: str) -> int:
    """Postgres advisory locks are keyed by bigint, so the name is hashed into that range -
    stably, since two runs of the same job must land on the same key."""
    digest = hashlib.sha256(name.encode()).digest()
    return int.from_bytes(digest[:8], "big", signed=False) - _SIGNED_64_BIT


class PostgresAdvisoryLock(AdvisoryLock):
    """Session-scoped: the lock lives as long as the connection, and Postgres releases it
    even if the process dies, which a lock row in a table would not."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def try_acquire(self, name: str) -> bool:
        acquired = await self._session.scalar(
            text("SELECT pg_try_advisory_lock(:key)"), {"key": _key_for(name)}
        )
        return bool(acquired)
