from __future__ import annotations

from typing import TYPE_CHECKING

from src.app.domain.users.errors.user_errors import (
    InvalidCredentialsError,
    WeakPasswordError,
)
from src.app.domain.users.value_objects.password import RawPassword
from src.app.domain.users.value_objects.revocation_reason import RevocationReason

if TYPE_CHECKING:
    from src.app.application.common.ports.password_hasher import PasswordHasher
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.application.users.services.access_revoker import AccessRevoker
    from src.app.domain.users.repositories.refresh_token_repository import (
        RefreshTokenRepository,
    )
    from src.app.domain.users.repositories.user_repository import UserRepository
    from src.app.domain.users.value_objects.user_id import UserId


class ChangePassword:
    """Ends every other session, because the reason to change a password is usually the
    belief that somebody else has it."""

    def __init__(
        self,
        users: UserRepository,
        refresh_tokens: RefreshTokenRepository,
        hasher: PasswordHasher,
        access_revoker: AccessRevoker,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._users = users
        self._refresh_tokens = refresh_tokens
        self._hasher = hasher
        self._access_revoker = access_revoker
        self._unit_of_work = unit_of_work

    async def execute(
        self,
        user_id: UserId,
        current_password: str,
        new_password: str,
        access_token: str | None = None,
    ) -> None:
        raw_new = RawPassword(new_password)
        user = await self._users.get_by_id(user_id)
        if user is None or user.password_hash is None:
            raise InvalidCredentialsError

        # Re-checked even though the caller is authenticated, so a stolen access token cannot
        # take the account over for good; a too-short one is wrong, not invalid input.
        try:
            presented = RawPassword(current_password)
        except WeakPasswordError as exc:
            raise InvalidCredentialsError from exc
        if not await self._hasher.verify(presented, user.password_hash):
            raise InvalidCredentialsError

        user.change_password(await self._hasher.hash(raw_new))
        await self._users.update(user)
        await self._refresh_tokens.revoke_all_for_user(user_id, RevocationReason.LOGOUT)
        await self._access_revoker.revoke_all_for(user_id)
        await self._access_revoker.revoke(access_token)
        await self._unit_of_work.commit()
