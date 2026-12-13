from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from src.app.application.common.ports.one_time_token import TokenPurpose
from src.app.domain.users.errors.user_errors import (
    InvalidCredentialsError,
    InvalidReactivationTokenError,
    InvalidUserIdError,
    WeakPasswordError,
)
from src.app.domain.users.value_objects.password import RawPassword
from src.app.domain.users.value_objects.revocation_reason import RevocationReason
from src.app.domain.users.value_objects.user_id import UserId
from src.app.domain.workspaces.errors import SoleOwnerError
from src.app.domain.workspaces.organizations import OrgRole
from src.app.domain.workspaces.value_objects import Role

if TYPE_CHECKING:
    from src.app.application.common.ports.one_time_token import OneTimeTokens
    from src.app.application.common.ports.password_hasher import PasswordHasher
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.application.users.services.access_revoker import AccessRevoker
    from src.app.domain.users.repositories.refresh_token_repository import (
        RefreshTokenRepository,
    )
    from src.app.domain.users.repositories.user_repository import UserRepository
    from src.app.domain.workspaces.organizations import OrganizationRepository
    from src.app.domain.workspaces.repositories import WorkspaceRepository


class DeactivateAccount:
    """Leaving is reversible for a grace period, then a job deletes the row for good.

    The password is required even though the caller is authenticated: losing an account is
    not something a stolen access token should be able to do.
    """

    def __init__(
        self,
        users: UserRepository,
        refresh_tokens: RefreshTokenRepository,
        hasher: PasswordHasher,
        access_revoker: AccessRevoker,
        workspaces: WorkspaceRepository,
        organizations: OrganizationRepository,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._users = users
        self._workspaces = workspaces
        self._organizations = organizations
        self._refresh_tokens = refresh_tokens
        self._hasher = hasher
        self._access_revoker = access_revoker
        self._unit_of_work = unit_of_work

    async def execute(
        self, user_id: UserId, password: str, access_token: str | None = None
    ) -> None:
        user = await self._users.get_by_id(user_id)
        if user is None or user.password_hash is None:
            raise InvalidCredentialsError
        try:
            presented = RawPassword(password)
        except WeakPasswordError as exc:
            raise InvalidCredentialsError from exc
        if not await self._hasher.verify(presented, user.password_hash):
            raise InvalidCredentialsError
        await self._settle_teams(user_id)

        user.soft_delete()
        await self._users.update(user)
        await self._refresh_tokens.revoke_all_for_user(user_id, RevocationReason.LOGOUT)
        await self._access_revoker.revoke_all_for(user_id)
        await self._access_revoker.revoke(access_token)
        await self._unit_of_work.commit()

    async def _settle_teams(self, user_id: UserId) -> None:
        """Refused while the user is the only owner of an organisation or a standalone team
        others still belong to; one with nobody else in it goes with the account
        (WORKSPACES_SPEC K13). Organisations first and in id order, each locked and recounted,
        then standalone teams; a team inside an organisation never blocks (D9)."""
        now = datetime.now(UTC)
        for organization_id in await self._organizations.owned_by(user_id):
            if await self._organizations.lock(organization_id) is None:
                continue
            if await self._organizations.role_of(organization_id, user_id) is not OrgRole.OWNER:
                continue
            owners = await self._organizations.count_owners(organization_id)
            members = await self._organizations.count_members(organization_id)
            if owners <= 1 and members > 1:
                raise SoleOwnerError
            if members <= 1:
                await self._organizations.set_deleted(organization_id, now)
        for workspace_id, _, _ in await self._workspaces.standalone_teams_of_owner(user_id):
            if await self._workspaces.lock(workspace_id) is None:
                continue
            if await self._workspaces.role_of(workspace_id, user_id) is not Role.OWNER:
                continue
            owners = await self._workspaces.count_owners(workspace_id)
            members = await self._workspaces.count_members(workspace_id)
            if owners <= 1 and members > 1:
                raise SoleOwnerError
            if members <= 1:
                await self._workspaces.set_deleted(workspace_id, now)


class ConfirmReactivation:
    def __init__(
        self,
        users: UserRepository,
        tokens: OneTimeTokens,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._users = users
        self._tokens = tokens
        self._unit_of_work = unit_of_work

    async def execute(self, token: str) -> None:
        """No session is issued: proving control of the mailbox restores the account, and
        the owner then logs in as usual."""
        subject = await self._tokens.consume(TokenPurpose.ACCOUNT_REACTIVATION, token)
        if subject is None:
            raise InvalidReactivationTokenError

        try:
            user_id = UserId(int(subject))
        except (TypeError, ValueError, InvalidUserIdError) as exc:
            raise InvalidReactivationTokenError from exc

        user = await self._users.find_deactivated_by_id(user_id)
        if user is None:
            # Already active, or purged. Either way there is nothing to restore.
            raise InvalidReactivationTokenError
        user.reactivate()
        await self._users.update(user)
        await self._unit_of_work.commit()
