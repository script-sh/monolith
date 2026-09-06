from __future__ import annotations

from typing import TYPE_CHECKING, Final

from src.app.application.users.dto.session_dto import SessionDTO
from src.app.domain.users.entities.refresh_token import RefreshToken

if TYPE_CHECKING:
    from src.app.application.common.ports.token_service import TokenService
    from src.app.domain.users.repositories.refresh_token_repository import (
        RefreshTokenRepository,
    )
    from src.app.domain.users.value_objects.user_id import UserId


MAX_USER_AGENT_LENGTH: Final = 400


def _truncated(user_agent: str | None) -> str | None:
    """The header is attacker-controlled and unbounded, and the column is not."""
    if user_agent is None:
        return None
    return user_agent[:MAX_USER_AGENT_LENGTH] or None


class SessionIssuer:
    """Shared by register, login and refresh so issuance rules exist in one place."""

    def __init__(self, tokens: TokenService, refresh_tokens: RefreshTokenRepository) -> None:
        self._tokens = tokens
        self._refresh_tokens = refresh_tokens

    async def issue(
        self,
        user_id: UserId,
        *,
        user_agent: str | None = None,
        client_ip: str | None = None,
    ) -> SessionDTO:
        access = self._tokens.issue_access(user_id)
        refresh = self._tokens.issue_refresh(user_id)
        await self._refresh_tokens.add(
            RefreshToken(
                jti=refresh.jti,
                user_id=user_id,
                issued_at=refresh.issued_at,
                expires_at=refresh.expires_at,
                user_agent=_truncated(user_agent),
                created_ip=client_ip,
                last_used_at=refresh.issued_at,
            )
        )
        return SessionDTO(
            access_token=access.token,
            expires_in=access.expires_in,
            refresh_token=refresh.token,
            refresh_expires_at=refresh.expires_at,
        )
