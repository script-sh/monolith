from __future__ import annotations

from datetime import UTC, datetime, timedelta

import jwt
import pytest
from pydantic import SecretStr

from src.app.core.config.settings import DEFAULT_KID, SecuritySettings
from src.app.domain.users.errors.user_errors import (
    InvalidCredentialsError,
    InvalidRefreshTokenError,
)
from src.app.domain.users.value_objects.user_id import UserId
from src.app.infrastructure.security.jwt_provider import JwtTokenService

SECRET = "a" * 32
OTHER_SECRET = "b" * 32
USER_ID = UserId(42)


def build_service(
    secret: str = SECRET, access_ttl: int = 900, refresh_ttl: int = 2_592_000
) -> JwtTokenService:
    return JwtTokenService(
        SecuritySettings(
            _env_file=None,
            JWT_SECRET_KEY=SecretStr(secret),
            ACCESS_TOKEN_TTL_SECONDS=access_ttl,
            REFRESH_TOKEN_TTL_SECONDS=refresh_ttl,
        )
    )


def forge(
    *,
    token_type: str = "access",
    sub: str = "42",
    jti: str = "b9f1e3a0-0000-4000-8000-000000000000",
    age_seconds: int = 0,
    secret: str = SECRET,
    algorithm: str = "HS256",
    omit: str | None = None,
    kid: str | None = DEFAULT_KID,
) -> str:
    """Builds a token the service would never issue, to probe what it accepts.

    The kid is set by default, so a test that expects a rejection is proving the claim it
    names rather than passing merely because the header was absent."""
    expires_at = datetime.now(UTC) - timedelta(seconds=age_seconds)
    claims: dict[str, object] = {
        "sub": sub,
        "jti": jti,
        "iat": expires_at - timedelta(minutes=5),
        "exp": expires_at,
        "token_type": token_type,
    }
    if omit:
        del claims[omit]
    headers = {"kid": kid} if kid is not None else None
    return jwt.encode(claims, secret, algorithm=algorithm, headers=headers)


@pytest.fixture
def service() -> JwtTokenService:
    return build_service()


class TestRoundTrip:
    def test_an_access_token_returns_its_subject(self, service: JwtTokenService) -> None:
        issued = service.issue_access(USER_ID)

        assert service.decode_access(issued.token).user_id == USER_ID
        assert issued.expires_in == 900

    def test_a_refresh_token_returns_its_subject_and_jti(self, service: JwtTokenService) -> None:
        issued = service.issue_refresh(USER_ID)

        decoded = service.decode_refresh(issued.token)

        assert decoded.user_id == USER_ID
        assert decoded.jti == issued.jti

    def test_each_refresh_token_carries_a_new_jti(self, service: JwtTokenService) -> None:
        assert service.issue_refresh(USER_ID).jti != service.issue_refresh(USER_ID).jti

    def test_the_reported_expiry_matches_the_ttl(self, service: JwtTokenService) -> None:
        issued = service.issue_refresh(USER_ID)

        assert issued.expires_at - issued.issued_at == timedelta(seconds=2_592_000)


class TestTokenTypeConfusion:
    def test_a_refresh_token_is_not_accepted_as_an_access_token(
        self, service: JwtTokenService
    ) -> None:
        """Otherwise a long-lived token would grant API access for 30 days."""
        refresh = service.issue_refresh(USER_ID)

        with pytest.raises(InvalidCredentialsError):
            service.decode_access(refresh.token)

    def test_an_access_token_is_not_accepted_as_a_refresh_token(
        self, service: JwtTokenService
    ) -> None:
        access = service.issue_access(USER_ID)

        with pytest.raises(InvalidRefreshTokenError):
            service.decode_refresh(access.token)

    def test_an_unknown_token_type_is_rejected(self, service: JwtTokenService) -> None:
        with pytest.raises(InvalidCredentialsError):
            service.decode_access(forge(token_type="admin", age_seconds=-300))


class TestTampering:
    def test_a_token_signed_with_another_secret_is_rejected(self) -> None:
        issued = build_service(secret=OTHER_SECRET).issue_access(USER_ID)

        with pytest.raises(InvalidCredentialsError):
            build_service(secret=SECRET).decode_access(issued.token)

    def test_a_mutated_payload_is_rejected(self, service: JwtTokenService) -> None:
        header, payload, signature = service.issue_access(USER_ID).token.split(".")

        with pytest.raises(InvalidCredentialsError):
            service.decode_access(f"{header}.{payload[:-2]}xy.{signature}")

    def test_an_unsigned_token_is_rejected(self, service: JwtTokenService) -> None:
        """The classic alg=none attack: a valid-looking payload with no signature."""
        with pytest.raises(InvalidCredentialsError):
            service.decode_access(forge(age_seconds=-300, secret="", algorithm="none"))

    @pytest.mark.filterwarnings("ignore::jwt.warnings.InsecureKeyLengthWarning")
    def test_a_token_signed_with_a_different_algorithm_is_rejected(
        self, service: JwtTokenService
    ) -> None:
        """Algorithm confusion: the same secret, a different alg, must not verify. The key
        is short for HS384 only because the attacker chose that algorithm, not us."""
        with pytest.raises(InvalidCredentialsError):
            service.decode_access(forge(age_seconds=-300, algorithm="HS384"))

    @pytest.mark.parametrize("garbage", ["", "   ", "not.a.token", "a.b", "....", "null"])
    def test_garbage_is_rejected(self, service: JwtTokenService, garbage: str) -> None:
        with pytest.raises(InvalidCredentialsError):
            service.decode_access(garbage)


