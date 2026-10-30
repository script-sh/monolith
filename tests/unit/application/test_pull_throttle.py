"""The throttle on the one endpoint with no account behind it.

Both of the ways this lets a request through are deliberate (D18), and both are the kind of
decision a later refactor silently reverses: somebody tightening "fail open" into "fail closed"
would take down every `curl … | bash` that runs through this platform, and nothing would fail
in CI to say so.
"""

from __future__ import annotations

import pytest

from src.app.application.common.ports.rate_limiter import (
    RateLimitDecision,
    RateLimiter,
    RateLimiterUnavailableError,
)
from src.app.application.playbooks.services.pull_throttle import PullThrottle
from src.app.core.errors.base import TooManyRequestsError


class Limiter(RateLimiter):
    def __init__(self, *, allowed: bool = True, retry_after: int = 30) -> None:
        self.decision = RateLimitDecision(allowed=allowed, retry_after_seconds=retry_after)
        self.keys: list[str] = []
        self.windows: list[tuple[int, int]] = []

    async def consume(self, key: str, *, limit: int, window_seconds: int) -> RateLimitDecision:
        self.keys.append(key)
        # Recorded, because a fake that discards them lets the limit and the window be
        # swapped - or dropped from the call entirely - with every assertion still green.
        self.windows.append((limit, window_seconds))
        return self.decision

    async def usage(self, key: str, *, window_seconds: int) -> int:
        return len(self.keys)


class BrokenLimiter(RateLimiter):
    async def consume(self, key: str, *, limit: int, window_seconds: int) -> RateLimitDecision:
        raise RateLimiterUnavailableError("redis is down")

    async def usage(self, key: str, *, window_seconds: int) -> int:
        raise RateLimiterUnavailableError("redis is down")


def throttle(limiter: RateLimiter) -> PullThrottle:
    return PullThrottle(limiter, limit=2, window_seconds=60)


async def test_over_the_limit_answers_with_a_retry_delay() -> None:
    with pytest.raises(TooManyRequestsError) as refused:
        await throttle(Limiter(allowed=False, retry_after=42)).check(client_ip="203.0.113.7")

    assert refused.value.retry_after_seconds == 42


async def test_the_counter_is_per_address() -> None:
    limiter = Limiter()

    await throttle(limiter).check(client_ip="203.0.113.7")
    await throttle(limiter).check(client_ip="198.51.100.9")

    assert limiter.keys == ["pull:ip:203.0.113.7", "pull:ip:198.51.100.9"]


async def test_the_configured_limit_and_window_are_the_ones_applied() -> None:
    """Swapping these two arguments, or dropping them, produces a wrong or unbounded limit
    that behaves normally until somebody tries to abuse the endpoint."""
    limiter = Limiter()

    await throttle(limiter).check(client_ip="203.0.113.7")

    assert limiter.windows == [(2, 60)]


async def test_a_limiter_outage_lets_the_pull_through() -> None:
    """Somebody's deployment runs through this URL. Our cache being unavailable is not their
    outage, and a 503 here would break a pipeline that has nothing to do with us.
    """
    await throttle(BrokenLimiter()).check(client_ip="203.0.113.7")


async def test_an_unresolved_address_is_not_counted_and_not_refused() -> None:
    """`resolve_client_ip` tells callers to fail closed, and this one deliberately does not: a
    misconfigured `TRUSTED_PROXY_HOPS` returns None for *every* request, so failing closed
    would take the whole endpoint down to protect a rate limit.
    """
    limiter = Limiter()

    await throttle(limiter).check(client_ip=None)

    assert limiter.keys == []
