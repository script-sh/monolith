from __future__ import annotations

import asyncio
import uuid
from typing import TYPE_CHECKING

import pytest
from redis.asyncio import Redis

from src.app.application.common.ports.one_time_token import TokenPurpose
from src.app.infrastructure.cache.redis_cache import RedisCache
from src.app.infrastructure.cache.redis_one_time_token import RedisOneTimeTokens
from src.app.infrastructure.cache.redis_rate_limiter import RedisRateLimiter

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

pytestmark = pytest.mark.integration


@pytest.fixture
async def client(redis_endpoint: tuple[str, int]) -> AsyncIterator[Redis]:
    host, port = redis_endpoint
    opened: Redis = Redis(host=host, port=port, decode_responses=True)
    try:
        yield opened
    finally:
        await opened.aclose()


@pytest.fixture
def limiter(client: Redis) -> RedisRateLimiter:
    return RedisRateLimiter(client)


@pytest.fixture
def cache(client: Redis) -> RedisCache:
    return RedisCache(client)


@pytest.fixture
def key() -> str:
    """A fresh key per test, so nothing depends on ordering or on a flush."""
    return f"test:rl:{uuid.uuid4().hex}"


async def test_it_allows_up_to_the_limit_then_refuses(limiter: RedisRateLimiter, key: str) -> None:
    for _ in range(3):
        assert (await limiter.consume(key, limit=3, window_seconds=60)).allowed

    refused = await limiter.consume(key, limit=3, window_seconds=60)

    assert refused.allowed is False
    assert 0 < refused.retry_after_seconds <= 60


async def test_concurrent_callers_cannot_exceed_the_limit(
    limiter: RedisRateLimiter, key: str
) -> None:
    """The whole reason check-and-consume is one Lua script rather than two commands."""
    decisions = await asyncio.gather(
        *(limiter.consume(key, limit=5, window_seconds=60) for _ in range(40))
    )

    assert sum(1 for decision in decisions if decision.allowed) == 5


async def test_hits_in_the_same_millisecond_are_counted_separately(
    limiter: RedisRateLimiter, client: Redis, key: str
) -> None:
    """Without a unique member suffix, hits sharing a millisecond would collapse onto one
    sorted-set entry and all but the first would go uncounted."""
    decisions = await asyncio.gather(
        *(limiter.consume(key, limit=100, window_seconds=60) for _ in range(20))
    )

    assert all(decision.allowed for decision in decisions)
    assert int(await client.zcard(key)) == 20


async def test_the_window_slides_rather_than_resetting_wholesale(
    limiter: RedisRateLimiter, key: str
) -> None:
    for _ in range(2):
        assert (await limiter.consume(key, limit=2, window_seconds=1)).allowed
    assert not (await limiter.consume(key, limit=2, window_seconds=1)).allowed

    await asyncio.sleep(1.2)

    assert (await limiter.consume(key, limit=2, window_seconds=1)).allowed


async def test_the_key_expires_on_its_own(
    limiter: RedisRateLimiter, client: Redis, key: str
) -> None:
    await limiter.consume(key, limit=5, window_seconds=30)

    assert 0 < int(await client.ttl(key)) <= 30


async def test_a_counter_keeps_its_original_expiry(cache: RedisCache, key: str) -> None:
    """The TTL is set on first write only; extending it on every hit would let a steady
    stream of attempts keep a block alive indefinitely."""
    assert await cache.increment(key, 30) == 1
    await asyncio.sleep(1.1)

    assert await cache.increment(key, 30) == 2

    remaining = await cache.ttl(key)
    assert remaining is not None
    assert remaining <= 29


async def test_ttl_is_none_for_a_key_that_is_absent(cache: RedisCache, key: str) -> None:
    assert await cache.ttl(key) is None


async def test_set_get_and_delete_round_trip(cache: RedisCache, key: str) -> None:
    await cache.set(key, "blocked", 30)
    assert await cache.get(key) == "blocked"

    await cache.delete(key)

    assert await cache.get(key) is None


async def test_deleting_nothing_is_harmless(cache: RedisCache) -> None:
    await cache.delete()


class TestOneTimeTokens:
    @pytest.fixture
    def tokens(self, client: Redis) -> RedisOneTimeTokens:
        return RedisOneTimeTokens(client)

    async def test_a_token_round_trips_once(self, tokens: RedisOneTimeTokens) -> None:
        issued = await tokens.issue(TokenPurpose.PASSWORD_RESET, "7", 60)

        assert await tokens.consume(TokenPurpose.PASSWORD_RESET, issued) == "7"
        assert await tokens.consume(TokenPurpose.PASSWORD_RESET, issued) is None

    async def test_an_expired_token_is_refused(self, tokens: RedisOneTimeTokens) -> None:
        issued = await tokens.issue(TokenPurpose.PASSWORD_RESET, "7", 1)
        await asyncio.sleep(1.2)

        assert await tokens.consume(TokenPurpose.PASSWORD_RESET, issued) is None

    async def test_a_purpose_cannot_be_crossed(self, tokens: RedisOneTimeTokens) -> None:
        issued = await tokens.issue(TokenPurpose.EMAIL_VERIFICATION, "7", 60)

        assert await tokens.consume(TokenPurpose.PASSWORD_RESET, issued) is None
        assert await tokens.consume(TokenPurpose.EMAIL_VERIFICATION, issued) == "7"

    async def test_only_a_hash_of_the_token_is_stored(
        self, tokens: RedisOneTimeTokens, client: Redis
    ) -> None:
        """A dump of the store must not yield anything a caller could redeem."""
        issued = await tokens.issue(TokenPurpose.PASSWORD_RESET, "7", 60)

        keys = [key async for key in client.scan_iter(match="ott:*")]

        assert keys and all(issued not in key for key in keys)

    async def test_concurrent_redemptions_yield_one_winner(
        self, tokens: RedisOneTimeTokens
    ) -> None:
        """GETDEL rather than GET then DEL is what makes this true."""
        issued = await tokens.issue(TokenPurpose.PASSWORD_RESET, "7", 60)

        results = await asyncio.gather(
            *(tokens.consume(TokenPurpose.PASSWORD_RESET, issued) for _ in range(20))
        )

        assert [r for r in results if r is not None] == ["7"]


async def test_usage_reads_the_window_without_recording_a_hit(
    limiter: RedisRateLimiter, key: str
) -> None:
    await limiter.consume(key, limit=5, window_seconds=60)
    await limiter.consume(key, limit=5, window_seconds=60)

    assert await limiter.usage(key, window_seconds=60) == 2
    assert await limiter.usage(key, window_seconds=60) == 2
    assert await limiter.usage(f"{key}:never", window_seconds=60) == 0


async def test_usage_forgets_hits_that_left_the_window(limiter: RedisRateLimiter, key: str) -> None:
    await limiter.consume(key, limit=5, window_seconds=1)
    await asyncio.sleep(1.1)

    assert await limiter.usage(key, window_seconds=1) == 0
