from __future__ import annotations

import hashlib
import secrets
from typing import TYPE_CHECKING, Any, Final

from redis.exceptions import RedisError

from src.app.application.common.ports.mfa_challenges import (
    MfaChallenges,
    MfaChallengeUnavailableError,
)

if TYPE_CHECKING:
    from redis.asyncio import Redis
    from redis.commands.core import AsyncScript

_KEY: Final = "mfa:challenge:{}"
_TOKEN_BYTES: Final = 32
_SUBJECT: Final = "subject"
_FAILURES: Final = "failures"

# Counted only while the challenge exists: HINCRBY on an expired key would create a new one
# with no expiry.
_FAIL: Final = """
if redis.call('EXISTS', KEYS[1]) == 0 then return 0 end
local failures = redis.call('HINCRBY', KEYS[1], 'failures', 1)
if failures >= tonumber(ARGV[1]) then redis.call('DEL', KEYS[1]) end
return failures
"""


def _key(token: str) -> str:
    """Only a hash reaches the keyspace, as for every other token here."""
    return _KEY.format(hashlib.sha256(token.encode()).hexdigest())


class RedisMfaChallenges(MfaChallenges):
    def __init__(self, client: Redis) -> None:
        self._client = client
        self._fail: AsyncScript = client.register_script(_FAIL)

    async def issue(self, subject: str, ttl_seconds: int) -> str:
        token = secrets.token_urlsafe(_TOKEN_BYTES)
        try:
            async with self._client.pipeline(transaction=True) as pipe:
                pipe.hset(_key(token), mapping={_SUBJECT: subject, _FAILURES: 0})
                pipe.expire(_key(token), ttl_seconds)
                await pipe.execute()
        except RedisError as exc:
            raise MfaChallengeUnavailableError(str(exc)) from exc
        return token

    async def subject(self, token: str) -> str | None:
        try:
            value: Any = await self._client.hget(_key(token), _SUBJECT)
        except RedisError as exc:
            raise MfaChallengeUnavailableError(str(exc)) from exc
        return None if value is None else str(value)

    async def fail(self, token: str, limit: int) -> None:
        try:
            await self._fail(keys=[_key(token)], args=[limit])
        except RedisError as exc:
            raise MfaChallengeUnavailableError(str(exc)) from exc

    async def spend(self, token: str) -> bool:
        try:
            return bool(await self._client.delete(_key(token)))
        except RedisError as exc:
            raise MfaChallengeUnavailableError(str(exc)) from exc
