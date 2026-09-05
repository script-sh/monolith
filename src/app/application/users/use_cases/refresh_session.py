from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, NoReturn

from src.app.core.logging.logger import get_logger
from src.app.domain.users.errors.user_errors import (
    InvalidRefreshTokenError,
    RefreshTokenReuseError,
)
from src.app.domain.users.value_objects.revocation_reason import RevocationReason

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

# Two tabs cold-loading share one cookie and race through it. The loser is not a thief,
# and its retry will carry the rotated cookie.
ROTATION_GRACE = timedelta(seconds=10)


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

        if not await self._refresh_tokens.revoke(claims.jti, RevocationReason.ROTATED):
            await self._reject_unrevocable(claims.jti, claims.user_id)
        # Stamped on the row just consumed: it is the last moment this device was seen.
        await self._refresh_tokens.touch(claims.jti, datetime.now(UTC))

        session = await self._sessions.issue(
            claims.user_id, user_agent=user_agent, client_ip=client_ip
        )
        await self._unit_of_work.commit()
        return session

    async def _reject_unrevocable(self, jti: TokenJti, user_id: UserId) -> NoReturn:
        """Why the row was already revoked decides whether this is theft.

        Only a token rotated long enough ago to rule out a tab race is treated as a
        replay; ending every session is too blunt a response to anything else.
        """
        stored = await self._refresh_tokens.get(jti)
        if stored is None or stored.revoked_at is None:
            raise InvalidRefreshTokenError
        if stored.revoked_reason is not RevocationReason.ROTATED:
            raise InvalidRefreshTokenError
        if datetime.now(UTC) - stored.revoked_at <= ROTATION_GRACE:
            logger.info("Concurrent refresh for user %s; rejecting the loser only", user_id)
            raise InvalidRefreshTokenError

        revoked = await self._refresh_tokens.revoke_all_for_user(user_id, RevocationReason.REPLAY)
        await self._unit_of_work.commit()
        logger.warning(
            "Refresh token replay detected; revoked %d session(s) for user %s", revoked, user_id
        )
        raise RefreshTokenReuseError
