from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from src.app.application.common.ports.token_denylist import TokenDenylistUnavailableError
from src.app.application.users.mappers.user_mapper import to_dto
from src.app.core.logging.logger import get_logger
from src.app.domain.users.errors.user_errors import (
    InvalidCredentialsError,
    InvalidRefreshTokenError,
)

if TYPE_CHECKING:
    from src.app.application.common.ports.token_denylist import TokenDenylist
    from src.app.application.common.ports.token_service import TokenService
    from src.app.application.users.dto.user_dto import UserDTO
    from src.app.domain.users.repositories.refresh_token_repository import (
        RefreshTokenRepository,
    )
    from src.app.domain.users.repositories.user_repository import UserRepository
    from src.app.domain.users.value_objects.user_id import UserId

logger = get_logger(__name__)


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
        denylist: TokenDenylist,
    ) -> None:
        self._tokens = tokens
        self._refresh_tokens = refresh_tokens
        self._users = users
        self._denylist = denylist

    async def execute(
        self, refresh_token: str | None, access_token: str | None = None
    ) -> UserDTO | None:
        """None for every way of not being signed in; the caller answers 200 regardless.

        The cookie is tried first because a browser always has one and it outlives the
        access token; the bearer path exists for clients that hold no cookie jar.
        """
        if refresh_token:
            user = await self._from_refresh(refresh_token)
            if user is not None:
                return user
        if access_token:
            return await self._from_access(access_token)
        return None

    async def _from_refresh(self, refresh_token: str) -> UserDTO | None:
        try:
            claims = self._tokens.decode_refresh(refresh_token)
        except InvalidRefreshTokenError:
            return None

        stored = await self._refresh_tokens.get(claims.jti)
        if stored is None or not stored.is_active(datetime.now(UTC)):
            return None
        return await self._load(claims.user_id)

    async def _from_access(self, access_token: str) -> UserDTO | None:
        try:
            claims = self._tokens.decode_access(access_token)
        except InvalidCredentialsError:
            return None

        # Fails open exactly as get_current_user does, so the probe and the guarded
        # endpoints cannot disagree during a cache outage.
        try:
            if await self._denylist.is_blocked(str(claims.jti)):
                return None
        except TokenDenylistUnavailableError:
            logger.warning("Token denylist unavailable; a revoked access token may look live")

        return await self._load(claims.user_id)

    async def _load(self, user_id: UserId) -> UserDTO | None:
        user = await self._users.get_by_id(user_id)
        return to_dto(user) if user is not None else None
