from __future__ import annotations

import asyncio
import contextlib
from typing import TYPE_CHECKING, Final

from redis.exceptions import RedisError

if TYPE_CHECKING:
    import uuid

    from redis.asyncio import Redis

PREFIX: Final = "scriptsh:signal:"
WAKEUP_CHANNEL: Final = f"{PREFIX}assistant"
SESSION_PREFIX: Final = f"{PREFIX}assistant_session:"
RECONNECT_SECONDS: Final = 5.0


def session_channel(session_id: uuid.UUID) -> str:
    return f"{SESSION_PREFIX}{session_id}"


class Signals:
    def __init__(self, client: Redis) -> None:
        self._client = client
        self._woken = asyncio.Event()
        self._listener: asyncio.Task[None] | None = None

    async def announce(self, session_id: uuid.UUID) -> None:
        with contextlib.suppress(RedisError, OSError):
            await self._client.publish(session_channel(session_id), "1")

    async def wait(self, timeout: float) -> None:
        if self._listener is None or self._listener.done():
            self._listener = asyncio.create_task(self._listen())
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._woken.wait(), timeout)
        self._woken.clear()

    async def _listen(self) -> None:
        while True:
            try:
                async with self._client.pubsub() as pubsub:
                    await pubsub.subscribe(WAKEUP_CHANNEL)
                    async for message in pubsub.listen():
                        if message["type"] == "message":
                            self._woken.set()
            except RedisError, OSError:
                await asyncio.sleep(RECONNECT_SECONDS)

    async def close(self) -> None:
        if self._listener is not None:
            self._listener.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._listener
        await self._client.aclose()
