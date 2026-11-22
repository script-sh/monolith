from __future__ import annotations

from typing import TYPE_CHECKING

from src.app.domain.users.value_objects.revocation_reason import RevocationReason

if TYPE_CHECKING:
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.application.users.services.access_revoker import AccessRevoker
    from src.app.domain.users.repositories.refresh_token_repository import (
        RefreshTokenRepository,
    )
    from src.app.domain.users.value_objects.user_id import UserId


class LogoutEverywhere:
    def __init__(
        self,
        refresh_tokens: RefreshTokenRepository,
        access_revoker: AccessRevoker,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._refresh_tokens = refresh_tokens
        self._access_revoker = access_revoker
        self._unit_of_work = unit_of_work

    async def execute(self, user_id: UserId, access_token: str | None = None) -> int:
        """Returns how many sessions were ended. Every access token issued before now is
        refused as well, not only the caller's: the other devices are what this is for."""
        revoked = await self._refresh_tokens.revoke_all_for_user(user_id, RevocationReason.LOGOUT)
        await self._access_revoker.revoke_all_for(user_id)
        await self._access_revoker.revoke(access_token)
        await self._unit_of_work.commit()
        return revoked
