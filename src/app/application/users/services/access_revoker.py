from __future__ import annotations

import math
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from src.app.application.common.ports.token_denylist import TokenDenylistUnavailableError
from src.app.core.logging.logger import get_logger
from src.app.domain.users.errors.user_errors import InvalidCredentialsError

if TYPE_CHECKING:
    from src.app.application.common.ports.token_denylist import TokenDenylist
    from src.app.application.common.ports.token_service import TokenService
    from src.app.domain.users.value_objects.user_id import UserId

logger = get_logger(__name__)


class AccessRevoker:
    """Cuts access tokens off before they expire; best effort, since a denylist outage must
    not stop a user logging out."""

    def __init__(
        self, tokens: TokenService, denylist: TokenDenylist, access_ttl_seconds: int
    ) -> None:
        self._tokens = tokens
        self._denylist = denylist
        self._access_ttl_seconds = access_ttl_seconds

    async def revoke(self, access_token: str | None) -> None:
        if not access_token:
            return
        try:
            claims = self._tokens.decode_access(access_token)
        except InvalidCredentialsError:
            # Already unusable, so there is nothing to deny.
            return

        remaining = math.ceil((claims.expires_at - datetime.now(UTC)).total_seconds())
        if remaining <= 0:
            return
        try:
            await self._denylist.block(str(claims.jti), remaining)
        except TokenDenylistUnavailableError:
            logger.warning("Denylist unavailable; an access token stays valid until it expires")

    async def revoke_all_for(self, user_id: UserId) -> None:
        """Used where the token to kill is not the one presented: a password reset arrives
        unauthenticated, so age is the only handle on whoever else holds a live token."""
        try:
            await self._denylist.block_issued_before(
                str(user_id.value), datetime.now(UTC), self._access_ttl_seconds
            )
        except TokenDenylistUnavailableError:
            logger.warning("Denylist unavailable; existing access tokens stay valid")
