"""Organisation invitations (`ORGANIZATIONS_SPEC.md` D8), mirroring the team ones (K15-K18).

An invitation puts a person into the organisation and, optionally, into one of its teams. The
organisation membership is the point of it and is always applied; the team grant is a courtesy
that is skipped, never refused, when the team has gone or filled up since (D8).
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from src.app.application.common.policies.access_policy import (
    OrgPermission,
    Principal,
    assert_can_in_organization,
)
from src.app.application.workspaces.dto import (
    OrgInvitationAcceptedDTO,
    OrgInvitationDTO,
    OrgInvitationPreviewDTO,
)
from src.app.application.workspaces.organizations import (
    _log,
    _org_role,
    _organization_dto,
    _team_log,
    _team_role,
    lock_organization,
)
from src.app.application.workspaces.use_cases import spend_invitation
from src.app.core.errors.base import ForbiddenError
from src.app.domain.users.errors.user_errors import EmailNotVerifiedError
from src.app.domain.users.value_objects.email import Email
from src.app.domain.workspaces.activity import Action
from src.app.domain.workspaces.entities import (
    MAX_MEMBERS,
    Membership,
    hash_invitation_secret,
    new_invitation_secret,
)
from src.app.domain.workspaces.errors import (
    AlreadyMemberError,
    InvalidRoleError,
    InvitationLimitError,
    InvitationMismatchError,
    InvitationNotFoundError,
    WorkspaceNotFoundError,
)
from src.app.domain.workspaces.organizations import (
    GRANT_CAP,
    MAX_ORGANIZATION_MEMBERS,
    MAX_PENDING_ORGANIZATION_INVITATIONS,
    OrgAction,
    OrgInvitation,
    OrgMembership,
    OrgRole,
)
from src.app.domain.workspaces.value_objects import Role

if TYPE_CHECKING:
    from src.app.application.common.ports.rate_limiter import RateLimiter
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.application.workspaces.mailer import InvitationMailer
    from src.app.domain.users.repositories.user_repository import UserRepository
    from src.app.domain.workspaces.activity import ActivityLog
    from src.app.domain.workspaces.organizations import (
        OrganizationActivityLog,
        OrganizationId,
        OrganizationRepository,
        OrgInvitationRepository,
    )
    from src.app.domain.workspaces.repositories import WorkspaceRepository
    from src.app.domain.workspaces.value_objects import WorkspaceId


def _dto(invitation: OrgInvitation) -> OrgInvitationDTO:
    assert invitation.id is not None
    return OrgInvitationDTO(
        id=invitation.id,
        email=invitation.email,
        role=invitation.role.value,
        team_id=None if invitation.team_id is None else str(invitation.team_id),
        team_role=(
            None
            if invitation.team_id is None or invitation.team_role is None
            else invitation.team_role.value
        ),
        created_at=invitation.created_at,
        expires_at=invitation.expires_at,
    )


class ListOrganizationInvitations:
    def __init__(self, invitations: OrgInvitationRepository) -> None:
        self._invitations = invitations

    async def execute(
        self, actor: Principal, organization_id: OrganizationId
    ) -> list[OrgInvitationDTO]:
        assert_can_in_organization(actor, organization_id, OrgPermission.MANAGE)
        return [
            _dto(invitation)
            for invitation in await self._invitations.pending(organization_id, datetime.now(UTC))
        ]


class InviteToOrganization:
    def __init__(
        self,
        organizations: OrganizationRepository,
        workspaces: WorkspaceRepository,
        invitations: OrgInvitationRepository,
        users: UserRepository,
        limiter: RateLimiter,
        mailer: InvitationMailer,
        unit_of_work: UnitOfWork,
        activity: OrganizationActivityLog,
    ) -> None:
        self._organizations = organizations
        self._workspaces = workspaces
        self._invitations = invitations
        self._users = users
        self._limiter = limiter
        self._mailer = mailer
        self._unit_of_work = unit_of_work
        self._activity = activity

    async def execute(
        self,
        actor: Principal,
        organization_id: OrganizationId,
        raw_email: str,
        raw_role: str,
        team_id: WorkspaceId | None,
        raw_team_role: str | None,
    ) -> OrgInvitationDTO:
        role = _org_role(raw_role)
        email = Email(raw_email).value
        team_role = None if raw_team_role is None else _team_role(raw_team_role)
        if (team_id is None) != (team_role is None):
            raise InvalidRoleError("A team invitation needs both a team and a role in it.")
        assert_can_in_organization(actor, organization_id, OrgPermission.MANAGE)
        inviter = await self._users.get_by_id(actor.user_id)
        if inviter is None or not inviter.is_email_verified:
            # W14: each invitation is mail on our domain carrying a name the sender chose; an
            # account that never proved its own address may not send any.
            raise EmailNotVerifiedError
        organization, mine = await lock_organization(
            self._organizations, actor, organization_id, OrgPermission.MANAGE
        )
        if role is OrgRole.OWNER or (role is OrgRole.ADMIN and mine is not OrgRole.OWNER):
            raise ForbiddenError("You can only invite to roles below your own.")
        team_name: str | None = None
        if team_id is not None and team_role is not None:
            if team_role.rank > GRANT_CAP[mine].rank or team_role is Role.OWNER:
                raise ForbiddenError("An invitation cannot grant a team role this high.")
            team = await self._workspaces.get(team_id)
            if team is None or team.is_personal or team.organization_id != organization_id:
                raise WorkspaceNotFoundError
            team_name = team.name.value

        now = datetime.now(UTC)
        members = await self._organizations.members(organization_id)
        if any(member.email == email for member in members):
            raise AlreadyMemberError
        pending = await self._invitations.count_pending(organization_id, now)
        if pending >= MAX_PENDING_ORGANIZATION_INVITATIONS:
            raise InvitationLimitError(
                f"{MAX_PENDING_ORGANIZATION_INVITATIONS} pending invitations", "organisation"
            )
        if len(members) + pending >= MAX_ORGANIZATION_MEMBERS:
            raise InvitationLimitError(f"{MAX_ORGANIZATION_MEMBERS} members", "organisation")
        await spend_invitation(self._limiter, actor)

        secret = new_invitation_secret()
        await self._invitations.revoke_for_email(organization_id, email, now)
        stored = await self._invitations.add(
            OrgInvitation.issue(
                organization_id=organization_id,
                email=email,
                role=role,
                team_id=team_id,
                team_role=team_role,
                token_hash=hash_invitation_secret(secret),
                invited_by=actor.user_id,
                at=now,
            )
        )
        await _log(
            self._activity,
            organization_id,
            actor,
            OrgAction.INVITATION_SENT,
            email=email,
            role=role.value,
            workspace_id=None if team_id is None else str(team_id),
            team_role=None if team_role is None else team_role.value,
        )
        await self._unit_of_work.commit()

        await self._mailer.send_organization(
            to=email,
            token=secret,
            organization=organization.name.value,
            role=role.value,
            team=team_name,
            team_role=None if team_role is None else team_role.value,
            inviter=None if inviter.username is None else str(inviter.username),
        )
        return _dto(stored)


class RevokeOrganizationInvitation:
    def __init__(
        self,
        organizations: OrganizationRepository,
        invitations: OrgInvitationRepository,
        unit_of_work: UnitOfWork,
        activity: OrganizationActivityLog,
    ) -> None:
        self._organizations = organizations
        self._invitations = invitations
        self._unit_of_work = unit_of_work
        self._activity = activity

    async def execute(
        self, actor: Principal, organization_id: OrganizationId, invitation_id: int
    ) -> None:
        await lock_organization(self._organizations, actor, organization_id, OrgPermission.MANAGE)
        if not await self._invitations.revoke(organization_id, invitation_id, datetime.now(UTC)):
            raise InvitationNotFoundError
        await _log(
            self._activity,
            organization_id,
            actor,
            OrgAction.INVITATION_REVOKED,
            invitation_id=invitation_id,
        )
        await self._unit_of_work.commit()


class InspectOrganizationInvitation:
    """What the accept page shows before anybody commits to anything."""

    def __init__(self, invitations: OrgInvitationRepository) -> None:
        self._invitations = invitations

    async def execute(self, token: str) -> OrgInvitationPreviewDTO:
        found = await self._invitations.find_open(hash_invitation_secret(token), datetime.now(UTC))
        if found is None:
            raise InvitationNotFoundError
        return OrgInvitationPreviewDTO(
            organization_name=found.organization_name,
            role=found.invitation.role.value,
            team_name=found.team_name,
            invited_by=found.invited_by,
            email=found.invitation.email,
            expires_at=found.invitation.expires_at,
        )


class AcceptOrganizationInvitation:
    """Lock order: the organisation row, then the team (`CLAUDE.md`). The organisation
    membership and its cap are decided first and stand on their own; the team grant is a second
    step that may be skipped without undoing the first."""

    def __init__(
        self,
        organizations: OrganizationRepository,
        workspaces: WorkspaceRepository,
        invitations: OrgInvitationRepository,
        users: UserRepository,
        unit_of_work: UnitOfWork,
        activity: OrganizationActivityLog,
        team_activity: ActivityLog,
    ) -> None:
        self._organizations = organizations
        self._workspaces = workspaces
        self._invitations = invitations
        self._users = users
        self._unit_of_work = unit_of_work
        self._activity = activity
        self._team_activity = team_activity

    async def execute(self, actor: Principal, token: str) -> OrgInvitationAcceptedDTO:
        now = datetime.now(UTC)
        found = await self._invitations.find_open(hash_invitation_secret(token), now)
        if found is None:
            raise InvitationNotFoundError
        invitation = found.invitation
        user = await self._users.get_by_id(actor.user_id)
        # A forwarded or leaked link must not let a different account in (K17).
        if user is None or not user.is_email_verified or str(user.email) != invitation.email:
            raise InvitationMismatchError

        organization_id = invitation.organization_id
        organization = await self._organizations.lock(organization_id)
        if organization is None or invitation.id is None:
            raise InvitationNotFoundError
        if not await self._invitations.mark_accepted(invitation.id, now):
            raise InvitationNotFoundError

        role = await self._organizations.role_of(organization_id, actor.user_id)
        if role is None:
            if await self._organizations.count_members(organization_id) >= (
                MAX_ORGANIZATION_MEMBERS
            ):
                raise InvitationLimitError(f"{MAX_ORGANIZATION_MEMBERS} members", "organisation")
            await self._organizations.add_member_if_absent(
                OrgMembership(organization_id, actor.user_id, invitation.role, now)
            )
            await _log(
                self._activity,
                organization_id,
                actor,
                OrgAction.MEMBER_JOINED,
                user_id=actor.user_id.value,
                role=invitation.role.value,
                via="invitation",
            )
            role = invitation.role

        granted = False
        if invitation.team_id is not None and invitation.team_role is not None:
            granted = await self._grant_team(
                actor, organization_id, invitation.team_id, invitation.team_role, now
            )
        await self._unit_of_work.commit()
        return OrgInvitationAcceptedDTO(
            organization=_organization_dto(
                organization,
                role,
                await self._organizations.count_members(organization_id),
                await self._organizations.count_teams(organization_id),
            ),
            team_id=None if invitation.team_id is None else str(invitation.team_id),
            team_granted=granted,
        )

    async def _grant_team(
        self,
        actor: Principal,
        organization_id: OrganizationId,
        team_id: WorkspaceId,
        wanted: Role,
        now: datetime,
    ) -> bool:
        """True when the person ends up in the team at `wanted` or higher. A role is raised,
        never lowered, and a person already in the team needs no room (N2)."""
        team = await self._workspaces.lock(team_id)
        if team is None or team.is_personal or team.organization_id != organization_id:
            return False
        current = await self._workspaces.role_of(team_id, actor.user_id)
        if current is None:
            if await self._workspaces.count_members(team_id) >= MAX_MEMBERS:
                return False
            await self._workspaces.add_member(Membership(team_id, actor.user_id, wanted, now))
            await _team_log(
                self._team_activity,
                team_id,
                actor,
                Action.MEMBER_JOINED,
                user_id=actor.user_id.value,
                role=wanted.value,
                via="organization_invitation",
            )
        elif wanted.rank > current.rank:
            await self._workspaces.set_role(team_id, actor.user_id, wanted)
            await _team_log(
                self._team_activity,
                team_id,
                actor,
                Action.MEMBER_ROLE_CHANGED,
                user_id=actor.user_id.value,
                old=current.value,
                new=wanted.value,
                via="organization_invitation",
            )
        else:
            return True
        await _log(
            self._activity,
            organization_id,
            actor,
            OrgAction.TEAM_MEMBER_GRANTED,
            workspace_id=str(team_id),
            user_id=actor.user_id.value,
            role=wanted.value,
            via="invitation",
        )
        return True
