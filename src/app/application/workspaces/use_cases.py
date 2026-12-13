"""Workspaces, members and invitations (`WORKSPACES_SPEC.md`).

Who may change whom follows one rule: a member acts only on members ranked strictly below
them, and grants only roles strictly below their own - except an owner, who may do anything
short of leaving the team without one (K12, K16).
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final

from src.app.application.common.policies.access_policy import (
    Permission,
    Principal,
    allows,
    assert_can,
)
from src.app.application.common.ports.rate_limiter import RateLimiterUnavailableError
from src.app.application.workspaces.dto import (
    InvitationDTO,
    InvitationPreviewDTO,
    MemberDTO,
    OrganizationRefDTO,
    WorkspaceDTO,
)
from src.app.application.workspaces.organizations import lock_team
from src.app.application.workspaces.policies import approvers_in
from src.app.core.errors.base import ForbiddenError, TooManyRequestsError
from src.app.core.logging.logger import get_logger
from src.app.domain.users.errors.user_errors import EmailNotVerifiedError
from src.app.domain.users.value_objects.email import Email
from src.app.domain.workspaces.activity import Action
from src.app.domain.workspaces.entities import (
    INVITATIONS_PER_HOUR,
    MAX_MEMBERS,
    MAX_OWNED_TEAMS,
    MAX_PENDING_INVITATIONS,
    Invitation,
    Membership,
    Workspace,
    hash_invitation_secret,
    new_invitation_secret,
)
from src.app.domain.workspaces.errors import (
    AlreadyMemberError,
    FourEyesQuorumError,
    InvalidRoleError,
    InvitationLimitError,
    InvitationMismatchError,
    InvitationNotFoundError,
    LastOwnerError,
    MemberNotFoundError,
    OrganizationManagedError,
    PersonalWorkspaceError,
    WorkspaceLimitError,
    WorkspaceNotFoundError,
)
from src.app.domain.workspaces.organizations import OrgAction
from src.app.domain.workspaces.value_objects import INVITABLE_ROLES, Role, WorkspaceName

if TYPE_CHECKING:
    from src.app.application.common.ports.rate_limiter import RateLimiter
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.application.workspaces.mailer import InvitationMailer
    from src.app.domain.users.repositories.user_repository import UserRepository
    from src.app.domain.users.value_objects.user_id import UserId
    from src.app.domain.workspaces.activity import ActivityLog
    from src.app.domain.workspaces.organizations import (
        OrganizationActivityLog,
        OrganizationRepository,
    )
    from src.app.domain.workspaces.policy import WorkspacePolicyRepository
    from src.app.domain.workspaces.repositories import (
        InvitationRepository,
        WorkspaceRepository,
    )
    from src.app.domain.workspaces.value_objects import WorkspaceId

logger = get_logger(__name__)

_INVITE_WINDOW_SECONDS: Final = 3600


def _outranks(actor: Role, other: Role) -> bool:
    return actor is Role.OWNER or actor.rank > other.rank


def _role(raw: str) -> Role:
    try:
        return Role(raw)
    except ValueError as exc:
        raise InvalidRoleError("Unknown role.") from exc


def _dto(
    workspace: Workspace,
    role: Role,
    member_count: int,
    organization: OrganizationRefDTO | None = None,
) -> WorkspaceDTO:
    return WorkspaceDTO(
        id=str(workspace.id),
        kind=workspace.kind.value,
        name=workspace.name.value,
        role=role.value,
        member_count=member_count,
        created_at=workspace.created_at,
        organization=organization,
    )


async def _organization_ref(
    organizations: OrganizationRepository, workspace: Workspace, actor: Principal
) -> OrganizationRefDTO | None:
    if workspace.organization_id is None:
        return None
    organization = await organizations.get(workspace.organization_id)
    if organization is None:
        return None
    role = actor.org_role_in(workspace.organization_id)
    return OrganizationRefDTO(
        id=str(organization.id),
        name=organization.name.value,
        role=None if role is None else role.value,
    )


def _invitation_dto(invitation: Invitation) -> InvitationDTO:
    assert invitation.id is not None
    return InvitationDTO(
        id=invitation.id,
        email=invitation.email,
        role=invitation.role.value,
        created_at=invitation.created_at,
        expires_at=invitation.expires_at,
    )


async def _shared(
    workspaces: WorkspaceRepository, workspace_id: WorkspaceId, *, lock: bool
) -> Workspace:
    found = await (workspaces.lock if lock else workspaces.get)(workspace_id)
    if found is None:
        raise WorkspaceNotFoundError
    if found.is_personal:
        raise PersonalWorkspaceError
    return found


async def _log(
    activity: ActivityLog,
    workspace_id: WorkspaceId,
    actor: Principal,
    action: Action,
    **details: object,
) -> None:
    """Into the action's own transaction (POLICIES_SPEC P11)."""
    await activity.record(workspace_id, actor.user_id, action, dict(details), datetime.now(UTC))


