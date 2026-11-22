from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from src.app.application.users.services.auth_throttle import AuthThrottle
from src.app.core.config.settings import ThrottleSettings
from src.app.core.errors.base import ServiceUnavailableError, TooManyRequestsError
from src.app.domain.users.value_objects.email import Email

if TYPE_CHECKING:
    from tests.unit.application.fakes import FakeCache, FakeRateLimiter

IP = "203.0.113.9"
EMAIL = Email("user@example.com")


def build(
    limiter: FakeRateLimiter,
    cache: FakeCache,
    *,
    require_client_ip: bool = False,
    **overrides: int,
) -> AuthThrottle:
    """model_validate rather than the constructor, so the environment cannot leak in and
    every unspecified limit is the documented default."""
    settings = ThrottleSettings.model_validate(overrides)
    return AuthThrottle(limiter, cache, settings, require_client_ip=require_client_ip)


async def test_one_login_past_the_ip_limit_is_refused(
    limiter: FakeRateLimiter, cache: FakeCache
) -> None:
    throttle = build(limiter, cache, LOGIN_RATE_LIMIT_PER_IP=3)
    for _ in range(3):
        await throttle.check_login(client_ip=IP, email=EMAIL)

    with pytest.raises(TooManyRequestsError) as exc_info:
        await throttle.check_login(client_ip=IP, email=EMAIL)

    assert exc_info.value.retry_after_seconds == limiter.retry_after_seconds


async def test_separate_addresses_do_not_share_an_ip_budget(
    limiter: FakeRateLimiter, cache: FakeCache
) -> None:
    throttle = build(limiter, cache, LOGIN_RATE_LIMIT_PER_IP=1)
    await throttle.check_login(client_ip=IP, email=EMAIL)

    await throttle.check_login(client_ip="198.51.100.4", email=EMAIL)


async def test_the_account_block_engages_on_the_configured_failure(
    limiter: FakeRateLimiter, cache: FakeCache
) -> None:
    throttle = build(limiter, cache, LOGIN_MAX_ACCOUNT_FAILURES=3)
    for _ in range(2):
        await throttle.record_login_failure(email=EMAIL, client_ip=IP)

    await throttle.check_login(client_ip=IP, email=EMAIL)

    await throttle.record_login_failure(email=EMAIL, client_ip=IP)
    with pytest.raises(TooManyRequestsError):
        await throttle.check_login(client_ip=IP, email=EMAIL)


async def test_the_penalty_doubles_and_then_caps(
    limiter: FakeRateLimiter, cache: FakeCache
) -> None:
    throttle = build(
        limiter,
        cache,
        LOGIN_MAX_ACCOUNT_FAILURES=1,
        LOGIN_BACKOFF_BASE_SECONDS=1,
        LOGIN_BACKOFF_MAX_SECONDS=8,
    )
    penalties = []
    for _ in range(6):
        await throttle.record_login_failure(email=EMAIL, client_ip=IP)
        block = next(key for key in cache.expiries if key.startswith("authn:login:block:"))
        penalties.append(cache.expiries[block])

    assert penalties == [1, 2, 4, 8, 8, 8]


async def test_a_successful_login_clears_the_failures_and_the_block(
    limiter: FakeRateLimiter, cache: FakeCache
) -> None:
    throttle = build(limiter, cache, LOGIN_MAX_ACCOUNT_FAILURES=1)
    await throttle.record_login_failure(email=EMAIL, client_ip=IP)

    await throttle.clear_login_failures(email=EMAIL, client_ip=IP)

    assert cache.values == {}
    await throttle.check_login(client_ip=IP, email=EMAIL)


async def test_case_and_whitespace_variants_share_one_account_bucket(
    limiter: FakeRateLimiter, cache: FakeCache
) -> None:
    """Keying on the raw request string would let case alone defeat the account limit."""
    throttle = build(limiter, cache, LOGIN_MAX_ACCOUNT_FAILURES=2)
    await throttle.record_login_failure(email=Email("User@Example.com"), client_ip=IP)
    await throttle.record_login_failure(email=Email("  USER@EXAMPLE.COM  "), client_ip=IP)

    with pytest.raises(TooManyRequestsError):
        await throttle.check_login(client_ip=IP, email=EMAIL)


async def test_no_raw_address_reaches_the_keyspace(
    limiter: FakeRateLimiter, cache: FakeCache
) -> None:
    throttle = build(limiter, cache)
    await throttle.record_login_failure(email=EMAIL, client_ip=IP)

    assert not any("user@example.com" in key for key in cache.values)


async def test_a_failure_is_recorded_for_an_address_that_does_not_exist(
    limiter: FakeRateLimiter, cache: FakeCache
) -> None:
    """Otherwise reaching a 429 would prove the address is registered."""
    throttle = build(limiter, cache, LOGIN_MAX_ACCOUNT_FAILURES=1)

    await throttle.record_login_failure(email=Email("nobody@example.com"), client_ip=IP)

    with pytest.raises(TooManyRequestsError):
        await throttle.check_login(client_ip=IP, email=Email("nobody@example.com"))


async def test_a_malformed_address_still_consumes_the_ip_budget(
    limiter: FakeRateLimiter, cache: FakeCache
) -> None:
    throttle = build(limiter, cache, LOGIN_RATE_LIMIT_PER_IP=1)
    await throttle.check_login(client_ip=IP, email=None)

    with pytest.raises(TooManyRequestsError):
        await throttle.check_login(client_ip=IP, email=None)


