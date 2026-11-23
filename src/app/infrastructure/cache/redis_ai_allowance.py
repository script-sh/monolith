from __future__ import annotations

from datetime import UTC, datetime
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING, Any, Final

from redis.exceptions import RedisError

from src.app.application.ai.errors import (
    AllowanceSpentError,
    AllowanceUnavailableError,
    PersonLimitReachedError,
)
from src.app.application.common.ports.ai_allowance import AiAllowance, AllowanceHold

if TYPE_CHECKING:
    import uuid
    from collections.abc import Callable

    from redis.asyncio import Redis
    from redis.commands.core import AsyncScript

MICRO: Final = Decimal(1_000_000)
TTL_SECONDS: Final = 172_800

_RESERVE: Final = """
local spent = tonumber(redis.call('GET', KEYS[1]) or '0')
local estimate = tonumber(ARGV[1])
if spent + estimate > tonumber(ARGV[2]) then
  return {0, spent}
end
local total = redis.call('INCRBY', KEYS[1], estimate)
redis.call('EXPIRE', KEYS[1], tonumber(ARGV[3]))
return {1, total}
"""

_SETTLE: Final = """
local total = redis.call('INCRBY', KEYS[1], tonumber(ARGV[1]))
if total < 0 then
  redis.call('SET', KEYS[1], 0)
end
redis.call('EXPIRE', KEYS[1], tonumber(ARGV[2]))
return total
"""


def micro_dollars(value: Decimal, rounding: str) -> int:
    return int((value * MICRO).to_integral_value(rounding=rounding))


def utc_now() -> datetime:
    return datetime.now(UTC)


class RedisAiAllowance(AiAllowance):
    def __init__(
        self,
        client: Redis,
        limit_usd: Decimal,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._client = client
        self._limit = limit_usd
        self._clock = clock
        self._reserve: AsyncScript = client.register_script(_RESERVE)
        self._settle: AsyncScript = client.register_script(_SETTLE)

    @property
    def limit_usd(self) -> Decimal:
        return self._limit

    @staticmethod
    def _key(user_id: int, day: str, workspace_id: uuid.UUID | None = None) -> str:
        if workspace_id is None:
            return f"ai:allowance:{user_id}:{day}"
        return f"ai:person:{workspace_id}:{user_id}:{day}"

    def _today(self) -> str:
        return self._clock().strftime("%Y%m%d")

    async def _hold(self, key: str, estimate: int, limit_usd: Decimal) -> bool:
        try:
            result: Any = await self._reserve(
                keys=[key], args=[estimate, micro_dollars(limit_usd, ROUND_HALF_UP), TTL_SECONDS]
            )
        except RedisError as down:
            raise AllowanceUnavailableError from down
        return bool(int(result[0]))

    async def reserve(self, user_id: int, estimate_usd: Decimal) -> AllowanceHold:
        day = self._today()
        estimate = micro_dollars(estimate_usd, ROUND_CEILING)
        if not await self._hold(self._key(user_id, day), estimate, self._limit):
            raise AllowanceSpentError
        return AllowanceHold(day, user_id, Decimal(estimate) / MICRO)

    async def reserve_person(
        self, workspace_id: uuid.UUID, user_id: int, estimate_usd: Decimal, limit_usd: Decimal
    ) -> AllowanceHold:
        day = self._today()
        estimate = micro_dollars(estimate_usd, ROUND_CEILING)
        if not await self._hold(self._key(user_id, day, workspace_id), estimate, limit_usd):
            raise PersonLimitReachedError
        return AllowanceHold(day, user_id, Decimal(estimate) / MICRO, workspace_id)

    async def settle(self, hold: AllowanceHold, actual_usd: Decimal) -> None:
        delta = micro_dollars(actual_usd, ROUND_CEILING) - micro_dollars(
            hold.estimate_usd, ROUND_CEILING
        )
        if delta == 0:
            return
        key = self._key(hold.user_id, hold.day, hold.workspace_id)
        try:
            await self._settle(keys=[key], args=[delta, TTL_SECONDS])
        except RedisError as down:
            raise AllowanceUnavailableError from down

    async def spent(self, user_id: int) -> Decimal | None:
        return await self._read(self._key(user_id, self._today()))

    async def spent_person(self, workspace_id: uuid.UUID, user_id: int) -> Decimal | None:
        return await self._read(self._key(user_id, self._today(), workspace_id))

    async def _read(self, key: str) -> Decimal | None:
        try:
            raw = await self._client.get(key)
        except RedisError:
            return None
        return Decimal(int(raw or 0)) / MICRO
