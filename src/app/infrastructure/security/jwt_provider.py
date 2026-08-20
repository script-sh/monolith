from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Final

import jwt

from src.app.application.common.ports.token_service import (
    AccessTokenClaims,
    IssuedAccessToken,
    IssuedRefreshToken,
    RefreshTokenClaims,
    TokenService,
    TokenType,
)
from src.app.domain.users.errors.user_errors import (
    InvalidCredentialsError,
    InvalidRefreshTokenError,
    InvalidUserIdError,
)
from src.app.domain.users.value_objects.token_jti import TokenJti
from src.app.domain.users.value_objects.user_id import UserId

if TYPE_CHECKING:
    from src.app.core.config.settings import SecuritySettings

_REQUIRED_CLAIMS: Final = ["sub", "exp", "iat", "jti", "token_type"]


class JwtTokenService(TokenService):
    """Claims carry token_type, checked on decode, so an access token can never act as
    a refresh token. It is not called `typ` to avoid clashing with the JOSE header.

    The header carries `kid`, so the signing key can be rotated without invalidating every
    live session: the ring keeps verifying the previous key until it is retired.
    """

    def __init__(self, settings: SecuritySettings) -> None:
        self._keyring = settings.keyring
        self._active_kid = settings.active_kid
        self._algorithm = settings.jwt_algorithm
        self._access_ttl = settings.access_token_ttl_seconds
        self._refresh_ttl = settings.refresh_token_ttl_seconds

    def issue_access(self, user_id: UserId) -> IssuedAccessToken:
        token, _, _, _ = self._encode(user_id, TokenType.ACCESS, self._access_ttl)
        return IssuedAccessToken(token=token, expires_in=self._access_ttl)

    def issue_refresh(self, user_id: UserId) -> IssuedRefreshToken:
        token, jti, issued_at, expires_at = self._encode(
            user_id, TokenType.REFRESH, self._refresh_ttl
        )
        return IssuedRefreshToken(token=token, jti=jti, issued_at=issued_at, expires_at=expires_at)

    def decode_access(self, token: str) -> AccessTokenClaims:
        payload = self._decode(token, TokenType.ACCESS, InvalidCredentialsError)
        return AccessTokenClaims(
            user_id=self._user_id(payload, InvalidCredentialsError),
            jti=self._jti(payload, InvalidCredentialsError),
            expires_at=datetime.fromtimestamp(int(payload["exp"]), tz=UTC),
        )

    def decode_refresh(self, token: str) -> RefreshTokenClaims:
        payload = self._decode(token, TokenType.REFRESH, InvalidRefreshTokenError)
        return RefreshTokenClaims(
            user_id=self._user_id(payload, InvalidRefreshTokenError),
            jti=self._jti(payload, InvalidRefreshTokenError),
        )

    def _encode(
        self, user_id: UserId, token_type: TokenType, ttl_seconds: int
    ) -> tuple[str, TokenJti, datetime, datetime]:
        jti = TokenJti.generate()
        issued_at = datetime.now(UTC)
        expires_at = issued_at + timedelta(seconds=ttl_seconds)
        token = jwt.encode(
            {
                "sub": str(user_id.value),
                "jti": str(jti),
                "iat": issued_at,
                "exp": expires_at,
                "token_type": token_type.value,
            },
            self._keyring[self._active_kid],
            algorithm=self._algorithm,
            headers={"kid": self._active_kid},
        )
        return token, jti, issued_at, expires_at

    def _decode(self, token: str, expected: TokenType, error: type[Exception]) -> dict[str, Any]:
        secret = self._key_for(token, error)
        try:
            payload: dict[str, Any] = jwt.decode(
                token,
                secret,
                algorithms=[self._algorithm],
                options={"require": _REQUIRED_CLAIMS},
                leeway=0,
            )
        except jwt.InvalidTokenError as exc:
            raise error from exc
        if payload["token_type"] != expected.value:
            raise error
        return payload

    def _key_for(self, token: str, error: type[Exception]) -> str:
        """The kid selects which key verifies the signature; it never grants anything on its
        own, since an unmatched key still fails verification. A token with no kid, or one
        naming a key we do not hold, is rejected rather than tried against every key."""
        try:
            kid = jwt.get_unverified_header(token).get("kid")
        except jwt.InvalidTokenError as exc:
            raise error from exc
        if not isinstance(kid, str) or kid not in self._keyring:
            raise error
        return self._keyring[kid]

    @staticmethod
    def _user_id(payload: dict[str, Any], error: type[Exception]) -> UserId:
        """A non-numeric or non-positive sub is a forged token, so it must be rejected as
        unauthorized rather than escaping as a validation error."""
        try:
            return UserId(int(payload["sub"]))
        except (TypeError, ValueError, InvalidUserIdError) as exc:
            raise error from exc

    @staticmethod
    def _jti(payload: dict[str, Any], error: type[Exception]) -> TokenJti:
        """Re-raised as the caller's error type: TokenJti.parse reports a refresh failure,
        which would otherwise surface on the access path as invalid_refresh_token."""
        try:
            return TokenJti.parse(str(payload["jti"]))
        except (TypeError, ValueError, InvalidRefreshTokenError) as exc:
            raise error from exc
