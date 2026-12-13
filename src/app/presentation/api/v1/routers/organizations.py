from datetime import datetime
from typing import Literal, cast
from uuid import UUID

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, status
from pydantic import BaseModel, Field

from src.app.application.ai.org_providers import (
    AddOrganizationProvider,
    BrowseOrganizationCatalog,
    ChangeOrganizationProvider,
    ListOrganizationProviders,
    RemoveOrganizationProvider,
    RequestOrganizationCatalogRefresh,
    TestOrganizationProvider,
)
from src.app.application.workspaces.dto import (
    DetachedDTO,
    MemberDTO,
    OrganizationDTO,
    OrgInvitationAcceptedDTO,
    OrgInvitationDTO,
    OrgInvitationPreviewDTO,
    OrgMemberDTO,
    TeamSummaryDTO,
)
from src.app.application.workspaces.org_invitations import (
    AcceptOrganizationInvitation,
    InspectOrganizationInvitation,
    InviteToOrganization,
    ListOrganizationInvitations,
    RevokeOrganizationInvitation,
)
from src.app.application.workspaces.organizations import (
    ArchiveOrganizationTeam,
    AssignTeamMember,
    ChangeOrganizationRole,
    CreateOrganization,
    CreateOrganizationTeam,
    DeleteOrganization,
    DetachTeam,
    GetOrganization,
    ListOrganizationMembers,
    ListOrganizations,
    ListOrganizationTeams,
    MoveTeamIn,
    RemoveOrganizationMember,
    RenameOrganization,
    RestoreOrganization,
    RestoreOrganizationTeam,
)
from src.app.domain.users.value_objects.email import MAX_EMAIL_LENGTH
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
    THROTTLED,
)
from src.app.presentation.api.v1.routers.ai import (
    CatalogResponse,
    ProviderChangeRequest,
    ProviderListResponse,
    ProviderRequest,
    ProviderResponse,
    ProviderTestRequest,
    ProviderTestResponse,
    _provider,
)
from src.app.presentation.api.v1.routers.workspaces import WorkspaceResponse, _workspace

router = APIRouter(
    prefix="/organizations",
    tags=["organizations"],
    route_class=DishkaRoute,
    responses=COMMON_ERRORS,
)

invitations_router = APIRouter(
    prefix="/organization-invitations",
    tags=["organizations"],
    route_class=DishkaRoute,
    responses=COMMON_ERRORS,
)

# Longer than a token of ours can be.
_TOKEN = Field(min_length=1, max_length=128)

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


class InvitationTeamRequest(BaseModel):
    workspace_id: UUID
    role: str


class OrganizationInvitationRequest(BaseModel):
    email: str = Field(min_length=3, max_length=MAX_EMAIL_LENGTH)
    role: str
    team: InvitationTeamRequest | None = None


class InvitationTeamResponse(BaseModel):
    workspace_id: UUID
    role: str


class OrganizationInvitationResponse(BaseModel):
    id: int
    email: str
    role: Literal["admin", "member"]
    # Null when the invitation names no team, or the team has since been purged.
    team: InvitationTeamResponse | None
    created_at: datetime
    expires_at: datetime


class OrganizationInvitationListResponse(BaseModel):
    items: list[OrganizationInvitationResponse]


class InvitationTokenRequest(BaseModel):
    token: str = _TOKEN


class OrganizationInvitationPreviewResponse(BaseModel):
    organization_name: str
    role: Literal["admin", "member"]
    # Null when no team is named or it is no longer a live team of the organisation.
    team_name: str | None
    invited_by: str | None
    # The address it was sent to, so the accept page can say which account to sign in with.
    email: str
    expires_at: datetime


class OrganizationInvitationAcceptedResponse(BaseModel):
    organization: OrganizationResponse
    # The team the invitation named, if any; `team_granted` says whether the person is in it.
    team_id: UUID | None
    team_granted: bool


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


def _invitation(found: OrgInvitationDTO) -> OrganizationInvitationResponse:
    return OrganizationInvitationResponse(
        id=found.id,
        email=found.email,
        role=cast("Literal['admin', 'member']", found.role),
        team=(
            None
            if found.team_id is None or found.team_role is None
            else InvitationTeamResponse(workspace_id=UUID(found.team_id), role=found.team_role)
        ),
        created_at=found.created_at,
        expires_at=found.expires_at,
    )


def _preview(found: OrgInvitationPreviewDTO) -> OrganizationInvitationPreviewResponse:
    return OrganizationInvitationPreviewResponse(
        organization_name=found.organization_name,
        role=cast("Literal['admin', 'member']", found.role),
        team_name=found.team_name,
        invited_by=found.invited_by,
        email=found.email,
        expires_at=found.expires_at,
    )


