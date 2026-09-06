from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest

from src.app.application.users.use_cases.get_user import GetUser
from src.app.application.users.use_cases.logout import Logout
from src.app.application.users.use_cases.logout_everywhere import LogoutEverywhere
from src.app.domain.users.entities.user import User
from src.app.domain.users.errors.user_errors import UserNotFoundError
from src.app.domain.users.value_objects.email import Email
from src.app.domain.users.value_objects.password import PasswordHash
from src.app.domain.users.value_objects.user_id import UserId

if TYPE_CHECKING:
    from src.app.application.users.services.access_revoker import AccessRevoker
    from src.app.application.users.services.session_issuer import SessionIssuer
    from src.app.infrastructure.security.jwt_provider import JwtTokenService
    from tests.unit.application.fakes import (
        FakeRefreshTokenRepository,
        FakeUnitOfWork,
        FakeUserRepository,
    )

USER_ID = UserId(1)
REGISTERED_AT = datetime(2026, 7, 25, 12, 0, tzinfo=UTC)


@pytest.fixture
def logout(
    tokens: JwtTokenService,
    refresh_tokens: FakeRefreshTokenRepository,
    access_revoker: AccessRevoker,
    unit_of_work: FakeUnitOfWork,
) -> Logout:
    return Logout(tokens, refresh_tokens, access_revoker, unit_of_work)


@pytest.fixture
def logout_everywhere(
    refresh_tokens: FakeRefreshTokenRepository,
    access_revoker: AccessRevoker,
    unit_of_work: FakeUnitOfWork,
) -> LogoutEverywhere:
    return LogoutEverywhere(refresh_tokens, access_revoker, unit_of_work)


class TestLogout:
    async def test_it_revokes_the_presented_session(
        self,
        logout: Logout,
        sessions: SessionIssuer,
        refresh_tokens: FakeRefreshTokenRepository,
    ) -> None:
        issued = await sessions.issue(USER_ID)

        await logout.execute(issued.refresh_token)

        assert refresh_tokens.active_count(USER_ID) == 0

    async def test_it_leaves_other_devices_signed_in(
        self,
        logout: Logout,
        sessions: SessionIssuer,
        refresh_tokens: FakeRefreshTokenRepository,
    ) -> None:
        phone = await sessions.issue(USER_ID)
        await sessions.issue(USER_ID)

        await logout.execute(phone.refresh_token)

        assert refresh_tokens.active_count(USER_ID) == 1

    async def test_logging_out_twice_is_not_an_error(
        self, logout: Logout, sessions: SessionIssuer
    ) -> None:
        """The endpoint answers 204 either way; the intent is already satisfied."""
        issued = await sessions.issue(USER_ID)
        await logout.execute(issued.refresh_token)

        await logout.execute(issued.refresh_token)

    @pytest.mark.parametrize("token", ["", "garbage", "a.b.c"])
    async def test_a_malformed_token_is_not_an_error(self, logout: Logout, token: str) -> None:
        await logout.execute(token)

    async def test_an_access_token_is_ignored_rather_than_honoured(
        self,
        logout: Logout,
        tokens: JwtTokenService,
        sessions: SessionIssuer,
        refresh_tokens: FakeRefreshTokenRepository,
    ) -> None:
        """It must not revoke anything, since the wrong token type proves nothing."""
        await sessions.issue(USER_ID)

        await logout.execute(tokens.issue_access(USER_ID).token)

        assert refresh_tokens.active_count(USER_ID) == 1

    async def test_a_malformed_token_is_not_committed(
        self, logout: Logout, unit_of_work: FakeUnitOfWork
    ) -> None:
        await logout.execute("garbage")

        assert unit_of_work.commits == 0


class TestLogoutEverywhere:
    async def test_it_ends_every_session(
        self,
        logout_everywhere: LogoutEverywhere,
        sessions: SessionIssuer,
        refresh_tokens: FakeRefreshTokenRepository,
    ) -> None:
        for _ in range(3):
            await sessions.issue(USER_ID)

        assert await logout_everywhere.execute(USER_ID) == 3
        assert refresh_tokens.active_count(USER_ID) == 0

    async def test_it_spares_other_users(
        self,
        logout_everywhere: LogoutEverywhere,
        sessions: SessionIssuer,
        refresh_tokens: FakeRefreshTokenRepository,
    ) -> None:
        bystander = UserId(2)
        await sessions.issue(USER_ID)
        await sessions.issue(bystander)

        await logout_everywhere.execute(USER_ID)

        assert refresh_tokens.active_count(bystander) == 1

    async def test_a_user_with_no_sessions_is_not_an_error(
        self, logout_everywhere: LogoutEverywhere
    ) -> None:
        assert await logout_everywhere.execute(USER_ID) == 0

    async def test_a_second_sweep_ends_nothing(
        self, logout_everywhere: LogoutEverywhere, sessions: SessionIssuer
    ) -> None:
        await sessions.issue(USER_ID)
        await logout_everywhere.execute(USER_ID)

        assert await logout_everywhere.execute(USER_ID) == 0


class TestGetUser:
    async def test_it_returns_the_stored_identity(self, users: FakeUserRepository) -> None:
        stored = await users.add(
            User.register(
                email=Email("user@example.com"),
                password_hash=PasswordHash("hashed"),
                registered_at=REGISTERED_AT,
            )
        )
        assert stored.id is not None

        dto = await GetUser(users).execute(stored.id)

        assert dto.email == "user@example.com"
        assert dto.username is None
        assert dto.email_verified_at is None
        assert dto.created_at == REGISTERED_AT

    async def test_the_dto_carries_no_password_hash(self, users: FakeUserRepository) -> None:
        """A leaked hash is offline-crackable, so it must not reach the presentation layer."""
        stored = await users.add(
            User.register(
                email=Email("user@example.com"),
                password_hash=PasswordHash("hashed:secret"),
                registered_at=REGISTERED_AT,
            )
        )
        assert stored.id is not None

        dto = await GetUser(users).execute(stored.id)

        assert "secret" not in str(dto)
        assert not hasattr(dto, "password_hash")

    async def test_an_unknown_id_is_not_found(self, users: FakeUserRepository) -> None:
        with pytest.raises(UserNotFoundError):
            await GetUser(users).execute(UserId(999))

    async def test_a_soft_deleted_user_is_not_found(self, users: FakeUserRepository) -> None:
        """A valid access token issued before deletion must stop working immediately."""
        stored = await users.add(
            User.register(
                email=Email("user@example.com"),
                password_hash=PasswordHash("hashed"),
                registered_at=REGISTERED_AT,
            )
        )
        assert stored.id is not None
        stored.soft_delete(REGISTERED_AT)

        with pytest.raises(UserNotFoundError):
            await GetUser(users).execute(stored.id)
