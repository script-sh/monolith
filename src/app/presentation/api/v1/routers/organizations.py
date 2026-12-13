from datetime import datetime
from typing import Literal
from uuid import UUID

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, status
from pydantic import BaseModel, Field

from src.app.application.workspaces.dto import (
    MemberDTO,
    OrganizationDTO,
    OrgMemberDTO,
    TeamSummaryDTO,
)
from src.app.application.workspaces.organizations import (
    ArchiveOrganizationTeam,
    AssignTeamMember,
    ChangeOrganizationRole,
    CreateOrganization,
    CreateOrganizationTeam,
    DeleteOrganization,
    GetOrganization,
    ListOrganizationMembers,
    ListOrganizations,
    ListOrganizationTeams,
    RemoveOrganizationMember,
    RenameOrganization,
    RestoreOrganization,
    RestoreOrganizationTeam,
)
from src.app.domain.users.value_objects.user_id import UserId
from src.app.domain.workspaces.organizations import OrganizationId
from src.app.domain.workspaces.value_objects import MAX_NAME_LENGTH, WorkspaceId
from src.app.presentation.api.v1.dependencies.auth import CurrentPrincipal
from src.app.presentation.api.v1.responses import (
    COMMON_ERRORS,
    CONFLICTS,
    FORBIDDEN,
    MAY_BE_MISSING,
    REQUIRES_TOKEN,
)

router = APIRouter(
    prefix="/organizations",
    tags=["organizations"],
    route_class=DishkaRoute,
    responses=COMMON_ERRORS,
)

SCOPED = REQUIRES_TOKEN | FORBIDDEN | MAY_BE_MISSING


class OrganizationRequest(BaseModel):
    name: str = Field(min_length=1, max_length=MAX_NAME_LENGTH)


class OrganizationResponse(BaseModel):
    id: UUID
    name: str
    # The caller's role in it.
    role: Literal["owner", "admin", "member"]
    member_count: int
    team_count: int
    created_at: datetime


class OrganizationListResponse(BaseModel):
    items: list[OrganizationResponse]


class TeamOwnerResponse(BaseModel):
    user_id: int
    username: str | None


class TeamSummaryResponse(BaseModel):
    id: UUID
    name: str
    member_count: int
    machine_count: int
    # Dollars spent on the team's own models this month, as a decimal string.
    spend_month_usd: str
    # The caller's role in the team; null when they have not joined it.
    my_role: str | None
    owners: list[TeamOwnerResponse]
    created_at: datetime


class TeamSummaryListResponse(BaseModel):
    items: list[TeamSummaryResponse]


class OrganizationTeamRequest(BaseModel):
    name: str = Field(min_length=1, max_length=MAX_NAME_LENGTH)
    # Who becomes the team's first member; the caller by default.
    user_id: int | None = None


class TeamGrantRequest(BaseModel):
    user_id: int
    role: str | None = None


class TeamMemberResponse(BaseModel):
    user_id: int
    username: str | None
    email: str | None
    role: str
    joined_at: datetime


class OrganizationMemberResponse(BaseModel):
    user_id: int
    username: str | None
    # Only for a caller who may manage the organisation.
    email: str | None
    role: Literal["owner", "admin", "member"]
    team_ids: list[UUID]
    joined_at: datetime


class OrganizationMemberListResponse(BaseModel):
    items: list[OrganizationMemberResponse]


class OrganizationRoleRequest(BaseModel):
    role: str


def _organization(found: OrganizationDTO) -> OrganizationResponse:
    return OrganizationResponse(
        id=UUID(found.id),
        name=found.name,
        role=found.role,
        member_count=found.member_count,
        team_count=found.team_count,
        created_at=found.created_at,
    )


def _team(found: TeamSummaryDTO) -> TeamSummaryResponse:
    return TeamSummaryResponse(
        id=UUID(found.id),
        name=found.name,
        member_count=found.member_count,
        machine_count=found.machine_count,
        spend_month_usd=found.spend_month_usd,
        my_role=found.my_role,
        owners=[
            TeamOwnerResponse(user_id=owner.user_id, username=owner.username)
            for owner in found.owners
        ],
        created_at=found.created_at,
    )


