from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest

from src.app.application.users.dto.session_dto import SessionDTO
from src.app.application.users.use_cases.authenticate_user import AuthenticateUser
from src.app.domain.users.entities.user import User
from src.app.domain.users.errors.user_errors import InvalidCredentialsError
from src.app.domain.users.value_objects.email import Email
from src.app.domain.users.value_objects.password import PasswordHash

if TYPE_CHECKING:
    from src.app.application.users.services.account_mailer import AccountMailer
    from src.app.application.users.services.auth_throttle import AuthThrottle
    from src.app.application.users.services.second_factor import SecondFactor
    from tests.unit.application.fakes import (
        FakePasswordHasher,
        FakeRefreshTokenRepository,
        FakeUnitOfWork,
        FakeUserRepository,
    )

EMAIL = "user@example.com"
PASSWORD = "correct-horse"
REGISTERED_AT = datetime(2026, 7, 25, 12, 0, tzinfo=UTC)


@pytest.fixture
def login(
    users: FakeUserRepository,
    hasher: FakePasswordHasher,
    second_factor: SecondFactor,
    throttle: AuthThrottle,
    mailer: AccountMailer,
    unit_of_work: FakeUnitOfWork,
) -> AuthenticateUser:
    return AuthenticateUser(users, hasher, second_factor, throttle, mailer, unit_of_work)


async def store_user(
    users: FakeUserRepository,
    email: str = EMAIL,
    password: str | None = PASSWORD,
    deleted: bool = False,
) -> User:
    user = User.register(
        email=Email(email),
        password_hash=PasswordHash(f"hashed:{password}") if password else PasswordHash("unused"),
        registered_at=REGISTERED_AT,
    )
    if password is None:
        user.password_hash = None
    if deleted:
        user.soft_delete(REGISTERED_AT)
    return await users.add(user)


async def test_correct_credentials_return_a_session(
    login: AuthenticateUser, users: FakeUserRepository
) -> None:
    await store_user(users)

    session = await login.execute(EMAIL, PASSWORD)

    assert isinstance(session, SessionDTO)
    assert session.access_token
    assert session.refresh_token


async def test_login_is_case_insensitive(
    login: AuthenticateUser, users: FakeUserRepository
) -> None:
    await store_user(users)

    assert await login.execute("USER@EXAMPLE.COM", PASSWORD)


class TestEnumerationBlindness:
    """Every rejection must be the same error *and* cost a hash verification, or the
    response - or its timing - reveals which accounts exist."""

    async def test_a_wrong_password_is_rejected(
        self, login: AuthenticateUser, users: FakeUserRepository
    ) -> None:
        await store_user(users)

        with pytest.raises(InvalidCredentialsError):
            await login.execute(EMAIL, "wrong-horse")

    async def test_an_unknown_email_raises_the_same_error(self, login: AuthenticateUser) -> None:
        with pytest.raises(InvalidCredentialsError):
            await login.execute("nobody@example.com", PASSWORD)

    async def test_an_unknown_email_still_costs_a_verification(
        self, login: AuthenticateUser, hasher: FakePasswordHasher
    ) -> None:
        with pytest.raises(InvalidCredentialsError):
            await login.execute("nobody@example.com", PASSWORD)

        assert hasher.dummy_calls == 1

    async def test_a_passwordless_account_behaves_identically(
        self, login: AuthenticateUser, users: FakeUserRepository, hasher: FakePasswordHasher
    ) -> None:
        """Future OAuth and OTP accounts have no password_hash."""
        await store_user(users, password=None)

        with pytest.raises(InvalidCredentialsError):
            await login.execute(EMAIL, PASSWORD)

        assert hasher.dummy_calls == 1

    async def test_a_soft_deleted_user_cannot_log_in(
        self, login: AuthenticateUser, users: FakeUserRepository, hasher: FakePasswordHasher
    ) -> None:
        await store_user(users, deleted=True)

        with pytest.raises(InvalidCredentialsError):
            await login.execute(EMAIL, PASSWORD)

        assert hasher.dummy_calls == 1

    @pytest.mark.parametrize("email", ["", "not-an-email", "user@"])
    async def test_a_malformed_email_is_401_not_422(
        self, login: AuthenticateUser, hasher: FakePasswordHasher, email: str
    ) -> None:
        """A 422 here would tell an attacker which addresses are worth trying."""
        with pytest.raises(InvalidCredentialsError):
            await login.execute(email, PASSWORD)

        assert hasher.dummy_calls == 1

    @pytest.mark.parametrize("password", ["", "short", "a" * 73])
    async def test_an_out_of_bounds_password_is_401_not_422(
        self, login: AuthenticateUser, users: FakeUserRepository, password: str
    ) -> None:
        await store_user(users)

        with pytest.raises(InvalidCredentialsError):
            await login.execute(EMAIL, password)

    async def test_every_failure_carries_an_identical_message(
        self, login: AuthenticateUser, users: FakeUserRepository
    ) -> None:
        await store_user(users, email="known@example.com")
        messages = set()

        for email, password in [
            ("known@example.com", "wrong-horse"),
            ("unknown@example.com", PASSWORD),
            ("malformed", PASSWORD),
        ]:
            with pytest.raises(InvalidCredentialsError) as exc_info:
                await login.execute(email, password)
            messages.add((exc_info.value.code, exc_info.value.message))

        assert len(messages) == 1


class TestSideEffects:
    async def test_a_failed_login_issues_no_session(
        self,
        login: AuthenticateUser,
        users: FakeUserRepository,
        refresh_tokens: FakeRefreshTokenRepository,
        unit_of_work: FakeUnitOfWork,
    ) -> None:
        await store_user(users)

        with pytest.raises(InvalidCredentialsError):
            await login.execute(EMAIL, "wrong-horse")

        assert refresh_tokens.rows == {}
        assert unit_of_work.commits == 0

    async def test_logging_in_twice_leaves_both_sessions_active(
        self,
        login: AuthenticateUser,
        users: FakeUserRepository,
        refresh_tokens: FakeRefreshTokenRepository,
    ) -> None:
        """Two devices; logging in on one must not sign the other out."""
        user = await store_user(users)
        assert user.id is not None

        first = await login.execute(EMAIL, PASSWORD)
        second = await login.execute(EMAIL, PASSWORD)

        assert isinstance(first, SessionDTO)
        assert isinstance(second, SessionDTO)
        assert first.refresh_token != second.refresh_token
        assert refresh_tokens.active_count(user.id) == 2
