from __future__ import annotations

from typing import TYPE_CHECKING, Final

from redis.exceptions import RedisError

from src.app.application.common.ports.token_denylist import (
    TokenDenylist,
    TokenDenylistUnavailableError,
)

if TYPE_CHECKING:
    from redis.asyncio import Redis

_KEY: Final = "deny:at:{}"


class RedisTokenDenylist(TokenDenylist):
    def __init__(self, client: Redis) -> None:
        self._client = client

    async def block(self, jti: str, ttl_seconds: int) -> None:
        try:
            await self._client.set(_KEY.format(jti), "1", ex=max(1, ttl_seconds))
        except RedisError as exc:
            raise TokenDenylistUnavailableError(str(exc)) from exc

    async def is_blocked(self, jti: str) -> bool:
        try:
            return bool(await self._client.exists(_KEY.format(jti)))
        except RedisError as exc:
            raise TokenDenylistUnavailableError(str(exc)) from exc