async def _keep_approvers(
    policies: WorkspacePolicyRepository, workspaces: WorkspaceRepository, workspace_id: WorkspaceId
) -> None:
    """FOUR_EYES_SPEC F2: with four-eyes on, the second approver cannot step away."""
    if not (await policies.get(workspace_id)).four_eyes:
        return
    if await approvers_in(workspaces, workspace_id) <= 2:
        raise FourEyesQuorumError


class LoadPrincipal:
    """Once per authenticated request, so every decision in it reads the same roles and none
    of them reads a token's stale claim (K5)."""

    def __init__(self, workspaces: WorkspaceRepository) -> None:
        self._workspaces = workspaces

    async def execute(self, user_id: UserId) -> Principal:
        personal = await self._workspaces.personal_of(user_id)
        if personal is None:
            # Every user is created with one and the migration gave one to everybody before.
            raise WorkspaceNotFoundError
        roles = await self._workspaces.roles_of(user_id)
        return Principal(
            user_id=user_id,
            personal_workspace_id=personal.id,
            roles=roles.workspaces,
            organizations=roles.organizations,
        )


class ListWorkspaces:
    def __init__(self, workspaces: WorkspaceRepository) -> None:
        self._workspaces = workspaces

    async def execute(self, actor: Principal) -> list[WorkspaceDTO]:
        return [
            _dto(
                listing.workspace,
                listing.role,
                listing.member_count,
                None
                if listing.workspace.organization_id is None
                else OrganizationRefDTO(
                    id=str(listing.workspace.organization_id),
                    name=listing.organization_name or "",
                    role=None
                    if listing.organization_role is None
                    else listing.organization_role.value,
                ),
            )
            for listing in await self._workspaces.list_for(actor.user_id)
        ]


class GetWorkspace:
    def __init__(
        self, workspaces: WorkspaceRepository, organizations: OrganizationRepository
    ) -> None:
        self._workspaces = workspaces
        self._organizations = organizations

    async def execute(self, actor: Principal, workspace_id: WorkspaceId) -> WorkspaceDTO:
        assert_can(actor, workspace_id, Permission.VIEW)
        workspace = await self._workspaces.get(workspace_id)
        role = actor.role_in(workspace_id)
        if workspace is None or role is None:
            raise WorkspaceNotFoundError
        return _dto(
            workspace,
            role,
            await self._workspaces.count_members(workspace_id),
            await _organization_ref(self._organizations, workspace, actor),
        )


class CreateTeam:
    def __init__(self, workspaces: WorkspaceRepository, unit_of_work: UnitOfWork) -> None:
        self._workspaces = workspaces
        self._unit_of_work = unit_of_work

    async def execute(self, actor: Principal, name: str) -> WorkspaceDTO:
        parsed = WorkspaceName.parse(name)
        if await self._workspaces.count_owned_standalone_teams(actor.user_id) >= MAX_OWNED_TEAMS:
            raise WorkspaceLimitError(MAX_OWNED_TEAMS)
        workspace = Workspace.team(parsed)
        await self._workspaces.add(
            workspace,
            Membership(workspace.id, actor.user_id, Role.OWNER, workspace.created_at),
        )
        await self._unit_of_work.commit()
        return _dto(workspace, Role.OWNER, 1)


