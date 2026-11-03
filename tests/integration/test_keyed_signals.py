"""Keyed signals (`COMMAND_CHANNEL_SPEC.md` C18): one machine's signal wakes only that machine."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import pytest
from redis.asyncio import Redis

from src.app.application.common.ports.event_bus import Signal
from src.app.infrastructure.messaging.memory_event_bus import SignalBoard
from src.app.infrastructure.messaging.redis_event_bus import RedisEventBus

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

pytestmark = pytest.mark.integration


@pytest.fixture
async def bus(redis_endpoint: tuple[str, int]) -> AsyncIterator[RedisEventBus]:
    host, port = redis_endpoint
    client: Redis = Redis(host=host, port=port, decode_responses=True)
    opened = RedisEventBus(client)
    try:
        yield opened
    finally:
        await opened.close()
        await client.aclose()


async def test_a_signal_for_one_machine_wakes_that_machine_and_no_other(
    bus: RedisEventBus,
) -> None:
    await bus.wait([Signal.JOBS], 0.2, key="warm-up")
    mine = asyncio.create_task(bus.wait([Signal.JOBS], 3, key="machine-a"))
    other = asyncio.create_task(bus.wait([Signal.JOBS], 1, key="machine-b"))
    unkeyed = asyncio.create_task(bus.wait([Signal.TASKS], 1))
    await asyncio.sleep(0.2)

    await bus.publish(Signal.JOBS, "machine-a")

    assert await mine is True
    assert await other is False
    assert await unkeyed is False


async def test_a_board_forgets_a_key_once_nobody_waits_and_drops_its_signals() -> None:
    board = SignalBoard()
    board.raise_(Signal.JOBS, "machine-a")

    waited = await board.wait([Signal.JOBS], 0.05, key="machine-a")

    assert waited is False
    assert board.keys_waited_on() == 0
