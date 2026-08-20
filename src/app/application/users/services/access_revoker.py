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

logger = get_logger(__name__)


class AccessRevoker:
    """Cuts an access token off before it expires.

    Without this, `logout` only ends the refresh chain and the presented access token keeps
    working for the remainder of its lifetime - which reads as a bug to a user who just
    pressed "sign out", and matters most on a password change, where the intent is
    explicitly to cut off whoever else holds the session.

    Revocation is best-effort by design: a denylist outage must not make logging out fail,
    since that would leave the user with no way to end a session at all. It degrades to the
    documented behaviour of an access token living until `exp`.
    """

    def __init__(self, tokens: TokenService, denylist: TokenDenylist) -> None:
        self._tokens = tokens
        self._denylist = denylist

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
            logger.warning(
                "Token denylist unavailable; an access token stays valid until it expires"
            )