def _team_member(found: MemberDTO) -> TeamMemberResponse:
    return TeamMemberResponse(
        user_id=found.user_id,
        username=found.username,
        email=found.email,
        role=found.role,
        joined_at=found.joined_at,
    )


def _member(found: OrgMemberDTO) -> OrganizationMemberResponse:
    return OrganizationMemberResponse(
        user_id=found.user_id,
        username=found.username,
        email=found.email,
        role=found.role,
        team_ids=[UUID(team) for team in found.team_ids],
        joined_at=found.joined_at,
    )


@router.get("", responses=REQUIRES_TOKEN, summary="The organisations the caller belongs to")
async def list_organizations(
    actor: CurrentPrincipal, organizations: FromDishka[ListOrganizations]
) -> OrganizationListResponse:
    return OrganizationListResponse(
        items=[_organization(found) for found in await organizations.execute(actor)]
    )


@router.post(
    "",
    responses=REQUIRES_TOKEN | CONFLICTS,
    status_code=status.HTTP_201_CREATED,
    summary="Create an organisation",
)
async def create_organization(
    actor: CurrentPrincipal, payload: OrganizationRequest, create: FromDishka[CreateOrganization]
) -> OrganizationResponse:
    """Empty: the caller is its owner and no team is created. `409 organization_limit` past
    ten owned."""
    return _organization(await create.execute(actor, payload.name))


@router.get("/{organization_id}", responses=SCOPED, summary="One organisation")
async def read_organization(
    organization_id: UUID, actor: CurrentPrincipal, organization: FromDishka[GetOrganization]
) -> OrganizationResponse:
    return _organization(await organization.execute(actor, OrganizationId(organization_id)))


@router.patch("/{organization_id}", responses=SCOPED, summary="Rename an organisation")
async def rename_organization(
    organization_id: UUID,
    actor: CurrentPrincipal,
    payload: OrganizationRequest,
    rename: FromDishka[RenameOrganization],
) -> OrganizationResponse:
    """Admin or owner."""
    return _organization(await rename.execute(actor, OrganizationId(organization_id), payload.name))


@router.delete(
    "/{organization_id}",
    responses=SCOPED,
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete an organisation",
)
async def delete_organization(
    organization_id: UUID, actor: CurrentPrincipal, delete: FromDishka[DeleteOrganization]
) -> None:
    """Owner only. The organisation and its live teams are archived together, every pull link
    of their playbooks answers 410 at once, and the owner can restore them for 30 days."""
    await delete.execute(actor, OrganizationId(organization_id))


@router.post(
    "/{organization_id}/restore", responses=SCOPED, summary="Restore a deleted organisation"
)
async def restore_organization(
    organization_id: UUID, actor: CurrentPrincipal, restore: FromDishka[RestoreOrganization]
) -> OrganizationResponse:
    """Brings back exactly the teams that were archived with it."""
    return _organization(await restore.execute(actor, OrganizationId(organization_id)))


@router.get("/{organization_id}/teams", responses=SCOPED, summary="The teams of an organisation")
async def list_teams(
    organization_id: UUID, actor: CurrentPrincipal, teams: FromDishka[ListOrganizationTeams]
) -> TeamSummaryListResponse:
    """Admin or owner, who see the aggregates of every team without joining it. Seeing a team
    here grants nothing inside it."""
    return TeamSummaryListResponse(
        items=[
            _team(found) for found in await teams.execute(actor, OrganizationId(organization_id))
        ]
    )


