"""Organisations: who runs them, which teams they hold, and how people reach those teams
(`ORGANIZATIONS_SPEC.md`).

An organisation role runs the organisation and grants nothing inside a team (D3): a person
reaches a team only through its member list, by an explicit join (D6). Every path that touches
more than one row takes the organisation row first, then the team (`CLAUDE.md`, lock order), and
re-reads the caller's role under the lock, because the role in the `Principal` was read before
anybody else's change could commit.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Final

from src.app.application.common.policies.access_policy import (
    OrgPermission,
    Permission,
    Principal,
    assert_can,
    assert_can_in_organization,
    org_allows,
)
from src.app.application.workspaces.dto import (
    DetachedDTO,
    MemberDTO,
    OrganizationDTO,
    OrganizationRefDTO,
    OrgMemberDTO,
    TeamOwnerDTO,
    TeamSummaryDTO,
    WorkspaceDTO,
)
from src.app.core.errors.base import ForbiddenError
from src.app.domain.workspaces.activity import Action
from src.app.domain.workspaces.entities import (
    MAX_MEMBERS,
    RESTORE_WINDOW,
    Membership,
    Workspace,
)
from src.app.domain.workspaces.errors import (
    AlreadyMemberError,
    InvalidRoleError,
    InvitationLimitError,
    LastOwnerError,
    MemberNotFoundError,
    NotOrganizationMemberError,
    OrganizationDeletedError,
    OrganizationLimitError,
    OrganizationNotFoundError,
    OrganizationRequiredError,
    OrganizationTeamLimitError,
    PersonalWorkspaceError,
    TeamInOrganizationError,
    TeamWithoutOwnerError,
    WorkspaceNotFoundError,
)
from src.app.domain.workspaces.organizations import (
    GRANT_CAP,
    MAX_ORGANIZATION_MEMBERS,
    MAX_OWNED_ORGANIZATIONS,
    MAX_TEAMS_PER_ORGANIZATION,
    OrgAction,
    Organization,
    OrganizationId,
    OrgMembership,
    OrgRole,
)
from src.app.domain.workspaces.value_objects import Role, WorkspaceName

if TYPE_CHECKING:
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.domain.ai.providers import ProviderRepository
    from src.app.domain.users.value_objects.user_id import UserId
    from src.app.domain.workspaces.activity import ActivityLog
    from src.app.domain.workspaces.organizations import (
        OrganizationActivityLog,
        OrganizationRepository,
        TeamSummary,
    )
    from src.app.domain.workspaces.repositories import InvitationRepository, WorkspaceRepository
    from src.app.domain.workspaces.value_objects import WorkspaceId

_RESTARTS: Final = 3


def _org_role(raw: str) -> OrgRole:
    try:
        return OrgRole(raw)
    except ValueError as exc:
        raise InvalidRoleError("Unknown role.") from exc


def _team_role(raw: str) -> Role:
    try:
        return Role(raw)
    except ValueError as exc:
        raise InvalidRoleError("Unknown role.") from exc


def _org_outranks(actor: OrgRole, other: OrgRole) -> bool:
    return actor is OrgRole.OWNER or actor.rank > other.rank


def _organization_dto(
    organization: Organization, role: OrgRole, member_count: int, team_count: int
) -> OrganizationDTO:
    return OrganizationDTO(
        id=str(organization.id),
        name=organization.name.value,
        role=role.value,
        member_count=member_count,
        team_count=team_count,
        created_at=organization.created_at,
    )


def _summary_dto(summary: TeamSummary) -> TeamSummaryDTO:
    return TeamSummaryDTO(
        id=str(summary.workspace.id),
        name=summary.workspace.name.value,
        member_count=summary.member_count,
        machine_count=summary.machine_count,
        spend_month_usd=format(summary.spend_month_usd, "f"),
        my_role=None if summary.my_role is None else summary.my_role.value,
        owners=[TeamOwnerDTO(user.value, username) for user, username in summary.owners],
        created_at=summary.workspace.created_at,
    )


async def _log(
    activity: OrganizationActivityLog,
    organization_id: OrganizationId,
    actor: Principal,
    action: OrgAction,
    **details: Any,
) -> None:
    await activity.record(organization_id, actor.user_id, action, details, datetime.now(UTC))


async def _team_log(
    activity: ActivityLog,
    workspace_id: WorkspaceId,
    actor: Principal | None,
    action: Action,
    **details: Any,
) -> None:
    await activity.record(
        workspace_id, None if actor is None else actor.user_id, action, details, datetime.now(UTC)
    )


async def lock_organization(
    organizations: OrganizationRepository,
    actor: Principal,
    organization_id: OrganizationId,
    permission: OrgPermission,
) -> tuple[Organization, OrgRole]:
    """The organisation row first, then the caller's role read again under it: a removal that
    committed after the `Principal` was loaded must not be answered with the old role."""
    assert_can_in_organization(actor, organization_id, permission)
    organization = await organizations.lock(organization_id)
    if organization is None:
        raise OrganizationNotFoundError
    role = await organizations.role_of(organization_id, actor.user_id)
    if not org_allows(role, permission) or role is None:
        raise ForbiddenError("You do not have access to this resource.")
    return organization, role


async def lock_team(
    workspaces: WorkspaceRepository,
    organizations: OrganizationRepository,
    unit_of_work: UnitOfWork,
    workspace_id: WorkspaceId,
    *,
    restoring: bool,
    within: OrganizationId | None = None,
) -> Workspace:
    """Locks a team in the order its scope demands: the organisation row, then the team, and
    then the team's organisation read again - a detach may commit between the unlocked read
    and the team lock, in which case everything is released and taken again under the new
    scope (A2, edge 9i)."""
    for _ in range(_RESTARTS):
        team = await (workspaces.get_deleted if restoring else workspaces.get)(workspace_id)
        if team is None:
            raise WorkspaceNotFoundError
        if team.is_personal:
            raise PersonalWorkspaceError
        if within is not None and team.organization_id != within:
            raise WorkspaceNotFoundError
        if team.organization_id is not None:
            organization = await organizations.lock(team.organization_id, include_deleted=restoring)
            if organization is None:
                raise WorkspaceNotFoundError
            if restoring and organization.deleted_at is not None:
                raise OrganizationDeletedError
        locked = await workspaces.lock(workspace_id, include_deleted=restoring)
        if locked is None or restoring != (locked.deleted_at is not None):
            raise WorkspaceNotFoundError
        if locked.organization_id == team.organization_id:
            return locked
        await unit_of_work.rollback()
    raise WorkspaceNotFoundError


class CreateOrganization:
    def __init__(
        self,
        organizations: OrganizationRepository,
        unit_of_work: UnitOfWork,
        activity: OrganizationActivityLog,
    ) -> None:
        self._organizations = organizations
        self._unit_of_work = unit_of_work
        self._activity = activity

    async def execute(self, actor: Principal, name: str) -> OrganizationDTO:
        parsed = WorkspaceName.parse(name)
        if len(await self._organizations.owned_by(actor.user_id)) >= MAX_OWNED_ORGANIZATIONS:
            raise OrganizationLimitError(MAX_OWNED_ORGANIZATIONS)
        now = datetime.now(UTC)
        organization = Organization(OrganizationId.generate(), parsed, now)
        await self._organizations.add(
            organization, OrgMembership(organization.id, actor.user_id, OrgRole.OWNER, now)
        )
        await _log(
            self._activity,
            organization.id,
            actor,
            OrgAction.ORGANIZATION_CREATED,
            name=parsed.value,
        )
        await self._unit_of_work.commit()
        return _organization_dto(organization, OrgRole.OWNER, 1, 0)


class ListOrganizations:
    def __init__(self, organizations: OrganizationRepository) -> None:
        self._organizations = organizations

    async def execute(self, actor: Principal) -> list[OrganizationDTO]:
        return [
            _organization_dto(
                listing.organization, listing.role, listing.member_count, listing.team_count
            )
            for listing in await self._organizations.list_for(actor.user_id)
        ]


class GetOrganization:
    def __init__(self, organizations: OrganizationRepository) -> None:
        self._organizations = organizations

    async def execute(self, actor: Principal, organization_id: OrganizationId) -> OrganizationDTO:
        assert_can_in_organization(actor, organization_id, OrgPermission.VIEW)
        organization = await self._organizations.get(organization_id)
        role = actor.org_role_in(organization_id)
        if organization is None or role is None:
            raise OrganizationNotFoundError
        return _organization_dto(
            organization,
            role,
            await self._organizations.count_members(organization_id),
            await self._organizations.count_teams(organization_id),
        )


class RenameOrganization:
    def __init__(
        self,
        organizations: OrganizationRepository,
        unit_of_work: UnitOfWork,
        activity: OrganizationActivityLog,
    ) -> None:
        self._organizations = organizations
        self._unit_of_work = unit_of_work
        self._activity = activity

    async def execute(
        self, actor: Principal, organization_id: OrganizationId, name: str
    ) -> OrganizationDTO:
        parsed = WorkspaceName.parse(name)
        organization, role = await lock_organization(
            self._organizations, actor, organization_id, OrgPermission.MANAGE
        )
        await self._organizations.set_name(organization_id, parsed.value)
        await _log(
            self._activity,
            organization_id,
            actor,
            OrgAction.ORGANIZATION_RENAMED,
            old=organization.name.value,
            new=parsed.value,
        )
        await self._unit_of_work.commit()
        return _organization_dto(
            Organization(organization.id, parsed, organization.created_at),
            role,
            await self._organizations.count_members(organization_id),
            await self._organizations.count_teams(organization_id),
        )


class DeleteOrganization:
    """Soft, with its live teams under one timestamp so a restore brings back exactly those
    (D18). Every link of every team answers 410 at once."""

    def __init__(
        self,
        organizations: OrganizationRepository,
        unit_of_work: UnitOfWork,
        activity: OrganizationActivityLog,
        team_activity: ActivityLog,
    ) -> None:
        self._organizations = organizations
        self._unit_of_work = unit_of_work
        self._activity = activity
        self._team_activity = team_activity

    async def execute(self, actor: Principal, organization_id: OrganizationId) -> None:
        await lock_organization(self._organizations, actor, organization_id, OrgPermission.OWN)
        archived = await self._organizations.set_deleted(organization_id, datetime.now(UTC))
        await _log(
            self._activity,
            organization_id,
            actor,
            OrgAction.ORGANIZATION_DELETED,
            team_ids=[str(team) for team in archived],
        )
        for team in archived:
            await _team_log(
                self._team_activity,
                team,
                actor,
                Action.TEAM_ARCHIVED_BY_ORGANIZATION,
                organization_id=str(organization_id),
            )
        await self._unit_of_work.commit()


class RestoreOrganization:
    def __init__(
        self,
        organizations: OrganizationRepository,
        unit_of_work: UnitOfWork,
        activity: OrganizationActivityLog,
        team_activity: ActivityLog,
    ) -> None:
        self._organizations = organizations
        self._unit_of_work = unit_of_work
        self._activity = activity
        self._team_activity = team_activity

    async def execute(self, actor: Principal, organization_id: OrganizationId) -> OrganizationDTO:
        """The principal knows live organisations only, so ownership of a deleted one is read
        here - before the lock, so a stranger cannot make anybody wait - and again under it."""
        role = await self._organizations.role_of(
            organization_id, actor.user_id, include_deleted=True
        )
        if role is None:
            raise OrganizationNotFoundError
        if not org_allows(role, OrgPermission.OWN):
            raise ForbiddenError("You do not have access to this resource.")
        organization = await self._organizations.lock(organization_id, include_deleted=True)
        if organization is None or organization.deleted_at is None:
            raise OrganizationNotFoundError
        if datetime.now(UTC) - organization.deleted_at > RESTORE_WINDOW:
            raise OrganizationNotFoundError
        locked_role = await self._organizations.role_of(
            organization_id, actor.user_id, include_deleted=True
        )
        if not org_allows(locked_role, OrgPermission.OWN) or locked_role is None:
            raise ForbiddenError("You do not have access to this resource.")
        restored = await self._organizations.restore(organization_id)
        await _log(
            self._activity,
            organization_id,
            actor,
            OrgAction.ORGANIZATION_RESTORED,
            team_ids=[str(team) for team in restored],
        )
        for team in restored:
            await _team_log(
                self._team_activity,
                team,
                actor,
                Action.WORKSPACE_RESTORED,
                via="organization",
            )
        await self._unit_of_work.commit()
        return _organization_dto(
            Organization(organization.id, organization.name, organization.created_at),
            locked_role,
            await self._organizations.count_members(organization_id),
            await self._organizations.count_teams(organization_id),
        )


class ListOrganizationTeams:
    def __init__(self, organizations: OrganizationRepository) -> None:
        self._organizations = organizations

    async def execute(
        self, actor: Principal, organization_id: OrganizationId
    ) -> list[TeamSummaryDTO]:
        """Aggregates only: seeing a team here grants nothing inside it (D3)."""
        assert_can_in_organization(actor, organization_id, OrgPermission.MANAGE)
        return [
            _summary_dto(summary)
            for summary in await self._organizations.teams(organization_id, actor.user_id)
        ]


class CreateOrganizationTeam:
    def __init__(
        self,
        organizations: OrganizationRepository,
        workspaces: WorkspaceRepository,
        unit_of_work: UnitOfWork,
        activity: OrganizationActivityLog,
        team_activity: ActivityLog,
    ) -> None:
        self._organizations = organizations
        self._workspaces = workspaces
        self._unit_of_work = unit_of_work
        self._activity = activity
        self._team_activity = team_activity

    async def execute(
        self,
        actor: Principal,
        organization_id: OrganizationId,
        name: str,
        user_id: UserId | None,
    ) -> TeamSummaryDTO:
        """The named person - the caller by default, who must belong to the organisation - gets
        the highest team role the caller's own organisation role may hand out, so an admin's
        new team starts with an admin and no owner until an org owner grants one (D10)."""
        parsed = WorkspaceName.parse(name)
        _, mine = await lock_organization(
            self._organizations, actor, organization_id, OrgPermission.MANAGE
        )
        member = actor.user_id if user_id is None else user_id
        if await self._organizations.role_of(organization_id, member) is None:
            raise NotOrganizationMemberError
        if await self._organizations.count_teams(organization_id) >= MAX_TEAMS_PER_ORGANIZATION:
            raise OrganizationTeamLimitError(MAX_TEAMS_PER_ORGANIZATION)
        granted = GRANT_CAP[mine]
        team = Workspace.team(parsed, organization_id)
        await self._workspaces.add(team, Membership(team.id, member, granted, team.created_at))
        await _log(
            self._activity,
            organization_id,
            actor,
            OrgAction.TEAM_CREATED,
            workspace_id=str(team.id),
            name=parsed.value,
            user_id=member.value,
            role=granted.value,
        )
        await _team_log(
            self._team_activity,
            team.id,
            actor,
            Action.MEMBER_JOINED,
            user_id=member.value,
            role=granted.value,
            via="organization",
        )
        await self._unit_of_work.commit()
        (summary,) = await self._organizations.teams(
            organization_id, actor.user_id, workspace_id=team.id
        )
        return _summary_dto(summary)


class ArchiveOrganizationTeam:
    """Org admins archive a team without joining it (Q3); `DELETE /workspaces/{id}` is the same
    change for a team owner."""

    def __init__(
        self,
        organizations: OrganizationRepository,
        workspaces: WorkspaceRepository,
        unit_of_work: UnitOfWork,
        activity: OrganizationActivityLog,
        team_activity: ActivityLog,
    ) -> None:
        self._organizations = organizations
        self._workspaces = workspaces
        self._unit_of_work = unit_of_work
        self._activity = activity
        self._team_activity = team_activity

    async def execute(
        self, actor: Principal, organization_id: OrganizationId, workspace_id: WorkspaceId
    ) -> None:
        assert_can_in_organization(actor, organization_id, OrgPermission.MANAGE)
        await lock_team(
            self._workspaces,
            self._organizations,
            self._unit_of_work,
            workspace_id,
            restoring=False,
            within=organization_id,
        )
        role = await self._organizations.role_of(organization_id, actor.user_id)
        if not org_allows(role, OrgPermission.MANAGE):
            raise ForbiddenError("You do not have access to this resource.")
        await self._workspaces.set_deleted(workspace_id, datetime.now(UTC))
        await _team_log(self._team_activity, workspace_id, actor, Action.WORKSPACE_DELETED)
        await _log(
            self._activity,
            organization_id,
            actor,
            OrgAction.TEAM_ARCHIVED,
            workspace_id=str(workspace_id),
        )
        await self._unit_of_work.commit()


class RestoreOrganizationTeam:
    def __init__(
        self,
        organizations: OrganizationRepository,
        workspaces: WorkspaceRepository,
        unit_of_work: UnitOfWork,
        activity: OrganizationActivityLog,
        team_activity: ActivityLog,
    ) -> None:
        self._organizations = organizations
        self._workspaces = workspaces
        self._unit_of_work = unit_of_work
        self._activity = activity
        self._team_activity = team_activity

    async def execute(
        self, actor: Principal, organization_id: OrganizationId, workspace_id: WorkspaceId
    ) -> TeamSummaryDTO:
        # The principal lists live organisations only, and a deleted one must answer
        # `409 organization_deleted`, so the role is read from the table.
        early = await self._organizations.role_of(
            organization_id, actor.user_id, include_deleted=True
        )
        if not org_allows(early, OrgPermission.MANAGE):
            raise ForbiddenError("You do not have access to this resource.")
        team = await lock_team(
            self._workspaces,
            self._organizations,
            self._unit_of_work,
            workspace_id,
            restoring=True,
            within=organization_id,
        )
        role = await self._organizations.role_of(organization_id, actor.user_id)
        if not org_allows(role, OrgPermission.MANAGE):
            raise ForbiddenError("You do not have access to this resource.")
        if not team.restorable(datetime.now(UTC)):
            raise WorkspaceNotFoundError
        await self._workspaces.set_deleted(workspace_id, None)
        await _team_log(
            self._team_activity, workspace_id, actor, Action.WORKSPACE_RESTORED, via="organization"
        )
        await _log(
            self._activity,
            organization_id,
            actor,
            OrgAction.TEAM_RESTORED,
            workspace_id=str(workspace_id),
        )
        await self._unit_of_work.commit()
        (summary,) = await self._organizations.teams(
            organization_id, actor.user_id, workspace_id=workspace_id
        )
        return _summary_dto(summary)


async def _team_member(
    workspaces: WorkspaceRepository, workspace_id: WorkspaceId, user_id: UserId
) -> MemberDTO:
    for listing in await workspaces.members(workspace_id):
        if listing.user_id == user_id:
            return MemberDTO(
                user_id=user_id.value,
                username=listing.username,
                email=listing.email,
                role=listing.role.value,
                joined_at=listing.joined_at,
            )
    raise MemberNotFoundError


class AssignTeamMember:
    """ "Join this team" and "make this person its admin" are one route (D6): an organisation
    manager puts an organisation member into a team, at a role no higher than the caller's
    organisation role allows. It inserts or raises a role, never lowers one."""

    def __init__(
        self,
        organizations: OrganizationRepository,
        workspaces: WorkspaceRepository,
        unit_of_work: UnitOfWork,
        activity: OrganizationActivityLog,
        team_activity: ActivityLog,
    ) -> None:
        self._organizations = organizations
        self._workspaces = workspaces
        self._unit_of_work = unit_of_work
        self._activity = activity
        self._team_activity = team_activity

    async def execute(
        self,
        actor: Principal,
        organization_id: OrganizationId,
        workspace_id: WorkspaceId,
        user_id: UserId,
        raw_role: str | None,
    ) -> MemberDTO:
        requested = None if raw_role is None else _team_role(raw_role)
        _, mine = await lock_organization(
            self._organizations, actor, organization_id, OrgPermission.MANAGE
        )
        team = await self._workspaces.lock(workspace_id)
        if team is None or team.organization_id != organization_id:
            raise WorkspaceNotFoundError
        if await self._organizations.role_of(organization_id, user_id) is None:
            raise NotOrganizationMemberError
        cap = GRANT_CAP[mine]
        wanted = requested or (cap if user_id == actor.user_id else Role.EDITOR)
        if wanted.rank > cap.rank:
            raise ForbiddenError("You can only grant team roles up to your own organisation role.")
        current = await self._workspaces.role_of(workspace_id, user_id)
        now = datetime.now(UTC)
        if current is None:
            if await self._workspaces.count_members(workspace_id) >= MAX_MEMBERS:
                raise InvitationLimitError(f"{MAX_MEMBERS} members")
            await self._workspaces.add_member(Membership(workspace_id, user_id, wanted, now))
            await _team_log(
                self._team_activity,
                workspace_id,
                actor,
                Action.MEMBER_JOINED,
                user_id=user_id.value,
                role=wanted.value,
                via="organization",
                by=actor.user_id.value,
            )
        elif wanted.rank > current.rank:
            await self._workspaces.set_role(workspace_id, user_id, wanted)
            await _team_log(
                self._team_activity,
                workspace_id,
                actor,
                Action.MEMBER_ROLE_CHANGED,
                user_id=user_id.value,
                old=current.value,
                new=wanted.value,
                via="organization",
            )
        else:
            return await _team_member(self._workspaces, workspace_id, user_id)
        await _log(
            self._activity,
            organization_id,
            actor,
            OrgAction.TEAM_MEMBER_GRANTED,
            workspace_id=str(workspace_id),
            user_id=user_id.value,
            role=wanted.value,
        )
        await self._unit_of_work.commit()
        return await _team_member(self._workspaces, workspace_id, user_id)


class AddTeamMember:
    """A team admin adds an organisation member to a team inside the organisation. The team
    members of an organisation's team are always organisation members (D7): there is no email
    path in, and a person outside the organisation is refused."""

    def __init__(
        self,
        organizations: OrganizationRepository,
        workspaces: WorkspaceRepository,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
    ) -> None:
        self._organizations = organizations
        self._workspaces = workspaces
        self._unit_of_work = unit_of_work
        self._activity = activity

    async def execute(
        self, actor: Principal, workspace_id: WorkspaceId, user_id: UserId, raw_role: str
    ) -> MemberDTO:
        role = _team_role(raw_role)
        assert_can(actor, workspace_id, Permission.MANAGE)
        read = await self._workspaces.get(workspace_id)
        if read is None:
            raise WorkspaceNotFoundError
        if read.is_personal:
            raise PersonalWorkspaceError
        if read.organization_id is None:
            raise OrganizationRequiredError
        if await self._organizations.lock(read.organization_id) is None:
            raise WorkspaceNotFoundError
        team = await self._workspaces.lock(workspace_id)
        if team is None:
            raise WorkspaceNotFoundError
        if team.organization_id != read.organization_id:
            raise OrganizationRequiredError
        mine = await self._workspaces.role_of(workspace_id, actor.user_id)
        if mine is None or not mine.at_least(Role.ADMIN):
            raise ForbiddenError("You do not have access to this resource.")
        if role.rank >= mine.rank:
            raise ForbiddenError("You can only grant roles below your own.")
        if await self._organizations.role_of(read.organization_id, user_id) is None:
            raise NotOrganizationMemberError
        if await self._workspaces.role_of(workspace_id, user_id) is not None:
            raise AlreadyMemberError
        if await self._workspaces.count_members(workspace_id) >= MAX_MEMBERS:
            raise InvitationLimitError(f"{MAX_MEMBERS} members")
        await self._workspaces.add_member(
            Membership(workspace_id, user_id, role, datetime.now(UTC))
        )
        await _team_log(
            self._activity,
            workspace_id,
            actor,
            Action.MEMBER_JOINED,
            user_id=user_id.value,
            role=role.value,
            via="team",
            by=actor.user_id.value,
        )
        await self._unit_of_work.commit()
        return await _team_member(self._workspaces, workspace_id, user_id)


class ListOrganizationMembers:
    def __init__(self, organizations: OrganizationRepository) -> None:
        self._organizations = organizations

    async def execute(
        self, actor: Principal, organization_id: OrganizationId
    ) -> list[OrgMemberDTO]:
        assert_can_in_organization(actor, organization_id, OrgPermission.VIEW)
        reveal = org_allows(actor.org_role_in(organization_id), OrgPermission.MANAGE)
        return [
            OrgMemberDTO(
                user_id=member.user_id.value,
                username=member.username,
                email=member.email if reveal else None,
                role=member.role.value,
                team_ids=[str(team) for team in member.team_ids],
                joined_at=member.joined_at,
            )
            for member in await self._organizations.members(organization_id)
        ]


async def _org_member(
    organizations: OrganizationRepository, organization_id: OrganizationId, user_id: UserId
) -> OrgMemberDTO:
    for member in await organizations.members(organization_id):
        if member.user_id == user_id:
            return OrgMemberDTO(
                user_id=user_id.value,
                username=member.username,
                email=member.email,
                role=member.role.value,
                team_ids=[str(team) for team in member.team_ids],
                joined_at=member.joined_at,
            )
    raise MemberNotFoundError


class ChangeOrganizationRole:
    def __init__(
        self,
        organizations: OrganizationRepository,
        unit_of_work: UnitOfWork,
        activity: OrganizationActivityLog,
    ) -> None:
        self._organizations = organizations
        self._unit_of_work = unit_of_work
        self._activity = activity

    async def execute(
        self, actor: Principal, organization_id: OrganizationId, member: UserId, raw_role: str
    ) -> OrgMemberDTO:
        role = _org_role(raw_role)
        # The lock makes the owner count below true at the moment of the write: two owners
        # demoting each other at once would otherwise both see a second owner.
        _, mine = await lock_organization(
            self._organizations, actor, organization_id, OrgPermission.MANAGE
        )
        current = await self._organizations.role_of(organization_id, member)
        if current is None:
            raise MemberNotFoundError
        if not (_org_outranks(mine, current) and _org_outranks(mine, role)) and (
            member != actor.user_id
        ):
            raise ForbiddenError("You can only change members and grant roles below your own.")
        if member == actor.user_id and role.rank > current.rank:
            raise ForbiddenError("You cannot raise your own role.")
        if (
            current is OrgRole.OWNER
            and role is not OrgRole.OWNER
            and await self._organizations.count_owners(organization_id) <= 1
        ):
            raise LastOwnerError("organisation")
        await self._organizations.set_role(organization_id, member, role)
        await _log(
            self._activity,
            organization_id,
            actor,
            OrgAction.MEMBER_ROLE_CHANGED,
            user_id=member.value,
            old=current.value,
            new=role.value,
        )
        await self._unit_of_work.commit()
        return await _org_member(self._organizations, organization_id, member)


class RemoveOrganizationMember:
    """Removing someone needs to outrank them; leaving needs nothing but not being the last
    owner. Either way the person leaves every team of the organisation, archived ones
    included, in the same transaction (D9): the team-level last-owner and quorum guards do not
    block it, and an owner of an archived team cannot restore it afterwards."""

    def __init__(
        self,
        organizations: OrganizationRepository,
        unit_of_work: UnitOfWork,
        activity: OrganizationActivityLog,
        team_activity: ActivityLog,
    ) -> None:
        self._organizations = organizations
        self._unit_of_work = unit_of_work
        self._activity = activity
        self._team_activity = team_activity

    async def execute(
        self, actor: Principal, organization_id: OrganizationId, member: UserId
    ) -> None:
        _, mine = await lock_organization(
            self._organizations, actor, organization_id, OrgPermission.VIEW
        )
        current = await self._organizations.role_of(organization_id, member)
        if current is None:
            raise MemberNotFoundError
        if member != actor.user_id and (
            not org_allows(mine, OrgPermission.MANAGE) or not _org_outranks(mine, current)
        ):
            raise ForbiddenError("You can only remove members below your own role.")
        if (
            current is OrgRole.OWNER
            and await self._organizations.count_owners(organization_id) <= 1
        ):
            raise LastOwnerError("organisation")
        left = await self._organizations.remove_member(organization_id, member)
        await _log(
            self._activity,
            organization_id,
            actor,
            OrgAction.MEMBER_LEFT if member == actor.user_id else OrgAction.MEMBER_REMOVED,
            user_id=member.value,
            role=current.value,
            team_ids=[str(team) for team in left],
        )
        for team in left:
            await _team_log(
                self._team_activity,
                team,
                actor,
                Action.MEMBER_LEFT if member == actor.user_id else Action.MEMBER_REMOVED,
                user_id=member.value,
                via="organization",
            )
        await self._unit_of_work.commit()


class MoveTeamIn:
    """A standalone team enters an organisation with its wallet (D16): its providers become the
    organisation's under the same ids, so the allow-list and assignment rows keep resolving; its
    people become organisation members; its pending email invitations, which a team inside an
    organisation cannot have (D7), are revoked. Needs the organisation and the team both owned.

    Lock order: the organisation row, then the team. A team-path provider write or test that
    reaches the team row first re-reads the scope under that lock, so the two serialise (9g, 9j).
    """

    def __init__(
        self,
        organizations: OrganizationRepository,
        workspaces: WorkspaceRepository,
        invitations: InvitationRepository,
        providers: ProviderRepository,
        unit_of_work: UnitOfWork,
        activity: OrganizationActivityLog,
        team_activity: ActivityLog,
    ) -> None:
        self._organizations = organizations
        self._workspaces = workspaces
        self._invitations = invitations
        self._providers = providers
        self._unit_of_work = unit_of_work
        self._activity = activity
        self._team_activity = team_activity

    async def execute(
        self, actor: Principal, organization_id: OrganizationId, workspace_id: WorkspaceId
    ) -> WorkspaceDTO:
        assert_can_in_organization(actor, organization_id, OrgPermission.OWN)
        assert_can(actor, workspace_id, Permission.OWN)
        organization, _ = await lock_organization(
            self._organizations, actor, organization_id, OrgPermission.OWN
        )
        team = await self._workspaces.lock(workspace_id)
        if team is None:
            raise WorkspaceNotFoundError
        if team.is_personal:
            raise PersonalWorkspaceError
        if team.organization_id is not None:
            raise TeamInOrganizationError
        if await self._workspaces.role_of(workspace_id, actor.user_id) is not Role.OWNER:
            raise ForbiddenError("You do not have access to this resource.")
        if await self._organizations.count_teams(organization_id) >= MAX_TEAMS_PER_ORGANIZATION:
            raise OrganizationTeamLimitError(MAX_TEAMS_PER_ORGANIZATION)
        members = await self._workspaces.members(workspace_id)
        newcomers = [
            member.user_id
            for member in members
            if await self._organizations.role_of(organization_id, member.user_id) is None
        ]
        if (
            await self._organizations.count_members(organization_id) + len(newcomers)
            > MAX_ORGANIZATION_MEMBERS
        ):
            raise InvitationLimitError(f"{MAX_ORGANIZATION_MEMBERS} members")

        now = datetime.now(UTC)
        rehomed = await self._providers.rehome(workspace_id, organization_id)
        for user in newcomers:
            await self._organizations.add_member_if_absent(
                OrgMembership(organization_id, user, OrgRole.MEMBER, now)
            )
        revoked = await self._invitations.pending(workspace_id, now)
        for invitation in revoked:
            assert invitation.id is not None
            await self._invitations.revoke(workspace_id, invitation.id, now)
            await _team_log(
                self._team_activity,
                workspace_id,
                actor,
                Action.INVITATION_REVOKED,
                invitation_id=invitation.id,
                reason="moved",
            )
        await self._workspaces.set_organization(workspace_id, organization_id)
        for user in newcomers:
            await _log(
                self._activity,
                organization_id,
                actor,
                OrgAction.MEMBER_JOINED,
                user_id=user.value,
                role=OrgRole.MEMBER.value,
                via="move",
                workspace_id=str(workspace_id),
            )
        await _log(
            self._activity,
            organization_id,
            actor,
            OrgAction.TEAM_MOVED_IN,
            workspace_id=str(workspace_id),
            provider_ids=[str(provider) for provider in rehomed.provider_ids],
            renamed=[
                {"provider_id": str(found.provider_id), "old": found.old, "new": found.new}
                for found in rehomed.renamed
            ],
            member_ids=[member.user_id.value for member in members],
            revoked_invitations=len(revoked),
        )
        await _team_log(
            self._team_activity,
            workspace_id,
            actor,
            Action.TEAM_MOVED_IN,
            organization_id=str(organization_id),
            provider_ids=[str(provider) for provider in rehomed.provider_ids],
        )
        await self._unit_of_work.commit()
        return WorkspaceDTO(
            id=str(team.id),
            kind=team.kind.value,
            name=team.name.value,
            role=Role.OWNER.value,
            member_count=len(members),
            created_at=team.created_at,
            organization=OrganizationRefDTO(
                id=str(organization.id),
                name=organization.name.value,
                role=OrgRole.OWNER.value,
            ),
        )


class DetachTeam:
    """The team leaves with no provider: copying would carry the company's keys away (D17). Its
    allow-list and assignment rows on the organisation's providers are deleted and the platform
    row is the default again. A team with no owner is refused - it would be a standalone team
    nobody can administer."""

    def __init__(
        self,
        organizations: OrganizationRepository,
        workspaces: WorkspaceRepository,
        providers: ProviderRepository,
        unit_of_work: UnitOfWork,
        activity: OrganizationActivityLog,
        team_activity: ActivityLog,
    ) -> None:
        self._organizations = organizations
        self._workspaces = workspaces
        self._providers = providers
        self._unit_of_work = unit_of_work
        self._activity = activity
        self._team_activity = team_activity

    async def execute(
        self, actor: Principal, organization_id: OrganizationId, workspace_id: WorkspaceId
    ) -> DetachedDTO:
        assert_can_in_organization(actor, organization_id, OrgPermission.OWN)
        await lock_team(
            self._workspaces,
            self._organizations,
            self._unit_of_work,
            workspace_id,
            restoring=False,
            within=organization_id,
        )
        role = await self._organizations.role_of(organization_id, actor.user_id)
        if not org_allows(role, OrgPermission.OWN):
            raise ForbiddenError("You do not have access to this resource.")
        if await self._workspaces.count_owners(workspace_id) == 0:
            raise TeamWithoutOwnerError
        now = datetime.now(UTC)
        chat_models, assignments = await self._providers.drop_references(
            workspace_id, organization_id, now
        )
        await self._workspaces.set_organization(workspace_id, None)
        await _log(
            self._activity,
            organization_id,
            actor,
            OrgAction.TEAM_DETACHED,
            workspace_id=str(workspace_id),
            removed_chat_models=chat_models,
            removed_assignments=assignments,
        )
        await _team_log(
            self._team_activity,
            workspace_id,
            actor,
            Action.TEAM_DETACHED,
            organization_id=str(organization_id),
            removed_chat_models=chat_models,
            removed_assignments=assignments,
        )
        await self._unit_of_work.commit()
        return DetachedDTO(chat_models, assignments)
