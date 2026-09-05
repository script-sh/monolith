"""The endpoint is an oracle by design, so the tests are mostly about its limits."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest

from src.app.application.users.use_cases.check_email import CheckEmail
from src.app.core.errors.base import ServiceUnavailableError, TooManyRequestsError
from src.app.domain.users.entities.user import User
from src.app.domain.users.errors.user_errors import InvalidEmailError
from src.app.domain.users.value_objects.email import Email
from src.app.domain.users.value_objects.password import PasswordHash

if TYPE_CHECKING:
    from src.app.application.users.services.auth_throttle import AuthThrottle
    from src.app.core.config.settings import ThrottleSettings
    from tests.unit.application.fakes import FakeRateLimiter, FakeUserRepository

EMAIL = "user@example.com"
REGISTERED_AT = datetime(2026, 7, 25, 12, 0, tzinfo=UTC)


@pytest.fixture
def check_email(users: FakeUserRepository, throttle: AuthThrottle) -> CheckEmail:
    return CheckEmail(users, throttle)


async def store_user(users: FakeUserRepository, email: str = EMAIL) -> User:
    return await users.add(
        User.register(
            email=Email(email),
            password_hash=PasswordHash("hashed"),
            registered_at=REGISTERED_AT,
        )
    )


async def test_a_known_address_exists(check_email: CheckEmail, users: FakeUserRepository) -> None:
    await store_user(users)

    assert await check_email.execute(EMAIL) is True


async def test_an_unknown_address_does_not(check_email: CheckEmail) -> None:
    assert await check_email.execute("nobody@example.com") is False


@pytest.mark.parametrize("variant", ["USER@EXAMPLE.COM", "  user@example.com  "])
async def test_it_matches_the_way_registration_will(
    check_email: CheckEmail, users: FakeUserRepository, variant: str
) -> None:
    """Answering False for a case variant would send the user to a signup that then 409s."""
    await store_user(users)

    assert await check_email.execute(variant) is True


async def test_a_deactivated_account_still_counts_as_taken(
    check_email: CheckEmail, users: FakeUserRepository
) -> None:
    """Registering over one is refused, so reporting it free would strand the user."""
    stored = await store_user(users)
    stored.soft_delete(REGISTERED_AT)

    assert await check_email.execute(EMAIL) is True


@pytest.mark.parametrize("email", ["", "   ", "not-an-email", "user@", f"{'a' * 70}@x.com"])
async def test_a_malformed_address_is_a_validation_error(
    check_email: CheckEmail, email: str
) -> None:
    with pytest.raises(InvalidEmailError) as exc_info:
        await check_email.execute(email)

    assert [f.field for f in exc_info.value.fields] == ["email"]


class TestThrottling:
    async def test_it_is_rate_limited(
        self, check_email: CheckEmail, throttle_settings: ThrottleSettings
    ) -> None:
        for _ in range(throttle_settings.email_probe_per_ip):
            await check_email.execute("someone@example.com", client_ip="10.0.0.1")

        with pytest.raises(TooManyRequestsError):
            await check_email.execute("someone@example.com", client_ip="10.0.0.1")

    async def test_it_fails_closed_when_the_limiter_is_down(
        self, check_email: CheckEmail, limiter: FakeRateLimiter
    ) -> None:
        """An unmetered oracle is an address-harvesting API, so no limiter means no answer."""
        limiter.unavailable = True

        with pytest.raises(ServiceUnavailableError):
            await check_email.execute(EMAIL, client_ip="10.0.0.1")
