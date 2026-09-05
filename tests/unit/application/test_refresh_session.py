from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING

import pytest

from src.app.application.users.use_cases.refresh_session import RefreshSession
from src.app.domain.users.errors.user_errors import (
    InvalidRefreshTokenError,
    RefreshTokenReuseError,
)
from src.app.domain.users.value_objects.revocation_reason import RevocationReason
from src.app.domain.users.value_objects.token_jti import TokenJti
from src.app.domain.users.value_objects.user_id import UserId

if TYPE_CHECKING:
    from src.app.application.users.services.auth_throttle import AuthThrottle
    from src.app.application.users.services.session_issuer import SessionIssuer
    from src.app.infrastructure.security.jwt_provider import JwtTokenService
    from tests.unit.application.fakes import FakeRefreshTokenRepository, FakeUnitOfWork

USER_ID = UserId(1)


def _claims(refresh_token: str) -> str:
    """The jti without verifying anything: the tests only need to find the stored row."""
    import base64
    import json

    payload = refresh_token.split(".")[1]
    padded = payload + "=" * (-len(payload) % 4)
    return str(json.loads(base64.urlsafe_b64decode(padded))["jti"])


def _age(
    refresh_tokens: FakeRefreshTokenRepository,
    jti: TokenJti,
    *,
    minutes: int = 0,
    seconds: int = 0,
) -> None:
    """Backdates a revocation so the grace window can be crossed without sleeping."""
    row = refresh_tokens.rows[jti]
    assert row.revoked_at is not None
    row.revoked_at = row.revoked_at - timedelta(minutes=minutes, seconds=seconds)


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
    """A replay only counts once the grace window has passed - inside it, the same
    sequence is two tabs racing. Each test therefore backdates the revocation."""

    async def test_reusing_a_rotated_token_is_rejected(
        self,
        refresh: RefreshSession,
        sessions: SessionIssuer,
        refresh_tokens: FakeRefreshTokenRepository,
    ) -> None:
        issued = await sessions.issue(USER_ID)
        await refresh.execute(issued.refresh_token)
        _age(refresh_tokens, TokenJti.parse(_claims(issued.refresh_token)), minutes=30)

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
        _age(refresh_tokens, TokenJti.parse(_claims(stolen.refresh_token)), minutes=30)

        with pytest.raises(RefreshTokenReuseError):
            await refresh.execute(stolen.refresh_token)

        assert refresh_tokens.active_count(USER_ID) == 0

    async def test_the_rotated_replacement_stops_working_after_a_replay(
        self,
        refresh: RefreshSession,
        sessions: SessionIssuer,
        refresh_tokens: FakeRefreshTokenRepository,
    ) -> None:
        issued = await sessions.issue(USER_ID)
        rotated = await refresh.execute(issued.refresh_token)
        _age(refresh_tokens, TokenJti.parse(_claims(issued.refresh_token)), minutes=30)

        with pytest.raises(RefreshTokenReuseError):
            await refresh.execute(issued.refresh_token)
        with pytest.raises(InvalidRefreshTokenError):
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
        _age(refresh_tokens, TokenJti.parse(_claims(issued.refresh_token)), minutes=30)

        with pytest.raises(RefreshTokenReuseError):
            await refresh.execute(issued.refresh_token)

        assert refresh_tokens.active_count(bystander) == 1

    async def test_a_replay_is_indistinguishable_from_an_invalid_token(
        self,
        refresh: RefreshSession,
        sessions: SessionIssuer,
        refresh_tokens: FakeRefreshTokenRepository,
    ) -> None:
        issued = await sessions.issue(USER_ID)
        await refresh.execute(issued.refresh_token)
        _age(refresh_tokens, TokenJti.parse(_claims(issued.refresh_token)), minutes=30)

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


class TestRevocationClassification:
    """One case per row of the classification table: only a token rotated long enough ago
    to rule out a tab race may cost the user every session."""

    async def test_a_token_revoked_by_logout_is_merely_rejected(
        self,
        refresh: RefreshSession,
        sessions: SessionIssuer,
        refresh_tokens: FakeRefreshTokenRepository,
    ) -> None:
        """B-15: a CLI that logs out and retries must not sign out its other machines."""
        issued = await sessions.issue(USER_ID)
        surviving = await sessions.issue(USER_ID)
        jti = TokenJti.parse(_claims(issued.refresh_token))
        await refresh_tokens.revoke(jti, RevocationReason.LOGOUT)
        _age(refresh_tokens, jti, minutes=30)

        with pytest.raises(InvalidRefreshTokenError) as exc_info:
            await refresh.execute(issued.refresh_token)

        assert not isinstance(exc_info.value, RefreshTokenReuseError)
        assert refresh_tokens.rows[TokenJti.parse(_claims(surviving.refresh_token))].is_revoked is (
            False
        )

    async def test_a_concurrent_refresh_only_loses_the_race(
        self,
        refresh: RefreshSession,
        sessions: SessionIssuer,
        refresh_tokens: FakeRefreshTokenRepository,
    ) -> None:
        """B-01: two tabs, one cookie. The loser gets 401 and the winner keeps working."""
        issued = await sessions.issue(USER_ID)

        rotated = await refresh.execute(issued.refresh_token)
        with pytest.raises(InvalidRefreshTokenError) as exc_info:
            await refresh.execute(issued.refresh_token)

        assert not isinstance(exc_info.value, RefreshTokenReuseError)
        assert await refresh.execute(rotated.refresh_token)

    async def test_a_replay_outside_the_grace_window_ends_every_session(
        self,
        refresh: RefreshSession,
        sessions: SessionIssuer,
        refresh_tokens: FakeRefreshTokenRepository,
    ) -> None:
        """The anti-theft property has to survive the fix."""
        issued = await sessions.issue(USER_ID)
        await sessions.issue(USER_ID)
        await refresh.execute(issued.refresh_token)
        _age(refresh_tokens, TokenJti.parse(_claims(issued.refresh_token)), minutes=30)

        with pytest.raises(RefreshTokenReuseError):
            await refresh.execute(issued.refresh_token)

        assert refresh_tokens.active_count(USER_ID) == 0

    async def test_the_grace_boundary_is_the_deciding_factor(
        self,
        refresh: RefreshSession,
        sessions: SessionIssuer,
        refresh_tokens: FakeRefreshTokenRepository,
    ) -> None:
        issued = await sessions.issue(USER_ID)
        await refresh.execute(issued.refresh_token)
        _age(refresh_tokens, TokenJti.parse(_claims(issued.refresh_token)), seconds=11)

        with pytest.raises(RefreshTokenReuseError):
            await refresh.execute(issued.refresh_token)

    async def test_rotation_records_why(
        self,
        refresh: RefreshSession,
        sessions: SessionIssuer,
        refresh_tokens: FakeRefreshTokenRepository,
    ) -> None:
        issued = await sessions.issue(USER_ID)

        await refresh.execute(issued.refresh_token)

        consumed = refresh_tokens.rows[TokenJti.parse(_claims(issued.refresh_token))]
        assert consumed.revoked_reason is RevocationReason.ROTATED