@router.post(
    "/{organization_id}/teams",
    responses=SCOPED | CONFLICTS,
    status_code=status.HTTP_201_CREATED,
    summary="Create a team in an organisation",
)
async def create_team(
    organization_id: UUID,
    actor: CurrentPrincipal,
    payload: OrganizationTeamRequest,
    create: FromDishka[CreateOrganizationTeam],
) -> TeamSummaryResponse:
    """`user_id` (an organisation member, the caller by default) becomes the team's first
    member, at the highest team role the caller's organisation role may grant: an organisation
    admin's new team has a team admin and no owner until an organisation owner grants one.
    `409 organization_team_limit` past 50 teams."""
    return _team(
        await create.execute(
            actor,
            OrganizationId(organization_id),
            payload.name,
            None if payload.user_id is None else UserId(payload.user_id),
        )
    )


@router.delete(
    "/{organization_id}/teams/{workspace_id}",
    responses=SCOPED,
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Archive a team",
)
async def archive_team(
    organization_id: UUID,
    workspace_id: UUID,
    actor: CurrentPrincipal,
    archive: FromDishka[ArchiveOrganizationTeam],
) -> None:
    """Admin or owner of the organisation, without joining the team."""
    await archive.execute(actor, OrganizationId(organization_id), WorkspaceId(workspace_id))


@router.post(
    "/{organization_id}/teams/{workspace_id}/restore",
    responses=SCOPED | CONFLICTS,
    summary="Restore an archived team",
)
async def restore_team(
    organization_id: UUID,
    workspace_id: UUID,
    actor: CurrentPrincipal,
    restore: FromDishka[RestoreOrganizationTeam],
) -> TeamSummaryResponse:
    """`409 organization_deleted` while the organisation itself is deleted."""
    return _team(
        await restore.execute(actor, OrganizationId(organization_id), WorkspaceId(workspace_id))
    )


@router.post(
    "/{organization_id}/teams/{workspace_id}/members",
    responses=SCOPED | CONFLICTS,
    summary="Put an organisation member into a team, or raise their role",
)
async def assign_team_member(
    organization_id: UUID,
    workspace_id: UUID,
    actor: CurrentPrincipal,
    payload: TeamGrantRequest,
    assign: FromDishka[AssignTeamMember],
) -> TeamMemberResponse:
    """Admin or owner of the organisation. The role is capped by the caller's organisation
    role (owner: team owner; admin: team admin) and defaults to that cap for the caller and to
    `editor` for anyone else. Inserts or raises, never lowers; idempotent."""
    return _team_member(
        await assign.execute(
            actor,
            OrganizationId(organization_id),
            WorkspaceId(workspace_id),
            UserId(payload.user_id),
            payload.role,
        )
    )


@router.get(
    "/{organization_id}/members", responses=SCOPED, summary="Who belongs to an organisation"
)
async def list_members(
    organization_id: UUID, actor: CurrentPrincipal, members: FromDishka[ListOrganizationMembers]
) -> OrganizationMemberListResponse:
    """Owners first. Email addresses only for admins and owners."""
    return OrganizationMemberListResponse(
        items=[
            _member(found)
            for found in await members.execute(actor, OrganizationId(organization_id))
        ]
    )


@router.patch(
    "/{organization_id}/members/{user_id}",
    responses=SCOPED | CONFLICTS,
    summary="Change a member's organisation role",
)
async def change_role(
    organization_id: UUID,
    user_id: int,
    actor: CurrentPrincipal,
    payload: OrganizationRoleRequest,
    change: FromDishka[ChangeOrganizationRole],
) -> OrganizationMemberResponse:
    """Only on members below the caller's role, and only to a role below it - an owner may do
    anything. `409 last_owner` when it would leave the organisation without one."""
    return _member(
        await change.execute(actor, OrganizationId(organization_id), UserId(user_id), payload.role)
    )


@router.delete(
    "/{organization_id}/members/{user_id}",
    responses=SCOPED | CONFLICTS,
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Remove a member, or leave",
)
async def remove_member(
    organization_id: UUID,
    user_id: int,
    actor: CurrentPrincipal,
    remove: FromDishka[RemoveOrganizationMember],
) -> None:
    """Your own id leaves; anyone else needs a role above theirs. The person also leaves every
    team of the organisation, archived ones included."""
    await remove.execute(actor, OrganizationId(organization_id), UserId(user_id))
