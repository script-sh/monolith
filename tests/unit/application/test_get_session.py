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

if TYPE_CHECKING:
    from src.app.application.users.services.session_issuer import SessionIssuer
    from src.app.infrastructure.security.jwt_provider import JwtTokenService
    from tests.unit.application.fakes import (
        FakeRefreshTokenRepository,
        FakeTokenDenylist,
        FakeUserRepository,
    )

EMAIL = "user@example.com"
REGISTERED_AT = datetime(2026, 7, 25, 12, 0, tzinfo=UTC)


@pytest.fixture
def get_session(
    tokens: JwtTokenService,
    refresh_tokens: FakeRefreshTokenRepository,
    users: FakeUserRepository,
    denylist: FakeTokenDenylist,
) -> GetSession:
    return GetSession(tokens, refresh_tokens, users, denylist)


async def store_user(users: FakeUserRepository) -> User:
    return await users.add(
        User.register(
            email=Email(EMAIL),
            password_hash=PasswordHash("hashed"),
            registered_at=REGISTERED_AT,
        )
    )


async def test_probing_reports_the_user_and_changes_nothing(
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
        found = await get_session.execute(issued.refresh_token)

    assert found is not None
    assert found.email == EMAIL
    assert {
        jti: (row.revoked_at, row.last_used_at) for jti, row in refresh_tokens.rows.items()
    } == before


async def test_a_missing_or_malformed_credential_is_not_an_error(
    get_session: GetSession,
) -> None:
    """The two branches that matter, in both positions: nothing presented, and something
    unparseable."""
    assert await get_session.execute(None, None) is None
    assert await get_session.execute("garbage", "garbage") is None


async def test_each_token_is_refused_in_the_other_position(
    get_session: GetSession, tokens: JwtTokenService, users: FakeUserRepository
) -> None:
    """A refresh token is not a bearer credential and an access token is not a session."""
    stored = await store_user(users)
    assert stored.id is not None

    assert await get_session.execute(tokens.issue_access(stored.id).token) is None
    assert await get_session.execute(None, tokens.issue_refresh(stored.id).token) is None


async def test_a_signed_token_we_never_issued_does_not_count(
    get_session: GetSession, tokens: JwtTokenService, users: FakeUserRepository
) -> None:
    """Verifying is not enough; there has to be a row behind it."""
    stored = await store_user(users)
    assert stored.id is not None

    assert await get_session.execute(tokens.issue_refresh(stored.id).token) is None


@pytest.mark.parametrize("state", ["revoked", "expired"])
async def test_a_session_that_is_no_longer_live_does_not_count(
    get_session: GetSession,
    users: FakeUserRepository,
    sessions: SessionIssuer,
    refresh_tokens: FakeRefreshTokenRepository,
    state: str,
) -> None:
    """Expiry is checked against the row, not only the JWT: the two can disagree once a
    lifetime is reconfigured."""
    stored = await store_user(users)
    assert stored.id is not None
    issued = await sessions.issue(stored.id)

    if state == "revoked":
        await refresh_tokens.revoke_all_for_user(stored.id, RevocationReason.LOGOUT)
    else:
        for row in refresh_tokens.rows.values():
            row.expires_at = datetime.now(UTC) - timedelta(seconds=1)

    assert await get_session.execute(issued.refresh_token) is None


class TestBearerFallback:
    """For a client with no cookie jar - the CLI - asking the same question."""

    async def test_an_access_token_alone_reports_the_session(
        self, get_session: GetSession, tokens: JwtTokenService, users: FakeUserRepository
    ) -> None:
        stored = await store_user(users)
        assert stored.id is not None

        assert await get_session.execute(None, tokens.issue_access(stored.id).token) is not None

    async def test_a_revoked_access_token_does_not(
        self,
        get_session: GetSession,
        tokens: JwtTokenService,
        users: FakeUserRepository,
        denylist: FakeTokenDenylist,
    ) -> None:
        """Otherwise signing out on one device leaves the probe claiming a live session."""
        stored = await store_user(users)
        assert stored.id is not None
        issued = tokens.issue_access(stored.id)
        await denylist.block(str(tokens.decode_access(issued.token).jti), 900)

        assert await get_session.execute(None, issued.token) is None

    async def test_the_cookie_is_consulted_first(
        self,
        get_session: GetSession,
        tokens: JwtTokenService,
        users: FakeUserRepository,
        sessions: SessionIssuer,
        denylist: FakeTokenDenylist,
    ) -> None:
        """A live cookie answers even beside a revoked bearer, and a dead cookie falls
        through to a live one."""
        stored = await store_user(users)
        assert stored.id is not None
        issued = await sessions.issue(stored.id)
        stale = tokens.issue_access(stored.id)
        await denylist.block(str(tokens.decode_access(stale.token).jti), 900)

        assert await get_session.execute(issued.refresh_token, stale.token) is not None
        assert await get_session.execute("garbage", tokens.issue_access(stored.id).token)
