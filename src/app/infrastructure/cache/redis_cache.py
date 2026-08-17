from __future__ import annotations

from typing import TYPE_CHECKING, Any, Final, cast

from redis.exceptions import RedisError

from src.app.application.common.ports.cache import Cache, CacheUnavailableError

if TYPE_CHECKING:
    from redis.asyncio import Redis
    from redis.commands.core import AsyncScript

_INCREMENT_WITH_TTL: Final = """
local count = redis.call('INCR', KEYS[1])
if count == 1 then
  redis.call('EXPIRE', KEYS[1], ARGV[1])
end
return count
"""

_NO_EXPIRY: Final = -1
_MISSING: Final = -2


class RedisCache(Cache):
    """Expects a client built with decode_responses=True, so values arrive as str."""

    def __init__(self, client: Redis) -> None:
        self._client = client
        self._increment: AsyncScript = client.register_script(_INCREMENT_WITH_TTL)

    async def get(self, key: str) -> str | None:
        try:
            return cast("str | None", await self._client.get(key))
        except RedisError as exc:
            raise CacheUnavailableError(str(exc)) from exc

    async def set(self, key: str, value: str, ttl_seconds: int) -> None:
        try:
            await self._client.set(key, value, ex=ttl_seconds)
        except RedisError as exc:
            raise CacheUnavailableError(str(exc)) from exc

    async def increment(self, key: str, ttl_seconds: int) -> int:
        try:
            result: Any = await self._increment(keys=[key], args=[ttl_seconds])
        except RedisError as exc:
            raise CacheUnavailableError(str(exc)) from exc
        return int(result)

    async def ttl(self, key: str) -> int | None:
        try:
            remaining = int(await self._client.ttl(key))
        except RedisError as exc:
            raise CacheUnavailableError(str(exc)) from exc
        return None if remaining in (_NO_EXPIRY, _MISSING) else remaining

    async def delete(self, *keys: str) -> None:
        if not keys:
            return
        try:
            await self._client.delete(*keys)
        except RedisError as exc:
            raise CacheUnavailableError(str(exc)) from exc
