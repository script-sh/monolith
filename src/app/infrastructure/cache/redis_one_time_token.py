from __future__ import annotations

import hashlib
import secrets
from typing import TYPE_CHECKING, Final, cast

from redis.exceptions import RedisError

from src.app.application.common.ports.one_time_token import (
    OneTimeTokens,
    OneTimeTokenUnavailableError,
)

if TYPE_CHECKING:
    from redis.asyncio import Redis

    from src.app.application.common.ports.one_time_token import TokenPurpose

_KEY: Final = "ott:{}:{}"
_TOKEN_BYTES: Final = 32


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class RedisOneTimeTokens(OneTimeTokens):
    def __init__(self, client: Redis) -> None:
        self._client = client

    async def issue(self, purpose: TokenPurpose, subject: str, ttl_seconds: int) -> str:
        token = secrets.token_urlsafe(_TOKEN_BYTES)
        try:
            await self._client.set(
                _KEY.format(purpose.value, _digest(token)), subject, ex=ttl_seconds
            )
        except RedisError as exc:
            raise OneTimeTokenUnavailableError(str(exc)) from exc
        return token

    async def consume(self, purpose: TokenPurpose, token: str) -> str | None:
        """GETDEL, never GET then DEL: two requests racing on the same link would otherwise
        both read a subject and both succeed."""
        try:
            return cast(
                "str | None", await self._client.getdel(_KEY.format(purpose.value, _digest(token)))
            )
        except RedisError as exc:
            raise OneTimeTokenUnavailableError(str(exc)) from exc
