from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from src.app.application.users.mappers.user_mapper import to_dto
from src.app.domain.users.errors.user_errors import InvalidRefreshTokenError

if TYPE_CHECKING:
    from src.app.application.common.ports.token_service import TokenService
    from src.app.application.users.dto.user_dto import UserDTO
    from src.app.domain.users.repositories.refresh_token_repository import (
        RefreshTokenRepository,
    )
    from src.app.domain.users.repositories.user_repository import UserRepository


class GetSession:
    """Answers "am I signed in?" without rotating anything.

    The only other way to ask is a refresh, which writes twice and is what makes a
    two-tab race possible, so this exists to keep a cold page load read-only.
    """

    def __init__(
        self,
        tokens: TokenService,
        refresh_tokens: RefreshTokenRepository,
        users: UserRepository,
    ) -> None:
        self._tokens = tokens
        self._refresh_tokens = refresh_tokens
        self._users = users

    async def execute(self, refresh_token: str | None) -> UserDTO | None:
        """None for every way of not being signed in; the caller answers 200 regardless."""
        if not refresh_token:
            return None
        try:
            claims = self._tokens.decode_refresh(refresh_token)
        except InvalidRefreshTokenError:
            return None

        stored = await self._refresh_tokens.get(claims.jti)
        if stored is None or not stored.is_active(datetime.now(UTC)):
            return None

        user = await self._users.get_by_id(claims.user_id)
        return to_dto(user) if user is not None else None