class RenameWorkspace:
    def __init__(
        self,
        workspaces: WorkspaceRepository,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
        organizations: OrganizationRepository,
    ) -> None:
        self._workspaces = workspaces
        self._unit_of_work = unit_of_work
        self._activity = activity
        self._organizations = organizations

    async def execute(self, actor: Principal, workspace_id: WorkspaceId, name: str) -> WorkspaceDTO:
        assert_can(actor, workspace_id, Permission.MANAGE)
        workspace = await _shared(self._workspaces, workspace_id, lock=False)
        parsed = WorkspaceName.parse(name)
        await self._workspaces.set_name(workspace_id, parsed.value)
        await _log(self._activity, workspace_id, actor, Action.WORKSPACE_RENAMED, name=parsed.value)
        await self._unit_of_work.commit()
        role = actor.role_in(workspace_id)
        assert role is not None
        return _dto(
            Workspace(
                id=workspace.id,
                kind=workspace.kind,
                name=parsed,
                personal_owner_id=None,
                created_at=workspace.created_at,
                organization_id=workspace.organization_id,
            ),
            role,
            await self._workspaces.count_members(workspace_id),
            await _organization_ref(self._organizations, workspace, actor),
        )


class DeleteWorkspace:
    """Soft: every pull from it answers 410 at once, and an owner may restore it within the
    window before the purge takes it for good (K14). A team inside an organisation is locked
    organisation first, and its scope is read again under the lock (A2)."""

    def __init__(
        self,
        workspaces: WorkspaceRepository,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
        organizations: OrganizationRepository,
        organization_activity: OrganizationActivityLog,
    ) -> None:
        self._workspaces = workspaces
        self._unit_of_work = unit_of_work
        self._activity = activity
        self._organizations = organizations
        self._organization_activity = organization_activity

    async def execute(self, actor: Principal, workspace_id: WorkspaceId) -> None:
        assert_can(actor, workspace_id, Permission.OWN)
        team = await lock_team(
            self._workspaces,
            self._organizations,
            self._unit_of_work,
            workspace_id,
            restoring=False,
        )
        # The role was read before the locks; an organisation removal that committed in between
        # deleted the membership, and the owner is no longer one.
        if not allows(await self._workspaces.role_of(workspace_id, actor.user_id), Permission.OWN):
            raise ForbiddenError("You do not have access to this resource.")
        now = datetime.now(UTC)
        await self._workspaces.set_deleted(workspace_id, now)
        await _log(self._activity, workspace_id, actor, Action.WORKSPACE_DELETED)
        if team.organization_id is not None:
            await self._organization_activity.record(
                team.organization_id,
                actor.user_id,
                OrgAction.TEAM_ARCHIVED,
                {"workspace_id": str(workspace_id)},
                now,
            )
        await self._unit_of_work.commit()


class RestoreWorkspace:
    """The principal knows live workspaces only, so ownership of a deleted one is read here -
    before the locks, so a stranger cannot make anybody wait, and again under them. A team of a
    deleted organisation comes back only with the organisation (`409 organization_deleted`)."""

    def __init__(
        self,
        workspaces: WorkspaceRepository,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
        organizations: OrganizationRepository,
        organization_activity: OrganizationActivityLog,
    ) -> None:
        self._workspaces = workspaces
        self._unit_of_work = unit_of_work
        self._activity = activity
        self._organizations = organizations
        self._organization_activity = organization_activity

    async def execute(self, actor: Principal, workspace_id: WorkspaceId) -> WorkspaceDTO:
        now = datetime.now(UTC)
        early = await self._workspaces.get_deleted(workspace_id)
        if early is None or not early.restorable(now):
            raise WorkspaceNotFoundError
        if not allows(
            await self._workspaces.role_of(workspace_id, actor.user_id, include_deleted=True),
            Permission.OWN,
        ):
            raise ForbiddenError("You do not have access to this resource.")
        workspace = await lock_team(
            self._workspaces,
            self._organizations,
            self._unit_of_work,
            workspace_id,
            restoring=True,
        )
        if not workspace.restorable(now):
            raise WorkspaceNotFoundError
        role = await self._workspaces.role_of(workspace_id, actor.user_id, include_deleted=True)
        if not allows(role, Permission.OWN):
            raise ForbiddenError("You do not have access to this resource.")
        await self._workspaces.set_deleted(workspace_id, None)
        await _log(self._activity, workspace_id, actor, Action.WORKSPACE_RESTORED)
        if workspace.organization_id is not None:
            await self._organization_activity.record(
                workspace.organization_id,
                actor.user_id,
                OrgAction.TEAM_RESTORED,
                {"workspace_id": str(workspace_id)},
                now,
            )
        await self._unit_of_work.commit()
        organization = None
        if workspace.organization_id is not None:
            # Live again, so it is the principal's to describe - unless it was loaded before.
            found = await self._organizations.get(workspace.organization_id)
            if found is not None:
                held = actor.org_role_in(workspace.organization_id)
                organization = OrganizationRefDTO(
                    str(found.id), found.name.value, None if held is None else held.value
                )
        return _dto(
            workspace,
            Role.OWNER,
            await self._workspaces.count_members(workspace_id),
            organization,
        )