class TestExpiry:
    """Settings forbid a non-positive TTL, so expired tokens are forged directly."""

    def test_an_expired_access_token_is_rejected(self, service: JwtTokenService) -> None:
        with pytest.raises(InvalidCredentialsError):
            service.decode_access(forge(token_type="access", age_seconds=3600))

    def test_an_expired_refresh_token_is_rejected(self, service: JwtTokenService) -> None:
        with pytest.raises(InvalidRefreshTokenError):
            service.decode_refresh(forge(token_type="refresh", age_seconds=3600))

    def test_there_is_no_grace_period(self, service: JwtTokenService) -> None:
        """leeway=0, so one second past expiry is already too late."""
        with pytest.raises(InvalidCredentialsError):
            service.decode_access(forge(token_type="access", age_seconds=1))

    def test_a_token_expiring_in_a_second_still_works(self, service: JwtTokenService) -> None:
        assert service.decode_access(forge(token_type="access", age_seconds=-1)).user_id == USER_ID


class TestMissingClaims:
    @pytest.mark.parametrize("dropped", ["sub", "exp", "iat", "jti", "token_type"])
    def test_every_required_claim_is_enforced(self, service: JwtTokenService, dropped: str) -> None:
        with pytest.raises(InvalidCredentialsError):
            service.decode_access(forge(age_seconds=-300, omit=dropped))


class TestMalformedSubject:
    @pytest.mark.parametrize("sub", ["0", "-1", "abc", "", "1.5", "None"])
    def test_a_subject_that_is_not_a_valid_id_is_unauthorized(
        self, service: JwtTokenService, sub: str
    ) -> None:
        """Must be a 401, not a 422 leaking out of the value object."""
        with pytest.raises(InvalidCredentialsError):
            service.decode_access(forge(sub=sub, age_seconds=-300))

    def test_a_malformed_jti_is_unauthorized(self, service: JwtTokenService) -> None:
        with pytest.raises(InvalidRefreshTokenError):
            service.decode_refresh(forge(token_type="refresh", jti="not-a-uuid", age_seconds=-300))


def test_the_secret_does_not_appear_in_the_token(service: JwtTokenService) -> None:
    assert SECRET not in service.issue_access(USER_ID).token


class TestKeyRotation:
    """The header carries a kid so a key can be rotated without ending every live session."""

    def test_an_issued_token_names_the_active_key(self, service: JwtTokenService) -> None:
        issued = service.issue_access(USER_ID)

        assert jwt.get_unverified_header(issued.token)["kid"] == DEFAULT_KID

    def test_a_token_signed_with_a_retired_key_still_verifies_during_rollover(self) -> None:
        old = JwtTokenService(
            SecuritySettings(
                _env_file=None,
                JWT_KEYS=SecretStr(f"old:{SECRET},new:{OTHER_SECRET}"),
                JWT_ACTIVE_KID="old",
            )
        )
        rotated = JwtTokenService(
            SecuritySettings(
                _env_file=None,
                JWT_KEYS=SecretStr(f"old:{SECRET},new:{OTHER_SECRET}"),
                JWT_ACTIVE_KID="new",
            )
        )
        issued_before_rotation = old.issue_access(USER_ID)

        assert rotated.decode_access(issued_before_rotation.token).user_id == USER_ID
        assert jwt.get_unverified_header(rotated.issue_access(USER_ID).token)["kid"] == "new"

    def test_a_token_naming_a_key_we_do_not_hold_is_rejected(
        self, service: JwtTokenService
    ) -> None:
        with pytest.raises(InvalidCredentialsError):
            service.decode_access(forge(kid="borrowed-from-elsewhere"))

    def test_a_token_with_no_kid_is_rejected(self, service: JwtTokenService) -> None:
        """Accepting one would mean guessing which key to verify against."""
        with pytest.raises(InvalidCredentialsError):
            service.decode_access(forge(kid=None))

    def test_a_key_retired_from_the_ring_stops_verifying(self) -> None:
        issued = JwtTokenService(
            SecuritySettings(
                _env_file=None,
                JWT_KEYS=SecretStr(f"old:{SECRET},new:{OTHER_SECRET}"),
                JWT_ACTIVE_KID="old",
            )
        ).issue_access(USER_ID)
        after_retirement = JwtTokenService(
            SecuritySettings(_env_file=None, JWT_KEYS=SecretStr(f"new:{OTHER_SECRET}"))
        )

        with pytest.raises(InvalidCredentialsError):
            after_retirement.decode_access(issued.token)

    def test_the_signature_is_still_what_decides(self) -> None:
        """A matching kid must not be mistaken for authorisation."""
        service = JwtTokenService(
            SecuritySettings(_env_file=None, JWT_SECRET_KEY=SecretStr(SECRET))
        )

        with pytest.raises(InvalidCredentialsError):
            service.decode_access(forge(secret=OTHER_SECRET, kid=DEFAULT_KID))
