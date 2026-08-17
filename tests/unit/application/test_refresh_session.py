from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from src.app.application.users.use_cases.refresh_session import RefreshSession
from src.app.domain.users.errors.user_errors import (
    InvalidRefreshTokenError,
    RefreshTokenReuseError,
)
from src.app.domain.users.value_objects.user_id import UserId

if TYPE_CHECKING:
    from src.app.application.users.services.auth_throttle import AuthThrottle
    from src.app.application.users.services.session_issuer import SessionIssuer
    from src.app.infrastructure.security.jwt_provider import JwtTokenService
    from tests.unit.application.fakes import FakeRefreshTokenRepository, FakeUnitOfWork

USER_ID = UserId(1)


@pytest.fixture
def refresh(
    tokens: JwtTokenService,
    refresh_tokens: FakeRefreshTokenRepository,
    sessions: SessionIssuer,
    throttle: AuthThrottle,
    unit_of_work: FakeUnitOfWork,
) -> RefreshSession:
    return RefreshSession(tokens, refresh_tokens, sessions, throttle, unit_of_work)


async def test_it_returns_a_new_pair(refresh: RefreshSession, sessions: SessionIssuer) -> None:
    issued = await sessions.issue(USER_ID)

    rotated = await refresh.execute(issued.refresh_token)

    assert rotated.refresh_token != issued.refresh_token
    assert rotated.access_token != issued.access_token


async def test_the_presented_token_is_revoked(
    refresh: RefreshSession, sessions: SessionIssuer, refresh_tokens: FakeRefreshTokenRepository
) -> None:
    issued = await sessions.issue(USER_ID)

    await refresh.execute(issued.refresh_token)

    assert refresh_tokens.active_count(USER_ID) == 1


async def test_rotation_can_be_repeated(refresh: RefreshSession, sessions: SessionIssuer) -> None:
    session = await sessions.issue(USER_ID)

    for _ in range(3):
        session = await refresh.execute(session.refresh_token)

    assert session.refresh_token


class TestReplay:
    async def test_reusing_a_rotated_token_is_rejected(
        self, refresh: RefreshSession, sessions: SessionIssuer
    ) -> None:
        issued = await sessions.issue(USER_ID)
        await refresh.execute(issued.refresh_token)

        with pytest.raises(RefreshTokenReuseError):
            await refresh.execute(issued.refresh_token)

    async def test_a_replay_kills_every_session_for_that_user(
        self,
        refresh: RefreshSession,
        sessions: SessionIssuer,
        refresh_tokens: FakeRefreshTokenRepository,
    ) -> None:
        """The freshly issued token dies too: a thief holding one copy means the chain
        is compromised, so the legitimate user must re-authenticate."""
        stolen = await sessions.issue(USER_ID)
        await sessions.issue(USER_ID)
        await refresh.execute(stolen.refresh_token)

        with pytest.raises(RefreshTokenReuseError):
            await refresh.execute(stolen.refresh_token)

        assert refresh_tokens.active_count(USER_ID) == 0

    async def test_the_rotated_replacement_stops_working_after_a_replay(
        self, refresh: RefreshSession, sessions: SessionIssuer
    ) -> None:
        issued = await sessions.issue(USER_ID)
        rotated = await refresh.execute(issued.refresh_token)

        with pytest.raises(RefreshTokenReuseError):
            await refresh.execute(issued.refresh_token)
        with pytest.raises(RefreshTokenReuseError):
            await refresh.execute(rotated.refresh_token)

    async def test_another_users_sessions_survive(
        self,
        refresh: RefreshSession,
        sessions: SessionIssuer,
        refresh_tokens: FakeRefreshTokenRepository,
    ) -> None:
        bystander = UserId(2)
        issued = await sessions.issue(USER_ID)
        await sessions.issue(bystander)
        await refresh.execute(issued.refresh_token)

        with pytest.raises(RefreshTokenReuseError):
            await refresh.execute(issued.refresh_token)

        assert refresh_tokens.active_count(bystander) == 1

    async def test_a_replay_is_indistinguishable_from_an_invalid_token(
        self, refresh: RefreshSession, sessions: SessionIssuer
    ) -> None:
        issued = await sessions.issue(USER_ID)
        await refresh.execute(issued.refresh_token)

        with pytest.raises(RefreshTokenReuseError) as replay:
            await refresh.execute(issued.refresh_token)
        with pytest.raises(InvalidRefreshTokenError) as invalid:
            await refresh.execute("garbage")

        assert (replay.value.code, replay.value.message) == (
            invalid.value.code,
            invalid.value.message,
        )


class TestRejectedTokens:
    @pytest.mark.parametrize("token", ["", "garbage", "a.b.c"])
    async def test_a_malformed_token_is_rejected(self, refresh: RefreshSession, token: str) -> None:
        with pytest.raises(InvalidRefreshTokenError):
            await refresh.execute(token)

    async def test_an_access_token_cannot_be_refreshed(
        self, refresh: RefreshSession, tokens: JwtTokenService
    ) -> None:
        with pytest.raises(InvalidRefreshTokenError):
            await refresh.execute(tokens.issue_access(USER_ID).token)

    async def test_a_validly_signed_but_unknown_token_is_not_treated_as_a_replay(
        self, refresh: RefreshSession, tokens: JwtTokenService
    ) -> None:
        """No stored row, so it was never issued by us - a forgery, not a rotated copy.
        Treating it as a replay would let anyone log a user out with a crafted token."""
        never_stored = tokens.issue_refresh(USER_ID).token

        with pytest.raises(InvalidRefreshTokenError) as exc_info:
            await refresh.execute(never_stored)

        assert not isinstance(exc_info.value, RefreshTokenReuseError)

    async def test_a_rejected_token_issues_no_session(
        self,
        refresh: RefreshSession,
        refresh_tokens: FakeRefreshTokenRepository,
        unit_of_work: FakeUnitOfWork,
    ) -> None:
        with pytest.raises(InvalidRefreshTokenError):
            await refresh.execute("garbage")

        assert refresh_tokens.rows == {}
        assert unit_of_work.commits == 0
