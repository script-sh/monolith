from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Final

from redis.exceptions import RedisError

from src.app.application.common.ports.live_samples import (
    LiveEntry,
    LiveLimitError,
    LiveSamples,
    LiveUnavailableError,
)

if TYPE_CHECKING:
    import uuid

    from redis.asyncio import Redis
    from redis.commands.core import AsyncScript

    from src.app.domain.workspaces.value_objects import WorkspaceId

STREAM_TTL_MS: Final = 6 * 60 * 1000

_REQUEST: Final = """
redis.call('ZREMRANGEBYSCORE', KEYS[2], '-inf', ARGV[2])
redis.call('ZREMRANGEBYSCORE', KEYS[3], '-inf', ARGV[2])
if not redis.call('ZSCORE', KEYS[3], ARGV[1]) then
  if redis.call('ZCARD', KEYS[3]) >= tonumber(ARGV[4]) then return -1 end
  if redis.call('ZCARD', KEYS[2]) >= tonumber(ARGV[5]) then return -2 end
end
redis.call('ZADD', KEYS[2], ARGV[3], ARGV[1])
redis.call('ZADD', KEYS[3], ARGV[3], ARGV[1])
redis.call('PEXPIRE', KEYS[2], ARGV[6])
redis.call('PEXPIRE', KEYS[3], ARGV[6])
redis.call('SET', KEYS[1], ARGV[3], 'PX', ARGV[7])
return 1
"""


def _flag(machine_id: uuid.UUID) -> str:
    return f"live:{machine_id}"


def _stream(machine_id: uuid.UUID) -> str:
    return f"live:samples:{machine_id}"


def _millis(moment: datetime) -> int:
    return int(moment.timestamp() * 1000)


class RedisLiveSamples(LiveSamples):
    def __init__(self, client: Redis) -> None:
        self._client = client
        self._request: AsyncScript = client.register_script(_REQUEST)

    async def request(
        self,
        workspace_id: WorkspaceId,
        machine_id: uuid.UUID,
        now: datetime,
        *,
        window_seconds: int,
        workspace_limit: int,
        deployment_limit: int,
    ) -> datetime:
        until = now + timedelta(seconds=window_seconds)
        keep_ms = window_seconds * 1000 + 60_000
        try:
            answer = await self._request(
                keys=[_flag(machine_id), "live:machines", f"live:workspace:{workspace_id.value}"],
                args=[
                    str(machine_id),
                    _millis(now),
                    _millis(until),
                    workspace_limit,
                    deployment_limit,
                    keep_ms,
                    window_seconds * 1000,
                ],
            )
        except RedisError as exc:
            raise LiveUnavailableError(str(exc)) from exc
        if answer == -1:
            raise LiveLimitError("workspace")
        if answer == -2:
            raise LiveLimitError("deployment")
        return until

    async def until(self, machine_id: uuid.UUID, now: datetime) -> datetime | None:
        try:
            value = await self._client.get(_flag(machine_id))
        except RedisError:
            return None
        if value is None:
            return None
        moment = datetime.fromtimestamp(int(value) / 1000, tz=UTC)
        return moment if moment > now else None

    async def publish(self, machine_id: uuid.UUID, sample: str, *, keep: int) -> None:
        key = _stream(machine_id)
        try:
            async with self._client.pipeline(transaction=False) as pipe:
                pipe.xadd(key, {"sample": sample}, maxlen=keep, approximate=True)
                pipe.pexpire(key, STREAM_TTL_MS)
                await pipe.execute()
        except RedisError as exc:
            raise LiveUnavailableError(str(exc)) from exc

    async def read(self, machine_id: uuid.UUID, after: str, count: int) -> list[LiveEntry]:
        try:
            rows = await self._client.xrange(_stream(machine_id), min=f"({after}", count=count)
        except RedisError as exc:
            raise LiveUnavailableError(str(exc)) from exc
        return [
            LiveEntry(id=str(row_id), sample=str((fields or {})["sample"]))
            for row_id, fields in rows or []
            if fields and "sample" in fields
        ]
