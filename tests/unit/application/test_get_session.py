"""Every way of not being signed in has to come back as None rather than an error, and
nothing here may write: probing by rotation is what made a two-tab race possible."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from src.app.application.users.use_cases.get_session import GetSession
from src.app.domain.users.entities.user import User
from src.app.domain.users.value_objects.email import Email
from src.app.domain.users.value_objects.password import PasswordHash
from src.app.domain.users.value_objects.revocation_reason import RevocationReason
from src.app.domain.users.value_objects.user_id import UserId

if TYPE_CHECKING:
    from src.app.application.users.services.session_issuer import SessionIssuer
    from src.app.infrastructure.security.jwt_provider import JwtTokenService
    from tests.unit.application.fakes import FakeRefreshTokenRepository, FakeUserRepository

REGISTERED_AT = datetime(2026, 7, 25, 12, 0, tzinfo=UTC)


@pytest.fixture
def get_session(
    tokens: JwtTokenService,
    refresh_tokens: FakeRefreshTokenRepository,
    users: FakeUserRepository,
) -> GetSession:
    return GetSession(tokens, refresh_tokens, users)


async def store_user(users: FakeUserRepository) -> User:
    return await users.add(
        User.register(
            email=Email("user@example.com"),
            password_hash=PasswordHash("hashed"),
            registered_at=REGISTERED_AT,
        )
    )


async def test_a_live_session_returns_the_user(
    get_session: GetSession,
    users: FakeUserRepository,
    sessions: SessionIssuer,
) -> None:
    stored = await store_user(users)
    assert stored.id is not None
    issued = await sessions.issue(stored.id)

    found = await get_session.execute(issued.refresh_token)

    assert found is not None
    assert found.email == "user@example.com"


class TestNotSignedIn:
    @pytest.mark.parametrize("cookie", [None, "", "garbage", "a.b.c"])
    async def test_a_missing_or_malformed_cookie_is_not_an_error(
        self, get_session: GetSession, cookie: str | None
    ) -> None:
        assert await get_session.execute(cookie) is None

    async def test_an_access_token_does_not_count(
        self, get_session: GetSession, tokens: JwtTokenService, users: FakeUserRepository
    ) -> None:
        """The wrong token type proves nothing about a session."""
        stored = await store_user(users)
        assert stored.id is not None

        assert await get_session.execute(tokens.issue_access(stored.id).token) is None

    async def test_a_validly_signed_token_we_never_issued_does_not_count(
        self, get_session: GetSession, tokens: JwtTokenService, users: FakeUserRepository
    ) -> None:
        stored = await store_user(users)
        assert stored.id is not None

        assert await get_session.execute(tokens.issue_refresh(stored.id).token) is None

    async def test_a_revoked_session_does_not_count(
        self,
        get_session: GetSession,
        users: FakeUserRepository,
        sessions: SessionIssuer,
        refresh_tokens: FakeRefreshTokenRepository,
    ) -> None:
        stored = await store_user(users)
        assert stored.id is not None
        issued = await sessions.issue(stored.id)
        await refresh_tokens.revoke_all_for_user(stored.id, RevocationReason.LOGOUT)

        assert await get_session.execute(issued.refresh_token) is None

    async def test_an_expired_row_does_not_count(
        self,
        get_session: GetSession,
        users: FakeUserRepository,
        sessions: SessionIssuer,
        refresh_tokens: FakeRefreshTokenRepository,
    ) -> None:
        """The JWT may still verify while the stored session has aged out."""
        stored = await store_user(users)
        assert stored.id is not None
        issued = await sessions.issue(stored.id)
        for row in refresh_tokens.rows.values():
            row.expires_at = datetime.now(UTC) - timedelta(seconds=1)

        assert await get_session.execute(issued.refresh_token) is None

    async def test_a_deleted_user_does_not_count(
        self,
        get_session: GetSession,
        users: FakeUserRepository,
        sessions: SessionIssuer,
    ) -> None:
        stored = await store_user(users)
        assert stored.id is not None
        issued = await sessions.issue(stored.id)
        stored.soft_delete(REGISTERED_AT)

        assert await get_session.execute(issued.refresh_token) is None

    async def test_a_session_for_a_user_that_vanished_does_not_count(
        self, get_session: GetSession, sessions: SessionIssuer
    ) -> None:
        issued = await sessions.issue(UserId(999))

        assert await get_session.execute(issued.refresh_token) is None


async def test_probing_changes_nothing(
    get_session: GetSession,
    users: FakeUserRepository,
    sessions: SessionIssuer,
    refresh_tokens: FakeRefreshTokenRepository,
) -> None:
    """The point of the endpoint: no rotation, no revocation, no new row."""
    stored = await store_user(users)
    assert stored.id is not None
    issued = await sessions.issue(stored.id)
    before = {jti: (row.revoked_at, row.last_used_at) for jti, row in refresh_tokens.rows.items()}

    for _ in range(3):
        assert await get_session.execute(issued.refresh_token) is not None

    assert {
        jti: (row.revoked_at, row.last_used_at) for jti, row in refresh_tokens.rows.items()
    } == before