def _accepted(found: OrgInvitationAcceptedDTO) -> OrganizationInvitationAcceptedResponse:
    return OrganizationInvitationAcceptedResponse(
        organization=_organization(found.organization),
        team_id=None if found.team_id is None else UUID(found.team_id),
        team_granted=found.team_granted,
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


@router.get(
    "/{organization_id}/invitations", responses=SCOPED, summary="Pending organisation invitations"
)
async def list_invitations(
    organization_id: UUID,
    actor: CurrentPrincipal,
    invitations: FromDishka[ListOrganizationInvitations],
) -> OrganizationInvitationListResponse:
    return OrganizationInvitationListResponse(
        items=[
            _invitation(found)
            for found in await invitations.execute(actor, OrganizationId(organization_id))
        ]
    )


@router.post(
    "/{organization_id}/invitations",
    responses=SCOPED | CONFLICTS | THROTTLED,
    status_code=status.HTTP_201_CREATED,
    summary="Invite somebody to an organisation by email",
)
async def invite_to_organization(
    organization_id: UUID,
    actor: CurrentPrincipal,
    payload: OrganizationInvitationRequest,
    invite: FromDishka[InviteToOrganization],
) -> OrganizationInvitationResponse:
    """Mails a link valid for seven days to `{PUBLIC_BASE_URL}/invite/organization?token=`.
    An admin may invite `member`; an owner `admin` or `member`. `team` (a live team of this
    organisation and an `admin`, `editor` or `viewer` role in it) is applied at accept only if
    the team is still there and has room. Re-inviting an address replaces its pending
    invitation; 50 pending per organisation, 500 members plus pending. The twenty per hour per
    inviter are shared with team invitations. The inviter's own address must be verified
    (`403 email_unverified`)."""
    return _invitation(
        await invite.execute(
            actor,
            OrganizationId(organization_id),
            payload.email,
            payload.role,
            None if payload.team is None else WorkspaceId(payload.team.workspace_id),
            None if payload.team is None else payload.team.role,
        )
    )


@router.delete(
    "/{organization_id}/invitations/{invitation_id}",
    responses=SCOPED,
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Revoke a pending organisation invitation",
)
async def revoke_invitation(
    organization_id: UUID,
    invitation_id: int,
    actor: CurrentPrincipal,
    revoke: FromDishka[RevokeOrganizationInvitation],
) -> None:
    await revoke.execute(actor, OrganizationId(organization_id), invitation_id)


@invitations_router.post(
    "/inspect", responses=REQUIRES_TOKEN | MAY_BE_MISSING, summary="What an invitation is for"
)
async def inspect_invitation(
    _actor: CurrentPrincipal,
    payload: InvitationTokenRequest,
    inspect: FromDishka[InspectOrganizationInvitation],
) -> OrganizationInvitationPreviewResponse:
    """Signed in, so a link alone does not tell a stranger which organisation it opens. The
    token travels in the body, never in a URL that would end up in logs."""
    return _preview(await inspect.execute(payload.token))


@invitations_router.post(
    "/accept",
    responses=REQUIRES_TOKEN | FORBIDDEN | MAY_BE_MISSING | CONFLICTS,
    summary="Join an organisation",
)
async def accept_invitation(
    actor: CurrentPrincipal,
    payload: InvitationTokenRequest,
    accept: FromDishka[AcceptOrganizationInvitation],
) -> OrganizationInvitationAcceptedResponse:
    """Only for the account whose verified address the invitation was sent to
    (`403 invitation_mismatch`); unknown, expired, revoked and used links are all
    `404 invitation_not_found`. The organisation membership is always applied, up to 500
    members (`409 invitation_limit`). The named team is joined only if it is still a live team of
    the organisation and either the person is already in it or it has room; otherwise
    `team_granted` is false and nothing else changes."""
    return _accepted(await accept.execute(actor, payload.token))


class DetachedResponse(BaseModel):
    removed_chat_models: int
    removed_assignments: int


def _detached(found: DetachedDTO) -> DetachedResponse:
    return DetachedResponse(
        removed_chat_models=found.removed_chat_models,
        removed_assignments=found.removed_assignments,
    )


@router.post(
    "/{organization_id}/teams/{workspace_id}/move",
    responses=SCOPED | CONFLICTS,
    summary="Move a standalone team into the organisation",
)
async def move_team_in(
    organization_id: UUID,
    workspace_id: UUID,
    actor: CurrentPrincipal,
    move: FromDishka[MoveTeamIn],
) -> WorkspaceResponse:
    """Owner of the organisation **and** of the team. The team's providers become the
    organisation's (a clashing name becomes `name (8-char id)`; allow-list and assignment rows
    keep resolving), its members become organisation members, and its pending email invitations
    are revoked. `409 team_in_organization` / `personal_workspace` / `organization_team_limit` /
    `invitation_limit` (more than 500 organisation members)."""
    moved = await move.execute(actor, OrganizationId(organization_id), WorkspaceId(workspace_id))
    return _workspace(moved)


@router.post(
    "/{organization_id}/teams/{workspace_id}/detach",
    responses=SCOPED | CONFLICTS,
    summary="Detach a team from the organisation",
)
async def detach_team(
    organization_id: UUID,
    workspace_id: UUID,
    actor: CurrentPrincipal,
    detach: FromDishka[DetachTeam],
) -> DetachedResponse:
    """Owner of the organisation. The team leaves with no provider: its allow-listed chat models
    and assignments on the organisation's providers are deleted and the platform model is its
    default again. `409 team_without_owner` while the team has no owner."""
    return _detached(
        await detach.execute(actor, OrganizationId(organization_id), WorkspaceId(workspace_id))
    )


PROVIDERS = "/{organization_id}/ai/providers"


@router.get(PROVIDERS, responses=SCOPED, summary="The organisation's model providers")
async def list_providers(
    organization_id: UUID, actor: CurrentPrincipal, providers: FromDishka[ListOrganizationProviders]
) -> ProviderListResponse:
    """Admin or owner. The one wallet every team of the organisation reads."""
    found = await providers.execute(actor, OrganizationId(organization_id))
    return ProviderListResponse(items=[_provider(item) for item in found])


@router.post(
    PROVIDERS,
    responses=SCOPED | CONFLICTS,
    status_code=status.HTTP_201_CREATED,
    summary="Add a model provider to the organisation",
)
async def add_provider(
    organization_id: UUID,
    actor: CurrentPrincipal,
    payload: ProviderRequest,
    add: FromDishka[AddOrganizationProvider],
) -> ProviderResponse:
    """Owner only. As the workspace route; names are unique and the limit of ten is counted per
    organisation."""
    added = await add.execute(
        actor,
        OrganizationId(organization_id),
        kind=payload.kind,
        name=payload.name,
        api_key=payload.api_key,
        base_url=payload.base_url,
    )
    return _provider(added)


@router.patch(
    PROVIDERS + "/{provider_id}",
    responses=SCOPED | CONFLICTS,
    summary="Change an organisation model provider",
)
async def change_provider(
    organization_id: UUID,
    provider_id: UUID,
    actor: CurrentPrincipal,
    payload: ProviderChangeRequest,
    change: FromDishka[ChangeOrganizationProvider],
) -> ProviderResponse:
    """Owner only."""
    changed = await change.execute(
        actor,
        OrganizationId(organization_id),
        provider_id,
        name=payload.name,
        api_key=payload.api_key,
        base_url=payload.base_url,
        disabled=payload.disabled,
    )
    return _provider(changed)


@router.delete(
    PROVIDERS + "/{provider_id}",
    responses=SCOPED | CONFLICTS,
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Remove an organisation model provider",
)
async def remove_provider(
    organization_id: UUID,
    provider_id: UUID,
    actor: CurrentPrincipal,
    remove: FromDishka[RemoveOrganizationProvider],
) -> None:
    """Owner only. `409 ai_provider_in_use` while any team of the organisation, an archived one
    included, still references it."""
    await remove.execute(actor, OrganizationId(organization_id), provider_id)


@router.post(
    PROVIDERS + "/{provider_id}/test",
    responses=SCOPED | THROTTLED,
    summary="Test an organisation model provider",
)
async def test_provider(
    organization_id: UUID,
    provider_id: UUID,
    actor: CurrentPrincipal,
    payload: ProviderTestRequest,
    test: FromDishka[TestOrganizationProvider],
) -> ProviderTestResponse:
    """Owner only. Ten per minute per organisation key, shared with every team's save probes.
    The usage row belongs to the organisation and counts toward no team's budget."""
    result = await test.execute(actor, OrganizationId(organization_id), provider_id, payload.model)
    return ProviderTestResponse.model_validate(result, from_attributes=True)


@router.get(
    PROVIDERS + "/{provider_id}/catalog",
    responses=SCOPED,
    summary="The models an organisation provider lists",
)
async def browse_catalog(
    organization_id: UUID,
    provider_id: UUID,
    actor: CurrentPrincipal,
    browse: FromDishka[BrowseOrganizationCatalog],
) -> CatalogResponse:
    """Admin or owner."""
    found = await browse.execute(actor, OrganizationId(organization_id), provider_id)
    return CatalogResponse.model_validate(found, from_attributes=True)


@router.post(
    PROVIDERS + "/{provider_id}/catalog/refresh",
    responses=SCOPED | THROTTLED,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Ask for an organisation provider's model list to be read again",
)
async def refresh_catalog(
    organization_id: UUID,
    provider_id: UUID,
    actor: CurrentPrincipal,
    refresh: FromDishka[RequestOrganizationCatalogRefresh],
) -> None:
    """Admin or owner. Once a minute per provider (`429 ai_catalog_rate_limited`)."""
    await refresh.execute(actor, OrganizationId(organization_id), provider_id)
