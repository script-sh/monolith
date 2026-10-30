from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from src.app.application.users.use_cases.register_user import RegisterUser
from src.app.domain.users.errors.user_errors import (
    EmailAlreadyTakenError,
    InvalidEmailError,
    InvalidUsernameError,
    UsernameAlreadyTakenError,
    UsernameReservedError,
    WeakPasswordError,
)
from src.app.domain.users.value_objects.email import Email
from src.app.domain.users.value_objects.password import RawPassword
from src.app.domain.users.value_objects.username import Username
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


async def test_it_returns_a_usable_session(register: RegisterUser) -> None:
    session = await register.execute("user@example.com", PASSWORD, username="handle1")

    assert session.access_token
    assert session.refresh_token
    assert session.access_token != session.refresh_token
    assert session.expires_in == 900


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
    async def test_the_email_is_stored_lowercased(
        self, register: RegisterUser, users: FakeUserRepository
    ) -> None:
        await register.execute("  User@Example.COM ", PASSWORD, username="handle5")

        assert users.rows[0].email == Email("user@example.com")

    async def test_the_username_is_stored_casefolded(
        self, register: RegisterUser, users: FakeUserRepository
    ) -> None:
        await register.execute("user@example.com", PASSWORD, username=" MaRaT ")

        assert users.rows[0].username == Username("marat")

    async def test_a_differently_cased_duplicate_is_still_a_duplicate(
        self, register: RegisterUser
    ) -> None:
        await register.execute("user@example.com", PASSWORD, username="handle6")

        with pytest.raises(EmailAlreadyTakenError):
            await register.execute("USER@EXAMPLE.COM", PASSWORD, username="handle7")


class TestConflicts:
    async def test_a_duplicate_email_is_rejected(self, register: RegisterUser) -> None:
        await register.execute("user@example.com", PASSWORD, username="handle8")

        with pytest.raises(EmailAlreadyTakenError):
            await register.execute("user@example.com", PASSWORD, username="handle9")

    async def test_a_duplicate_username_is_rejected(self, register: RegisterUser) -> None:
        await register.execute("first@example.com", PASSWORD, username="marat")

        with pytest.raises(UsernameAlreadyTakenError):
            await register.execute("second@example.com", PASSWORD, username="marat")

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

    async def test_two_users_may_both_omit_a_username(self, register: RegisterUser) -> None:
        await register.execute("first@example.com", PASSWORD, username="handle12")

        session = await register.execute("second@example.com", PASSWORD, username="handle13")

        assert session.access_token


class TestRejectedInput:
    @pytest.mark.parametrize("email", ["", "no-at-sign", "user@", f"{'a' * 60}@example.com"])
    async def test_a_bad_email_is_a_validation_error(
        self, register: RegisterUser, email: str
    ) -> None:
        with pytest.raises(InvalidEmailError):
            await register.execute(email, PASSWORD, username="handle14")

    @pytest.mark.parametrize("password", ["", "short", "a" * 73, "é" * 37])
    async def test_a_bad_password_is_a_validation_error(
        self, register: RegisterUser, password: str
    ) -> None:
        with pytest.raises(WeakPasswordError):
            await register.execute("user@example.com", password, username="handle15")

    @pytest.mark.parametrize("username", ["ab", "a" * 51, "has space", "has.dot"])
    async def test_a_bad_username_is_a_validation_error(
        self, register: RegisterUser, username: str
    ) -> None:
        with pytest.raises(InvalidUsernameError):
            await register.execute("user@example.com", PASSWORD, username=username)

    async def test_invalid_input_never_reaches_the_repository(
        self, register: RegisterUser, users: FakeUserRepository, unit_of_work: FakeUnitOfWork
    ) -> None:
        with pytest.raises(WeakPasswordError):
            await register.execute("user@example.com", "short", username="handle16")

        assert users.rows == []
        assert unit_of_work.commits == 0

    @pytest.mark.parametrize("username", ["", "   ", "12345", "a--b", "-ab"])
    async def test_a_malformed_username_is_refused(
        self, register: RegisterUser, users: FakeUserRepository, username: str
    ) -> None:
        """The handle is mandatory now, so there is no "absent" to fall back to: an empty,
        all-digit or malformed one has to be rejected outright."""
        with pytest.raises(InvalidUsernameError):
            await register.execute("user@example.com", PASSWORD, username=username)

        assert users.rows == []

    @pytest.mark.parametrize("username", ["admin", "pull", "ghost", "shell"])
    async def test_a_reserved_username_is_refused_as_unavailable(
        self, register: RegisterUser, users: FakeUserRepository, username: str
    ) -> None:
        """A different answer from a malformed one, on purpose: the handle is well-formed and
        simply kept by the platform, which is the same kind of answer as taken or retired."""
        with pytest.raises(UsernameReservedError):
            await register.execute("user@example.com", PASSWORD, username=username)

        assert users.rows == []


async def test_the_work_is_committed_once(
    register: RegisterUser, unit_of_work: FakeUnitOfWork
) -> None:
    await register.execute("user@example.com", PASSWORD, username="handle17")

    assert unit_of_work.commits == 1
