from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest

from src.app.domain.users.entities.refresh_token import RefreshToken
from src.app.domain.users.errors.user_errors import (
    InvalidRefreshTokenError,
    RefreshTokenReuseError,
)
from src.app.domain.users.value_objects.revocation_reason import RevocationReason
from src.app.domain.users.value_objects.token_jti import TokenJti
from src.app.domain.users.value_objects.user_id import UserId

ISSUED_AT = datetime(2026, 7, 25, 12, 0, tzinfo=UTC)
TTL_SECONDS = 3600
USER_ID = UserId(1)


def make_token() -> RefreshToken:
    return RefreshToken.issue(user_id=USER_ID, ttl_seconds=TTL_SECONDS, issued_at=ISSUED_AT)


class TestTokenJti:
    def test_generate_produces_distinct_values(self) -> None:
        assert TokenJti.generate() != TokenJti.generate()

    def test_parse_accepts_a_uuid_string(self) -> None:
        raw = uuid4()

        assert TokenJti.parse(str(raw)).value == raw

    @pytest.mark.parametrize("raw", ["", "not-a-uuid", "1234"])
    def test_parse_rejects_anything_else_as_unauthorized(self, raw: str) -> None:
        with pytest.raises(InvalidRefreshTokenError):
            TokenJti.parse(raw)

    def test_it_compares_by_value(self) -> None:
        raw = uuid4()

        assert TokenJti(raw) == TokenJti(UUID(str(raw)))


class TestIssue:
    def test_it_expires_one_ttl_after_issuing(self) -> None:
        token = make_token()

        assert token.issued_at == ISSUED_AT
        assert token.expires_at == ISSUED_AT + timedelta(seconds=TTL_SECONDS)

    def test_a_fresh_token_is_active(self) -> None:
        token = make_token()

        assert token.is_active(ISSUED_AT)
        assert token.is_revoked is False

    def test_each_issue_gets_its_own_jti(self) -> None:
        assert make_token().jti != make_token().jti

    def test_an_expiry_before_issuing_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="expire after"):
            RefreshToken(
                jti=TokenJti.generate(),
                user_id=USER_ID,
                issued_at=ISSUED_AT,
                expires_at=ISSUED_AT - timedelta(seconds=1),
            )


class TestExpiry:
    def test_it_is_not_expired_a_moment_before(self) -> None:
        token = make_token()

        assert token.is_expired(token.expires_at - timedelta(seconds=1)) is False

    def test_it_is_expired_exactly_at_the_boundary(self) -> None:
        token = make_token()

        assert token.is_expired(token.expires_at) is True
        assert token.is_active(token.expires_at) is False


class TestRevoke:
    def test_revoking_deactivates_the_token(self) -> None:
        token = make_token()

        token.revoke(RevocationReason.LOGOUT, ISSUED_AT)

        assert token.is_revoked
        assert token.revoked_at == ISSUED_AT
        assert token.is_active(ISSUED_AT) is False

    def test_it_keeps_the_first_revocation(self) -> None:
        token = make_token()
        token.revoke(RevocationReason.LOGOUT, ISSUED_AT)

        token.revoke(RevocationReason.LOGOUT, ISSUED_AT + timedelta(seconds=10))

        assert token.revoked_at == ISSUED_AT


class TestRefreshTokenReuseError:
    def test_a_replay_is_indistinguishable_on_the_wire(self) -> None:
        replay, invalid = RefreshTokenReuseError(), InvalidRefreshTokenError()

        assert replay.code == invalid.code
        assert replay.message == invalid.message
        assert isinstance(replay, InvalidRefreshTokenError)