class ListMembers:
    def __init__(self, workspaces: WorkspaceRepository) -> None:
        self._workspaces = workspaces

    async def execute(self, actor: Principal, workspace_id: WorkspaceId) -> list[MemberDTO]:
        assert_can(actor, workspace_id, Permission.VIEW)
        reveal = allows(actor.role_in(workspace_id), Permission.MANAGE)
        return [
            MemberDTO(
                user_id=member.user_id.value,
                username=member.username,
                email=member.email if reveal else None,
                role=member.role.value,
                joined_at=member.joined_at,
            )
            for member in await self._workspaces.members(workspace_id)
        ]


class ChangeRole:
    def __init__(
        self,
        workspaces: WorkspaceRepository,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
        policies: WorkspacePolicyRepository,
    ) -> None:
        self._workspaces = workspaces
        self._unit_of_work = unit_of_work
        self._activity = activity
        self._policies = policies

    async def execute(
        self, actor: Principal, workspace_id: WorkspaceId, member: UserId, raw_role: str
    ) -> MemberDTO:
        role = _role(raw_role)
        assert_can(actor, workspace_id, Permission.MANAGE)
        # The lock is what makes the owner count below true at the moment of the write: two
        # owners demoting each other at once would otherwise both see a second owner.
        await _shared(self._workspaces, workspace_id, lock=True)
        current = await self._workspaces.role_of(workspace_id, member)
        if current is None:
            raise MemberNotFoundError
        mine = actor.role_in(workspace_id)
        assert mine is not None
        if not (_outranks(mine, current) and _outranks(mine, role)) and member != actor.user_id:
            raise ForbiddenError("You can only change members and grant roles below your own.")
        if member == actor.user_id and role.rank > current.rank:
            raise ForbiddenError("You cannot raise your own role.")
        if (
            current is Role.OWNER
            and role is not Role.OWNER
            and await self._workspaces.count_owners(workspace_id) <= 1
        ):
            raise LastOwnerError
        if current.at_least(Role.ADMIN) and not role.at_least(Role.ADMIN):
            await _keep_approvers(self._policies, self._workspaces, workspace_id)
        await self._workspaces.set_role(workspace_id, member, role)
        await _log(
            self._activity,
            workspace_id,
            actor,
            Action.MEMBER_ROLE_CHANGED,
            user_id=member.value,
            old=current.value,
            new=role.value,
        )
        await self._unit_of_work.commit()
        for listing in await self._workspaces.members(workspace_id):
            if listing.user_id == member:
                return MemberDTO(
                    user_id=member.value,
                    username=listing.username,
                    email=listing.email,
                    role=listing.role.value,
                    joined_at=listing.joined_at,
                )
        raise MemberNotFoundError


