"""The properties of an emailed code that only a real Redis can show.

A fake would let the atomicity claim pass while proving nothing, which is the whole risk: the
script is what stops two concurrent correct submissions both succeeding, and a fake has no
concurrency to stop.
"""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from typing import TYPE_CHECKING

import pytest
from redis.asyncio import Redis

from src.app.infrastructure.cache.redis_login_codes import RedisLoginCodes

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

pytestmark = pytest.mark.integration

KEY = b"k" * 32
BUDGET = 3
TTL = 600
OPEN = {"max_failures": 1000, "failure_window_seconds": 60}


@pytest.fixture
async def client(redis_endpoint: tuple[str, int]) -> AsyncIterator[Redis]:
    host, port = redis_endpoint
    opened: Redis = Redis(host=host, port=port, decode_responses=True)
    try:
        yield opened
    finally:
        await opened.aclose()


@pytest.fixture
def codes(client: Redis) -> RedisLoginCodes:
    return RedisLoginCodes(client, KEY)


@pytest.fixture
def subject() -> str:
    """Fresh per test, so nothing depends on ordering or on a flush."""
    return f"test-{uuid.uuid4().hex}"


def wrong(code: str) -> str:
    return "000000" if code != "000000" else "111111"


async def test_twenty_concurrent_correct_submissions_yield_exactly_one_success(
    codes: RedisLoginCodes, subject: str
) -> None:
    """Single use is the claim a link's GETDEL gives for free and a code has to earn: the
    attempt is counted, compared and consumed in one step, or two submissions that both read
    the stored value before either deletes it would both be let in."""
    code = await codes.issue(subject, TTL)

    results = await asyncio.gather(
        *(codes.redeem(subject, code, BUDGET, **OPEN) for _ in range(20))
    )

    assert results.count(True) == 1


async def test_a_correct_guess_on_the_last_allowed_attempt_still_succeeds(
    codes: RedisLoginCodes, subject: str
) -> None:
    code = await codes.issue(subject, TTL)
    assert not await codes.redeem(subject, wrong(code), BUDGET, **OPEN)
    assert not await codes.redeem(subject, wrong(code), BUDGET, **OPEN)

    assert await codes.redeem(subject, code, BUDGET, **OPEN)


async def test_once_the_budget_is_spent_the_correct_code_is_refused(
    codes: RedisLoginCodes, subject: str
) -> None:
    """This is what bounds guessing. A million possible codes, a per-IP window and a backoff
    still allow an attacker some guesses; five wrong ones destroying the code is what makes the
    chance of success a fixed 1 in 200 000 however many sources they use."""
    code = await codes.issue(subject, TTL)
    for _ in range(BUDGET):
        assert not await codes.redeem(subject, wrong(code), BUDGET, **OPEN)

    assert not await codes.redeem(subject, code, BUDGET, **OPEN)


async def test_reissuing_retires_the_old_code_and_keeps_the_tries_already_spent(
    codes: RedisLoginCodes, subject: str
) -> None:
    """W7: asking for a new code every minute must not be a way to get five fresh guesses."""
    first = await codes.issue(subject, TTL)
    for _ in range(BUDGET - 1):
        assert not await codes.redeem(subject, wrong(first), BUDGET, **OPEN)

    second = await codes.issue(subject, TTL)

    assert not await codes.redeem(subject, wrong(second), BUDGET, **OPEN)
    assert not await codes.redeem(subject, second, BUDGET, **OPEN)


async def test_wrong_guesses_across_codes_stop_all_redeeming_until_the_window_ends(
    codes: RedisLoginCodes, client: Redis, subject: str
) -> None:
    """An attacker who lets each code die and asks for the next gets a fresh per-code budget
    every time; the per-account ceiling is what bounds the whole attack."""
    ceiling = {"max_failures": 4, "failure_window_seconds": 60}
    for _ in range(2):
        code = await codes.issue(subject, TTL)
        for _ in range(BUDGET):
            await codes.redeem(subject, wrong(code), BUDGET, **ceiling)
        if await client.exists(f"otp:{subject}"):
            await client.delete(f"otp:{subject}")
    fresh = await codes.issue(subject, TTL)

    assert not await codes.redeem(subject, fresh, BUDGET, **ceiling)
    assert 0 < await client.ttl(f"otp:fail:{subject}") <= 60


async def test_the_stored_value_is_neither_the_code_nor_a_plain_hash_of_it(
    codes: RedisLoginCodes, client: Redis, subject: str
) -> None:
    """An unkeyed hash of a number below a million is reversed by a loop of a million hashes, so
    storing one would protect nothing in a dump. The value must not be derivable without the key."""
    code = await codes.issue(subject, TTL)

    stored = await client.hget(f"otp:{subject}", "h")

    assert stored is not None
    assert stored not in {code, hashlib.sha256(code.encode()).hexdigest()}
    assert code not in str(await client.hgetall(f"otp:{subject}"))


async def test_a_code_expires(codes: RedisLoginCodes, client: Redis, subject: str) -> None:
    await codes.issue(subject, TTL)

    remaining = await client.ttl(f"otp:{subject}")

    assert 0 < remaining <= TTL


async def test_a_code_for_one_subject_is_not_redeemable_for_another(
    codes: RedisLoginCodes, subject: str
) -> None:
    """Held by two independent mechanisms - the key is per subject, and the subject is inside
    the MAC - so removing either alone leaves this green. It reds only with both gone, which is
    the point: it is the property that must survive a refactor of either one.
    """
    code = await codes.issue(subject, TTL)

    assert not await codes.redeem(f"{subject}-other", code, BUDGET, **OPEN)
    assert await codes.redeem(subject, code, BUDGET, **OPEN)
