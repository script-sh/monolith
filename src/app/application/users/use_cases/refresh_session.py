from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from src.app.core.logging.logger import get_logger
from src.app.domain.users.errors.user_errors import (
    InvalidRefreshTokenError,
    RefreshTokenReuseError,
)

if TYPE_CHECKING:
    from src.app.application.common.ports.token_service import TokenService
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.application.users.dto.session_dto import SessionDTO
    from src.app.application.users.services.auth_throttle import AuthThrottle
    from src.app.application.users.services.session_issuer import SessionIssuer
    from src.app.domain.users.repositories.refresh_token_repository import (
        RefreshTokenRepository,
    )
    from src.app.domain.users.value_objects.token_jti import TokenJti
    from src.app.domain.users.value_objects.user_id import UserId

logger = get_logger(__name__)


class RefreshSession:
    def __init__(
        self,
        tokens: TokenService,
        refresh_tokens: RefreshTokenRepository,
        sessions: SessionIssuer,
        throttle: AuthThrottle,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._tokens = tokens
        self._refresh_tokens = refresh_tokens
        self._sessions = sessions
        self._throttle = throttle
        self._unit_of_work = unit_of_work

    async def execute(
        self,
        refresh_token: str,
        *,
        client_ip: str | None = None,
        user_agent: str | None = None,
    ) -> SessionDTO:
        await self._throttle.check_refresh(client_ip=client_ip)
        claims = self._tokens.decode_refresh(refresh_token)

        if not await self._refresh_tokens.revoke(claims.jti):
            await self._handle_failed_revocation(claims.jti, claims.user_id)
        # Stamped on the row just consumed: it is the last moment this device was seen.
        await self._refresh_tokens.touch(claims.jti, datetime.now(UTC))

        session = await self._sessions.issue(
            claims.user_id, user_agent=user_agent, client_ip=client_ip
        )
        await self._unit_of_work.commit()
        return session

    async def _handle_failed_revocation(self, jti: TokenJti, user_id: UserId) -> None:
        """A stored token that would not revoke was already rotated, so this copy is a
        replay: end every session for the user rather than only rejecting the request."""
        if await self._refresh_tokens.get(jti) is None:
            raise InvalidRefreshTokenError
        revoked = await self._refresh_tokens.revoke_all_for_user(user_id)
        await self._unit_of_work.commit()
        logger.warning(
            "Refresh token replay detected; revoked %d session(s) for user %s", revoked, user_id
        )
        raise RefreshTokenReuseError
