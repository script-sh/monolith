from __future__ import annotations

from typing import TYPE_CHECKING

from src.app.domain.users.errors.user_errors import InvalidRefreshTokenError

if TYPE_CHECKING:
    from src.app.application.common.ports.token_service import TokenService
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.domain.users.repositories.refresh_token_repository import (
        RefreshTokenRepository,
    )


class Logout:
    """Idempotent by design: an unknown, expired or already-revoked token still succeeds,
    since the caller's intent - end this session - is satisfied either way."""

    def __init__(
        self,
        tokens: TokenService,
        refresh_tokens: RefreshTokenRepository,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._tokens = tokens
        self._refresh_tokens = refresh_tokens
        self._unit_of_work = unit_of_work

    async def execute(self, refresh_token: str) -> None:
        try:
            claims = self._tokens.decode_refresh(refresh_token)
        except InvalidRefreshTokenError:
            return
        await self._refresh_tokens.revoke(claims.jti)
        await self._unit_of_work.commit()
