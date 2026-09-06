from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from src.app.domain.users.errors.user_errors import SessionNotFoundError
from src.app.domain.users.value_objects.revocation_reason import RevocationReason

if TYPE_CHECKING:
    from datetime import datetime

    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.domain.users.repositories.refresh_token_repository import (
        RefreshTokenRepository,
    )
    from src.app.domain.users.value_objects.token_jti import TokenJti
    from src.app.domain.users.value_objects.user_id import UserId


@dataclass(frozen=True, slots=True)
class SessionDescriptionDTO:
    jti: str
    user_agent: str | None
    created_ip: str | None
    issued_at: datetime
    last_used_at: datetime | None
    expires_at: datetime
    is_current: bool


class ListSessions:
    """What the account is signed in on, so a user can spot one they do not recognise."""

    def __init__(self, refresh_tokens: RefreshTokenRepository) -> None:
        self._refresh_tokens = refresh_tokens

    async def execute(
        self, user_id: UserId, current_jti: TokenJti | None = None
    ) -> list[SessionDescriptionDTO]:
        return [
            SessionDescriptionDTO(
                jti=str(token.jti),
                user_agent=token.user_agent,
                created_ip=token.created_ip,
                issued_at=token.issued_at,
                last_used_at=token.last_used_at,
                expires_at=token.expires_at,
                is_current=current_jti is not None and token.jti == current_jti,
            )
            for token in await self._refresh_tokens.list_active_for_user(user_id)
        ]


class RevokeSession:
    def __init__(self, refresh_tokens: RefreshTokenRepository, unit_of_work: UnitOfWork) -> None:
        self._refresh_tokens = refresh_tokens
        self._unit_of_work = unit_of_work

    async def execute(self, user_id: UserId, jti: TokenJti) -> None:
        """A jti belonging to somebody else answers exactly like one that does not exist,
        so this cannot be used to discover another account's sessions.

        Only the refresh chain ends here. The access token issued to that device keeps
        working for the rest of its short lifetime, because the denylist is keyed per token
        and this one is not the one being presented.
        """
        if not await self._refresh_tokens.revoke_for_user(jti, user_id, RevocationReason.LOGOUT):
            raise SessionNotFoundError
        await self._unit_of_work.commit()
