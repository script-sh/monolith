from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final

from redis.exceptions import RedisError

from src.app.application.common.ports.token_denylist import (
    TokenDenylist,
    TokenDenylistUnavailableError,
)

if TYPE_CHECKING:
    from redis.asyncio import Redis

_JTI_KEY: Final = "deny:at:{}"
_SUBJECT_KEY: Final = "deny:user:{}"


class RedisTokenDenylist(TokenDenylist):
    def __init__(self, client: Redis) -> None:
        self._client = client

    async def block(self, jti: str, ttl_seconds: int) -> None:
        try:
            await self._client.set(_JTI_KEY.format(jti), "1", ex=max(1, ttl_seconds))
        except RedisError as exc:
            raise TokenDenylistUnavailableError(str(exc)) from exc

    async def is_blocked(self, jti: str) -> bool:
        try:
            return bool(await self._client.exists(_JTI_KEY.format(jti)))
        except RedisError as exc:
            raise TokenDenylistUnavailableError(str(exc)) from exc

    async def block_issued_before(self, subject: str, cutoff: datetime, ttl_seconds: int) -> None:
        """The TTL only has to outlive an access token: past that, nothing issued before the
        cutoff can still be presented."""
        try:
            await self._client.set(
                _SUBJECT_KEY.format(subject),
                str(cutoff.timestamp()),
                ex=max(1, ttl_seconds),
            )
        except RedisError as exc:
            raise TokenDenylistUnavailableError(str(exc)) from exc

    async def cutoff_for(self, subject: str) -> datetime | None:
        try:
            stored = await self._client.get(_SUBJECT_KEY.format(subject))
        except RedisError as exc:
            raise TokenDenylistUnavailableError(str(exc)) from exc
        if stored is None:
            return None
        return datetime.fromtimestamp(float(stored), tz=UTC)
