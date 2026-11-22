from __future__ import annotations

import hashlib
import hmac
import secrets
from typing import TYPE_CHECKING, Any, Final

from redis.exceptions import RedisError

from src.app.application.common.ports.login_code import LoginCodes, LoginCodeUnavailableError

if TYPE_CHECKING:
    from redis.asyncio import Redis
    from redis.commands.core import AsyncScript

_KEY: Final = "otp:{}"
_FAILURES: Final = "otp:fail:{}"
_CODE_SPACE: Final = 10**6
_DIGITS: Final = 6

_REDEEM: Final = """
if tonumber(redis.call('GET', KEYS[2]) or '0') >= tonumber(ARGV[3]) then
  return 0
end
local stored = redis.call('HGET', KEYS[1], 'h')
if not stored then
  return 0
end
local attempts = redis.call('HINCRBY', KEYS[1], 'n', 1)
if stored == ARGV[1] then
  redis.call('DEL', KEYS[1])
  return 1
end
if redis.call('INCR', KEYS[2]) == 1 then
  redis.call('EXPIRE', KEYS[2], ARGV[4])
end
if attempts >= tonumber(ARGV[2]) then
  redis.call('DEL', KEYS[1])
end
return 0
"""

_ISSUE: Final = """
local attempts = redis.call('HGET', KEYS[1], 'n') or 0
redis.call('DEL', KEYS[1])
redis.call('HSET', KEYS[1], 'h', ARGV[1], 'n', attempts)
redis.call('EXPIRE', KEYS[1], ARGV[2])
return 1
"""


class RedisLoginCodes(LoginCodes):
    """Expects a client built with decode_responses=True.

    The stored value is an HMAC under a server-side key. An unkeyed hash of a number below a
    million is reversed by a loop of a million hashes, so it would protect nothing in a dump.
    """

    def __init__(self, client: Redis, key: bytes) -> None:
        self._key = key
        self._redeem: AsyncScript = client.register_script(_REDEEM)
        self._issue: AsyncScript = client.register_script(_ISSUE)

    def _mac(self, subject: str, code: str) -> str:
        return hmac.new(self._key, f"{subject}:{code}".encode(), hashlib.sha256).hexdigest()

    async def issue(self, subject: str, ttl_seconds: int) -> str:
        code = str(secrets.randbelow(_CODE_SPACE)).zfill(_DIGITS)
        try:
            await self._issue(
                keys=[_KEY.format(subject)], args=[self._mac(subject, code), ttl_seconds]
            )
        except RedisError as exc:
            raise LoginCodeUnavailableError(str(exc)) from exc
        return code

    async def redeem(
        self,
        subject: str,
        code: str,
        max_attempts: int,
        *,
        max_failures: int,
        failure_window_seconds: int,
    ) -> bool:
        try:
            result: Any = await self._redeem(
                keys=[_KEY.format(subject), _FAILURES.format(subject)],
                args=[self._mac(subject, code), max_attempts, max_failures, failure_window_seconds],
            )
        except RedisError as exc:
            raise LoginCodeUnavailableError(str(exc)) from exc
        return int(result) == 1
