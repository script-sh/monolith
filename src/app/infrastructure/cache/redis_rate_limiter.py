from __future__ import annotations

import math
import secrets
import time
from typing import TYPE_CHECKING, Any, Final

from redis.exceptions import RedisError

from src.app.application.common.ports.rate_limiter import (
    RateLimitDecision,
    RateLimiter,
    RateLimiterUnavailableError,
)

if TYPE_CHECKING:
    from redis.asyncio import Redis
    from redis.commands.core import AsyncScript

_SLIDING_WINDOW: Final = """
local key = KEYS[1]
local now_ms = tonumber(ARGV[1])
local window_ms = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])
local member = ARGV[4]

redis.call('ZREMRANGEBYSCORE', key, 0, now_ms - window_ms)
local used = redis.call('ZCARD', key)

if used >= limit then
  local oldest = redis.call('ZRANGE', key, 0, 0, 'WITHSCORES')
  local retry_after_ms = window_ms
  if oldest[2] then
    retry_after_ms = tonumber(oldest[2]) + window_ms - now_ms
  end
  if retry_after_ms < 0 then
    retry_after_ms = 0
  end
  return {0, retry_after_ms}
end

redis.call('ZADD', key, now_ms, member)
redis.call('PEXPIRE', key, window_ms)
return {1, 0}
"""


class RedisRateLimiter(RateLimiter):
    def __init__(self, client: Redis) -> None:
        self._client = client
        self._consume: AsyncScript = client.register_script(_SLIDING_WINDOW)

    async def consume(self, key: str, *, limit: int, window_seconds: int) -> RateLimitDecision:
        now_ms = int(time.time() * 1000)
        # The random suffix keeps two hits in the same millisecond from collapsing onto
        # one sorted-set member, which would leave the second one uncounted.
        member = f"{now_ms}-{secrets.token_hex(8)}"
        try:
            result: Any = await self._consume(
                keys=[key], args=[now_ms, window_seconds * 1000, limit, member]
            )
        except RedisError as exc:
            raise RateLimiterUnavailableError(str(exc)) from exc

        allowed = bool(int(result[0]))
        retry_after_ms = int(result[1])
        if allowed:
            return RateLimitDecision(allowed=True, retry_after_seconds=0)
        return RateLimitDecision(
            allowed=False, retry_after_seconds=max(1, math.ceil(retry_after_ms / 1000))
        )

    async def usage(self, key: str, *, window_seconds: int) -> int:
        cutoff_ms = int(time.time() * 1000) - window_seconds * 1000
        try:
            await self._client.zremrangebyscore(key, 0, cutoff_ms)
            return int(await self._client.zcard(key))
        except RedisError as exc:
            raise RateLimiterUnavailableError(str(exc)) from exc
