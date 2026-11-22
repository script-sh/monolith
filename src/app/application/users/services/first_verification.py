from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from src.app.domain.users.value_objects.revocation_reason import RevocationReason

if TYPE_CHECKING:
    from src.app.application.users.services.access_revoker import AccessRevoker
    from src.app.domain.users.entities.user import User
    from src.app.domain.users.identities.identity import IdentityRepository
    from src.app.domain.users.mfa.repository import MfaRepository
    from src.app.domain.users.repositories.api_token_repository import ApiTokenRepository
    from src.app.domain.users.repositories.refresh_token_repository import (
        RefreshTokenRepository,
    )


class FirstVerification:
    """What an address proven for the first time does to what was set up before the proof
    (`AUTH_HARDENING.md` D23).

    Registering never proved the address (D2), so whoever registered it may not own it, and
    whatever they attached - a linked provider, an access token, an authenticator - is theirs and
    not the owner's: all of it is removed. When the proof is an **emailed code** the person has
    just shown they do not need the password, so it is cleared too, and every session ends. On a
    **verification link** the registrant and the owner cannot be told apart, and clearing the
    password or ending the session would punish everyone who registered honestly and clicked the
    link; they stay, and a reset of the password ends them.

    Does nothing for an account that is already verified, so a routine sign-in by code costs
    nothing. The caller persists the user and commits.
    """

    def __init__(
        self,
        identities: IdentityRepository,
        api_tokens: ApiTokenRepository,
        mfa: MfaRepository,
        refresh_tokens: RefreshTokenRepository,
        access_revoker: AccessRevoker,
    ) -> None:
        self._identities = identities
        self._api_tokens = api_tokens
        self._mfa = mfa
        self._refresh_tokens = refresh_tokens
        self._access_revoker = access_revoker

    async def apply(self, user: User, *, by_emailed_code: bool) -> None:
        if user.is_email_verified:
            return
        assert user.id is not None
        user.verify_email()
        await self._identities.remove_all(user.id)
        await self._api_tokens.revoke_all(user.id, datetime.now(UTC))
        await self._mfa.delete(user.id)
        if not by_emailed_code:
            return
        user.clear_password()
        await self._refresh_tokens.revoke_all_for_user(user.id, RevocationReason.LOGOUT)
        await self._access_revoker.revoke_all_for(user.id)
