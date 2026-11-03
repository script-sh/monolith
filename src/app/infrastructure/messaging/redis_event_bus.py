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


KEYED: Final = f"{PREFIX}*:*"


def channel(signal: Signal, key: str | None = None) -> str:
    return f"{PREFIX}{signal.value}" if key is None else f"{PREFIX}{signal.value}:{key}"


def keyed_signal(name: str) -> tuple[Signal, str] | None:
    signal, separator, key = name.removeprefix(PREFIX).partition(":")
    if not separator or not key or signal not in Signal:
        return None
    return Signal(signal), key


class RedisEventBus(EventBus):
    def __init__(self, client: Redis) -> None:
        self._client = client
        self._board = SignalBoard()
        self._listener: asyncio.Task[None] | None = None

    async def publish(self, signal: Signal, key: str | None = None) -> None:
        try:
            await self._client.publish(channel(signal, key), "1")
        except RedisError, OSError:
            logger.warning("Could not publish the %s signal", signal.value)

    async def wait(
        self, signals: Collection[Signal], timeout: float, key: str | None = None
    ) -> bool:
        if self._listener is None or self._listener.done():
            self._listener = asyncio.create_task(self._listen())
        return await self._board.wait(signals, timeout, key)

    async def close(self) -> None:
        if self._listener is not None:
            self._listener.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._listener

    def _deliver(self, by_channel: dict[str, Signal], message: dict[str, object]) -> None:
        name = _text(message.get("channel"))
        if message.get("type") == "message":
            signal = by_channel.get(name)
            if signal is not None:
                self._board.raise_(signal)
        elif message.get("type") == "pmessage":
            keyed = keyed_signal(name)
            if keyed is not None:
                self._board.raise_(*keyed)

    async def _listen(self) -> None:
        by_channel = {channel(signal): signal for signal in Signal}
        while True:
            try:
                async with self._client.pubsub() as pubsub:
                    await pubsub.subscribe(*by_channel)
                    await pubsub.psubscribe(KEYED)
                    async for message in pubsub.listen():
                        self._deliver(by_channel, message)
            except RedisError, OSError:
                logger.warning("Signal subscription lost; polling until it is back")
                await asyncio.sleep(RECONNECT_SECONDS)


def _text(value: object) -> str:
    return value.decode() if isinstance(value, bytes) else str(value)
