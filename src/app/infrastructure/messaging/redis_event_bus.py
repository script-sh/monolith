from __future__ import annotations

import asyncio
import contextlib
from typing import TYPE_CHECKING, Final

from redis.exceptions import RedisError

from src.app.application.common.ports.event_bus import EventBus, Signal
from src.app.core.logging.logger import get_logger
from src.app.infrastructure.messaging.memory_event_bus import SignalBoard

if TYPE_CHECKING:
    from collections.abc import Collection

    from redis.asyncio import Redis

logger = get_logger(__name__)

PREFIX: Final = "scriptsh:signal:"
RECONNECT_SECONDS: Final = 5.0


def channel(signal: Signal) -> str:
    return f"{PREFIX}{signal.value}"


class RedisEventBus(EventBus):
    def __init__(self, client: Redis) -> None:
        self._client = client
        self._board = SignalBoard()
        self._listener: asyncio.Task[None] | None = None

    async def publish(self, signal: Signal) -> None:
        try:
            await self._client.publish(channel(signal), "1")
        except RedisError, OSError:
            logger.warning("Could not publish the %s signal", signal.value)

    async def wait(self, signals: Collection[Signal], timeout: float) -> bool:
        if self._listener is None or self._listener.done():
            self._listener = asyncio.create_task(self._listen())
        return await self._board.wait(signals, timeout)

    async def close(self) -> None:
        if self._listener is not None:
            self._listener.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._listener

    async def _listen(self) -> None:
        by_channel = {channel(signal): signal for signal in Signal}
        while True:
            try:
                async with self._client.pubsub() as pubsub:
                    await pubsub.subscribe(*by_channel)
                    async for message in pubsub.listen():
                        if message.get("type") != "message":
                            continue
                        signal = by_channel.get(str(message.get("channel")))
                        if signal is not None:
                            self._board.raise_(signal)
            except RedisError, OSError:
                logger.warning("Signal subscription lost; polling until it is back")
                await asyncio.sleep(RECONNECT_SECONDS)