async def test_register_and_login_budgets_are_independent(
    limiter: FakeRateLimiter, cache: FakeCache
) -> None:
    throttle = build(limiter, cache, LOGIN_RATE_LIMIT_PER_IP=1, REGISTER_RATE_LIMIT_PER_IP=1)
    await throttle.check_login(client_ip=IP, email=EMAIL)

    await throttle.check_register(client_ip=IP)


async def test_an_unresolved_ip_is_skipped_when_no_proxy_is_configured(
    limiter: FakeRateLimiter, cache: FakeCache
) -> None:
    throttle = build(limiter, cache, require_client_ip=False, LOGIN_RATE_LIMIT_PER_IP=1)

    for _ in range(3):
        await throttle.check_login(client_ip=None, email=EMAIL)

    assert limiter.hits == {}


@pytest.mark.parametrize("check", ["check_login", "check_register"])
async def test_an_unresolved_ip_behind_a_proxy_is_refused(
    limiter: FakeRateLimiter, cache: FakeCache, check: str
) -> None:
    """A configured proxy always sets the header, so its absence is a misconfiguration
    that must not silently disable the limit."""
    throttle = build(limiter, cache, require_client_ip=True)
    arguments = {"client_ip": None} | ({"email": EMAIL} if check == "check_login" else {})

    with pytest.raises(ServiceUnavailableError):
        await getattr(throttle, check)(**arguments)


async def test_a_refresh_survives_an_unresolved_ip_behind_a_proxy(
    limiter: FakeRateLimiter, cache: FakeCache
) -> None:
    throttle = build(limiter, cache, require_client_ip=True)

    await throttle.check_refresh(client_ip=None)


@pytest.mark.parametrize("check", ["check_login", "check_register"])
async def test_login_and_register_fail_closed_when_the_limiter_is_down(
    limiter: FakeRateLimiter, cache: FakeCache, check: str
) -> None:
    throttle = build(limiter, cache)
    limiter.unavailable = True
    arguments = {"client_ip": IP} | ({"email": EMAIL} if check == "check_login" else {})

    with pytest.raises(ServiceUnavailableError):
        await getattr(throttle, check)(**arguments)


async def test_login_fails_closed_when_only_the_cache_is_down(
    limiter: FakeRateLimiter, cache: FakeCache
) -> None:
    throttle = build(limiter, cache)
    cache.unavailable = True

    with pytest.raises(ServiceUnavailableError):
        await throttle.check_login(client_ip=IP, email=EMAIL)


async def test_a_refresh_fails_open_when_the_limiter_is_down(
    limiter: FakeRateLimiter, cache: FakeCache
) -> None:
    throttle = build(limiter, cache)
    limiter.unavailable = True

    await throttle.check_refresh(client_ip=IP)


async def test_recording_and_clearing_are_best_effort(
    limiter: FakeRateLimiter, cache: FakeCache
) -> None:
    """A dead cache must not turn a failed login into a 503, nor a successful one."""
    throttle = build(limiter, cache)
    cache.unavailable = True

    await throttle.record_login_failure(email=EMAIL, client_ip=IP)
    await throttle.clear_login_failures(email=EMAIL, client_ip=IP)


async def test_a_strangers_failures_block_their_own_address_and_not_the_owners(
    limiter: FakeRateLimiter, cache: FakeCache
) -> None:
    """W6: the block used to be per account, so five wrong passwords from anywhere locked the
    owner out of their own account for as long as the stranger kept it up."""
    throttle = build(limiter, cache, LOGIN_MAX_ACCOUNT_FAILURES=3)
    for _ in range(3):
        await throttle.record_login_failure(email=EMAIL, client_ip="198.51.100.66")

    with pytest.raises(TooManyRequestsError):
        await throttle.check_login(client_ip="198.51.100.66", email=EMAIL)
    await throttle.check_login(client_ip=IP, email=EMAIL)


async def test_guesses_spread_over_many_addresses_still_meet_the_looser_account_cap(
    limiter: FakeRateLimiter, cache: FakeCache
) -> None:
    throttle = build(
        limiter, cache, LOGIN_MAX_ACCOUNT_FAILURES=3, LOGIN_MAX_GLOBAL_ACCOUNT_FAILURES=6
    )
    for number in range(6):
        await throttle.record_login_failure(email=EMAIL, client_ip=f"198.51.100.{number}")

    with pytest.raises(TooManyRequestsError):
        await throttle.check_login(client_ip=IP, email=EMAIL)


async def test_a_correct_login_resets_the_accounts_overall_count(
    limiter: FakeRateLimiter, cache: FakeCache
) -> None:
    throttle = build(
        limiter, cache, LOGIN_MAX_ACCOUNT_FAILURES=3, LOGIN_MAX_GLOBAL_ACCOUNT_FAILURES=4
    )
    for number in range(3):
        await throttle.record_login_failure(email=EMAIL, client_ip=f"198.51.100.{number}")

    await throttle.clear_login_failures(email=EMAIL, client_ip=IP)
    for number in range(3):
        await throttle.record_login_failure(email=EMAIL, client_ip=f"198.51.101.{number}")

    await throttle.check_login(client_ip=IP, email=EMAIL)