class RemoveMember:
    """Removing someone needs to outrank them; leaving needs nothing but not being the last
    owner."""

    def __init__(
        self,
        workspaces: WorkspaceRepository,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
        policies: WorkspacePolicyRepository,
    ) -> None:
        self._workspaces = workspaces
        self._unit_of_work = unit_of_work
        self._activity = activity
        self._policies = policies

    async def execute(self, actor: Principal, workspace_id: WorkspaceId, member: UserId) -> None:
        assert_can(actor, workspace_id, Permission.VIEW)
        await _shared(self._workspaces, workspace_id, lock=True)
        current = await self._workspaces.role_of(workspace_id, member)
        if current is None:
            raise MemberNotFoundError
        if member != actor.user_id:
            mine = actor.role_in(workspace_id)
            if not allows(mine, Permission.MANAGE) or mine is None or not _outranks(mine, current):
                raise ForbiddenError("You can only remove members below your own role.")
        if current is Role.OWNER and await self._workspaces.count_owners(workspace_id) <= 1:
            raise LastOwnerError
        if current.at_least(Role.ADMIN):
            await _keep_approvers(self._policies, self._workspaces, workspace_id)
        await self._workspaces.remove_member(workspace_id, member)
        await _log(
            self._activity,
            workspace_id,
            actor,
            Action.MEMBER_LEFT if member == actor.user_id else Action.MEMBER_REMOVED,
            user_id=member.value,
            role=current.value,
        )
        await self._unit_of_work.commit()


class ListInvitations:
    def __init__(self, invitations: InvitationRepository) -> None:
        self._invitations = invitations

    async def execute(self, actor: Principal, workspace_id: WorkspaceId) -> list[InvitationDTO]:
        assert_can(actor, workspace_id, Permission.MANAGE)
        return [
            _invitation_dto(invitation)
            for invitation in await self._invitations.pending(workspace_id, datetime.now(UTC))
        ]


async def spend_invitation(limiter: RateLimiter, actor: Principal) -> None:
    """Fails closed: each invitation is an email sent on our domain to an address a stranger
    chose, and losing the limiter must not turn that into an open relay (K18). Team and
    organisation invitations share the one allowance per inviter (D8)."""
    try:
        decision = await limiter.consume(
            f"invite:user:{actor.user_id}",
            limit=INVITATIONS_PER_HOUR,
            window_seconds=_INVITE_WINDOW_SECONDS,
        )
    except RateLimiterUnavailableError as exc:
        raise TooManyRequestsError("Invitations are paused.", _INVITE_WINDOW_SECONDS) from exc
    if not decision.allowed:
        raise TooManyRequestsError("Too many invitations.", decision.retry_after_seconds)


class InviteMember:
    def __init__(
        self,
        workspaces: WorkspaceRepository,
        invitations: InvitationRepository,
        users: UserRepository,
        limiter: RateLimiter,
        mailer: InvitationMailer,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
    ) -> None:
        self._workspaces = workspaces
        self._invitations = invitations
        self._users = users
        self._limiter = limiter
        self._mailer = mailer
        self._unit_of_work = unit_of_work
        self._activity = activity

    async def execute(
        self, actor: Principal, workspace_id: WorkspaceId, raw_email: str, raw_role: str
    ) -> InvitationDTO:
        role = _role(raw_role)
        email = Email(raw_email).value
        assert_can(actor, workspace_id, Permission.MANAGE)
        mine = actor.role_in(workspace_id)
        if role not in INVITABLE_ROLES or mine is None or not _outranks(mine, role):
            raise ForbiddenError("You can only invite to roles below your own.")
        inviter = await self._users.get_by_id(actor.user_id)
        if inviter is None or not inviter.is_email_verified:
            # W14: each invitation is mail on our domain carrying a workspace name the sender
            # chose; an account that never proved its own address may not send any.
            raise EmailNotVerifiedError
        workspace = await _shared(self._workspaces, workspace_id, lock=True)
        if workspace.organization_id is not None:
            raise OrganizationManagedError

        now = datetime.now(UTC)
        if await self._workspaces.has_member_with_email(workspace_id, email):
            raise AlreadyMemberError
        pending = await self._invitations.count_pending(workspace_id, now)
        if pending >= MAX_PENDING_INVITATIONS:
            raise InvitationLimitError(f"{MAX_PENDING_INVITATIONS} pending invitations")
        if await self._workspaces.count_members(workspace_id) + pending >= MAX_MEMBERS:
            raise InvitationLimitError(f"{MAX_MEMBERS} members")
        await self._throttle(actor)

        secret = new_invitation_secret()
        await self._invitations.revoke_for_email(workspace_id, email, now)
        stored = await self._invitations.add(
            Invitation.issue(
                workspace_id=workspace_id,
                email=email,
                role=role,
                token_hash=hash_invitation_secret(secret),
                invited_by=actor.user_id,
                at=now,
            )
        )
        await _log(
            self._activity,
            workspace_id,
            actor,
            Action.INVITATION_SENT,
            email=email,
            role=role.value,
        )
        await self._unit_of_work.commit()

        await self._mailer.send(
            to=email,
            token=secret,
            workspace=workspace.name.value,
            role=role.value,
            inviter=None if inviter.username is None else str(inviter.username),
        )
        return _invitation_dto(stored)

    async def _throttle(self, actor: Principal) -> None:
        await spend_invitation(self._limiter, actor)


