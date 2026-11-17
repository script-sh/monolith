from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from src.app.application.users.use_cases.register_user import RegisterUser
from src.app.domain.users.errors.user_errors import (
    EmailAlreadyTakenError,
    InvalidEmailError,
    InvalidUsernameError,
    UsernameReservedError,
    WeakPasswordError,
)
from src.app.domain.users.value_objects.password import RawPassword
from tests.unit.application.workspace_fakes import FakeWorkspaceRepository

if TYPE_CHECKING:
    from src.app.application.users.services.account_mailer import AccountMailer
    from src.app.application.users.services.auth_throttle import AuthThrottle
    from src.app.application.users.services.session_issuer import SessionIssuer
    from src.app.application.users.services.username_policy import UsernamePolicy
    from tests.unit.application.fakes import (
        FakePasswordHasher,
        FakeRefreshTokenRepository,
        FakeUnitOfWork,
        FakeUserRepository,
    )

PASSWORD = "correct-horse"


@pytest.fixture
def register(
    users: FakeUserRepository,
    hasher: FakePasswordHasher,
    sessions: SessionIssuer,
    throttle: AuthThrottle,
    mailer: AccountMailer,
    usernames: UsernamePolicy,
    unit_of_work: FakeUnitOfWork,
) -> RegisterUser:
    return RegisterUser(
        users,
        hasher,
        sessions,
        throttle,
        mailer,
        usernames,
        FakeWorkspaceRepository(),
        unit_of_work,
    )


async def test_the_password_is_hashed_rather_than_stored(
    register: RegisterUser, users: FakeUserRepository, hasher: FakePasswordHasher
) -> None:
    await register.execute("user@example.com", PASSWORD, username="handle2")

    stored = users.rows[0].password_hash
    assert stored is not None
    assert stored.value != PASSWORD
    assert await hasher.verify(RawPassword(PASSWORD), stored) is True


async def test_the_refresh_token_is_persisted_for_revocation(
    register: RegisterUser, refresh_tokens: FakeRefreshTokenRepository
) -> None:
    await register.execute("user@example.com", PASSWORD, username="handle3")

    assert len(refresh_tokens.rows) == 1


async def test_a_password_signup_is_not_email_verified(
    register: RegisterUser, users: FakeUserRepository
) -> None:
    """Phase 4 OAuth linking reads this; nothing here proves the address is owned."""
    await register.execute("user@example.com", PASSWORD, username="handle4")

    assert users.rows[0].email_verified_at is None


class TestNormalization:
    async def test_a_differently_cased_duplicate_is_still_a_duplicate(
        self, register: RegisterUser
    ) -> None:
        await register.execute("user@example.com", PASSWORD, username="handle6")

        with pytest.raises(EmailAlreadyTakenError):
            await register.execute("USER@EXAMPLE.COM", PASSWORD, username="handle7")


class TestConflicts:
    async def test_a_conflict_leaves_nothing_behind(
        self,
        register: RegisterUser,
        users: FakeUserRepository,
        refresh_tokens: FakeRefreshTokenRepository,
        unit_of_work: FakeUnitOfWork,
    ) -> None:
        """No second user, no session, and no commit for the failed attempt."""
        await register.execute("user@example.com", PASSWORD, username="handle10")
        commits_before = unit_of_work.commits

        with pytest.raises(EmailAlreadyTakenError):
            await register.execute("user@example.com", PASSWORD, username="handle11")

        assert len(users.rows) == 1
        assert len(refresh_tokens.rows) == 1
        assert unit_of_work.commits == commits_before


class TestRejectedInput:
    async def test_a_bad_email_is_a_validation_error(self, register: RegisterUser) -> None:
        with pytest.raises(InvalidEmailError):
            await register.execute("no-at-sign", PASSWORD, username="handle14")

    async def test_a_bad_password_is_a_validation_error(self, register: RegisterUser) -> None:
        with pytest.raises(WeakPasswordError):
            await register.execute("user@example.com", "é" * 37, username="handle15")

    async def test_invalid_input_never_reaches_the_repository(
        self, register: RegisterUser, users: FakeUserRepository, unit_of_work: FakeUnitOfWork
    ) -> None:
        with pytest.raises(WeakPasswordError):
            await register.execute("user@example.com", "short", username="handle16")

        assert users.rows == []
        assert unit_of_work.commits == 0

    async def test_a_malformed_username_is_refused(
        self, register: RegisterUser, users: FakeUserRepository
    ) -> None:
        """The handle is mandatory now, so there is no "absent" to fall back to: an empty,
        all-digit or malformed one has to be rejected outright."""
        with pytest.raises(InvalidUsernameError):
            await register.execute("user@example.com", PASSWORD, username="")

        assert users.rows == []

    async def test_a_reserved_username_is_refused_as_unavailable(
        self, register: RegisterUser, users: FakeUserRepository
    ) -> None:
        """A different answer from a malformed one, on purpose: the handle is well-formed and
        simply kept by the platform, which is the same kind of answer as taken or retired."""
        with pytest.raises(UsernameReservedError):
            await register.execute("user@example.com", PASSWORD, username="admin")

        assert users.rows == []
