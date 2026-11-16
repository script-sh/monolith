from __future__ import annotations

import asyncio
import secrets
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING

import pytest
from redis.asyncio import Redis

from src.app.application.ai.errors import AllowanceSpentError, AllowanceUnavailableError
from src.app.infrastructure.cache.redis_ai_allowance import RedisAiAllowance

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

pytestmark = pytest.mark.integration

LIMIT = Decimal("0.50")


@pytest.fixture
async def redis(redis_endpoint: tuple[str, int]) -> AsyncIterator[Redis]:
    host, port = redis_endpoint
    client: Redis = Redis(host=host, port=port, decode_responses=True)
    yield client
    await client.aclose()


def person() -> int:
    return secrets.randbelow(10**9) + 10**6


def at(day: int, hour: int = 12) -> datetime:
    return datetime(2026, 11, day, hour, tzinfo=UTC)


async def test_two_concurrent_reservations_at_the_last_cent_let_exactly_one_pass(
    redis: Redis,
) -> None:
    allowance = RedisAiAllowance(redis, LIMIT, lambda: at(16))
    user = person()
    await allowance.reserve(user, LIMIT - Decimal("0.01"))

    results = await asyncio.gather(
        *(allowance.reserve(user, Decimal("0.01")) for _ in range(8)), return_exceptions=True
    )

    passed = [item for item in results if not isinstance(item, BaseException)]
    refused = [item for item in results if isinstance(item, AllowanceSpentError)]
    assert (len(passed), len(refused)) == (1, 7)
    assert await allowance.spent(user) == LIMIT


async def test_the_allowance_is_per_person_and_renews_with_the_utc_day(redis: Redis) -> None:
    clock = [at(16, 23)]
    allowance = RedisAiAllowance(redis, LIMIT, lambda: clock[0])
    user = person()
    held = await allowance.reserve(user, LIMIT)
    with pytest.raises(AllowanceSpentError):
        await allowance.reserve(user, Decimal("0.01"))
    other = await allowance.reserve(person(), Decimal("0.10"))

    clock[0] = at(17, 0)
    renewed = await allowance.reserve(user, Decimal("0.30"))
    await allowance.settle(held, Decimal(0))

    assert other.estimate_usd == Decimal("0.10")
    assert renewed.day == "20261117"
    assert await allowance.spent(user) == Decimal("0.30")
    clock[0] = at(16, 23)
    assert await allowance.spent(user) == Decimal(0)


async def test_a_settle_replaces_the_hold_by_the_real_cost_and_never_goes_below_zero(
    redis: Redis,
) -> None:
    allowance = RedisAiAllowance(redis, LIMIT, lambda: at(16))
    user = person()
    held = await allowance.reserve(user, Decimal("0.10"))

    await allowance.settle(held, Decimal("0.0002"))
    assert await allowance.spent(user) == Decimal("0.0002")
    await allowance.settle(held, Decimal("-1"))

    assert await allowance.spent(user) == Decimal(0)


async def test_an_unreachable_store_refuses_instead_of_letting_the_call_through() -> None:
    dead: Redis = Redis(host="127.0.0.1", port=1, decode_responses=True)
    allowance = RedisAiAllowance(dead, LIMIT)

    with pytest.raises(AllowanceUnavailableError):
        await allowance.reserve(person(), Decimal("0.01"))

    assert await allowance.spent(person()) is None
    await dead.aclose()