class RevokeInvitation:
    def __init__(
        self,
        invitations: InvitationRepository,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
    ) -> None:
        self._invitations = invitations
        self._unit_of_work = unit_of_work
        self._activity = activity

    async def execute(
        self, actor: Principal, workspace_id: WorkspaceId, invitation_id: int
    ) -> None:
        assert_can(actor, workspace_id, Permission.MANAGE)
        if not await self._invitations.revoke(workspace_id, invitation_id, datetime.now(UTC)):
            raise InvitationNotFoundError
        await _log(
            self._activity,
            workspace_id,
            actor,
            Action.INVITATION_REVOKED,
            invitation_id=invitation_id,
        )
        await self._unit_of_work.commit()


class InspectInvitation:
    """What the accept page shows before anybody commits to anything."""

    def __init__(self, invitations: InvitationRepository) -> None:
        self._invitations = invitations

    async def execute(self, token: str) -> InvitationPreviewDTO:
        found = await self._invitations.find_open(hash_invitation_secret(token), datetime.now(UTC))
        if found is None:
            raise InvitationNotFoundError
        return InvitationPreviewDTO(
            workspace_name=found.workspace_name,
            role=found.invitation.role.value,
            invited_by=found.invited_by,
            email=found.invitation.email,
            expires_at=found.invitation.expires_at,
        )


class AcceptInvitation:
    def __init__(
        self,
        workspaces: WorkspaceRepository,
        invitations: InvitationRepository,
        users: UserRepository,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
    ) -> None:
        self._workspaces = workspaces
        self._invitations = invitations
        self._users = users
        self._unit_of_work = unit_of_work
        self._activity = activity

    async def execute(self, actor: Principal, token: str) -> WorkspaceDTO:
        now = datetime.now(UTC)
        found = await self._invitations.find_open(hash_invitation_secret(token), now)
        if found is None:
            raise InvitationNotFoundError
        invitation = found.invitation
        user = await self._users.get_by_id(actor.user_id)
        # A forwarded or leaked link must not let a different account in (K17).
        if user is None or not user.is_email_verified or str(user.email) != invitation.email:
            raise InvitationMismatchError

        workspace = await self._workspaces.lock(invitation.workspace_id)
        if workspace is None or invitation.id is None:
            raise InvitationNotFoundError
        if not await self._invitations.mark_accepted(invitation.id, now):
            raise InvitationNotFoundError
        role = actor.role_in(workspace.id)
        if role is None:
            if await self._workspaces.count_members(workspace.id) >= MAX_MEMBERS:
                raise InvitationLimitError(f"{MAX_MEMBERS} members")
            await self._workspaces.add_member(
                Membership(workspace.id, actor.user_id, invitation.role, now)
            )
            await _log(
                self._activity,
                workspace.id,
                actor,
                Action.MEMBER_JOINED,
                role=invitation.role.value,
            )
            role = invitation.role
        await self._unit_of_work.commit()
        return _dto(workspace, role, await self._workspaces.count_members(workspace.id))
