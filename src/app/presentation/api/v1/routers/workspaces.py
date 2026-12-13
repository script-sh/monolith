from datetime import datetime
from typing import Literal, cast
from uuid import UUID

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, status
from pydantic import BaseModel, Field

from src.app.application.workspaces.dto import (
    InvitationDTO,
    InvitationPreviewDTO,
    MemberDTO,
    WorkspaceDTO,
)
from src.app.application.workspaces.organizations import AddTeamMember
from src.app.application.workspaces.use_cases import (
    AcceptInvitation,
    ChangeRole,
    CreateTeam,
    DeleteWorkspace,
    GetWorkspace,
    InspectInvitation,
    InviteMember,
    ListInvitations,
    ListMembers,
    ListWorkspaces,
    RemoveMember,
    RenameWorkspace,
    RestoreWorkspace,
    RevokeInvitation,
)
from src.app.domain.users.value_objects.email import MAX_EMAIL_LENGTH
from src.app.domain.users.value_objects.user_id import UserId
from src.app.domain.workspaces.value_objects import MAX_NAME_LENGTH, WorkspaceId, WorkspaceKind
from src.app.presentation.api.v1.dependencies.auth import CurrentPrincipal
from src.app.presentation.api.v1.responses import (
    COMMON_ERRORS,
    CONFLICTS,
    FORBIDDEN,
    MAY_BE_MISSING,
    REQUIRES_TOKEN,
    THROTTLED,
)

router = APIRouter(
    prefix="/workspaces", tags=["workspaces"], route_class=DishkaRoute, responses=COMMON_ERRORS
)
invitations_router = APIRouter(
    prefix="/invitations", tags=["workspaces"], route_class=DishkaRoute, responses=COMMON_ERRORS
)

SCOPED = REQUIRES_TOKEN | FORBIDDEN | MAY_BE_MISSING
# 64 random bytes would be 86 characters; anything longer is not one of ours.
_TOKEN = Field(min_length=1, max_length=128)


class WorkspaceRequest(BaseModel):
    name: str = Field(min_length=1, max_length=MAX_NAME_LENGTH)


OrgRoleName = Literal["owner", "admin", "member"]


class WorkspaceOrganizationResponse(BaseModel):
    id: UUID
    name: str
    role: OrgRoleName | None


class WorkspaceResponse(BaseModel):
    id: UUID
    kind: Literal["personal", "team"]
    name: str
    # The caller's role in it.
    role: str
    member_count: int
    created_at: datetime
    # The organisation the team belongs to; null for a personal workspace and a standalone team.
    organization: WorkspaceOrganizationResponse | None


class WorkspaceListResponse(BaseModel):
    items: list[WorkspaceResponse]


class MemberResponse(BaseModel):
    user_id: int
    username: str | None
    # Only for a caller who may manage members.
    email: str | None
    role: str
    joined_at: datetime


class MemberListResponse(BaseModel):
    items: list[MemberResponse]


class RoleRequest(BaseModel):
    role: str


class TeamMemberRequest(BaseModel):
    user_id: int
    role: str


class InvitationRequest(BaseModel):
    email: str = Field(min_length=3, max_length=MAX_EMAIL_LENGTH)
    role: str


class InvitationResponse(BaseModel):
    id: int
    email: str
    role: str
    created_at: datetime
    expires_at: datetime


class InvitationListResponse(BaseModel):
    items: list[InvitationResponse]


class InvitationTokenRequest(BaseModel):
    token: str = _TOKEN


class InvitationPreviewResponse(BaseModel):
    workspace_name: str
    role: str
    invited_by: str | None
    # The address it was sent to, so the accept page can say which account to sign in with.
    email: str
    expires_at: datetime


def _workspace(found: WorkspaceDTO) -> WorkspaceResponse:
    return WorkspaceResponse(
        id=UUID(found.id),
        kind="personal" if found.kind == WorkspaceKind.PERSONAL else "team",
        name=found.name,
        role=found.role,
        member_count=found.member_count,
        created_at=found.created_at,
        organization=(
            None
            if found.organization is None
            else WorkspaceOrganizationResponse(
                id=UUID(found.organization.id),
                name=found.organization.name,
                role=cast("OrgRoleName | None", found.organization.role),
            )
        ),
    )


def _member(found: MemberDTO) -> MemberResponse:
    return MemberResponse(
        user_id=found.user_id,
        username=found.username,
        email=found.email,
        role=found.role,
        joined_at=found.joined_at,
    )


def _invitation(found: InvitationDTO) -> InvitationResponse:
    return InvitationResponse(
        id=found.id,
        email=found.email,
        role=found.role,
        created_at=found.created_at,
        expires_at=found.expires_at,
    )


def _preview(found: InvitationPreviewDTO) -> InvitationPreviewResponse:
    return InvitationPreviewResponse(
        workspace_name=found.workspace_name,
        role=found.role,
        invited_by=found.invited_by,
        email=found.email,
        expires_at=found.expires_at,
    )


@router.get("", responses=REQUIRES_TOKEN, summary="The workspaces the caller belongs to")
async def list_workspaces(
    actor: CurrentPrincipal, workspaces: FromDishka[ListWorkspaces]
) -> WorkspaceListResponse:
    """The personal workspace first, then standalone teams by name, then the teams of each
    organisation by the organisation's name."""
    return WorkspaceListResponse(
        items=[_workspace(found) for found in await workspaces.execute(actor)]
    )


@router.post(
    "",
    responses=REQUIRES_TOKEN | CONFLICTS,
    status_code=status.HTTP_201_CREATED,
    summary="Create a team",
)
async def create_team(
    actor: CurrentPrincipal, payload: WorkspaceRequest, create: FromDishka[CreateTeam]
) -> WorkspaceResponse:
    """A standalone team; the caller becomes its owner. `409 workspace_limit` past ten owned."""
    return _workspace(await create.execute(actor, payload.name))


@router.get("/{workspace_id}", responses=SCOPED, summary="One workspace")
async def read_workspace(
    workspace_id: UUID, actor: CurrentPrincipal, workspace: FromDishka[GetWorkspace]
) -> WorkspaceResponse:
    return _workspace(await workspace.execute(actor, WorkspaceId(workspace_id)))


@router.patch("/{workspace_id}", responses=SCOPED | CONFLICTS, summary="Rename a team")
async def rename_workspace(
    workspace_id: UUID,
    actor: CurrentPrincipal,
    payload: WorkspaceRequest,
    rename: FromDishka[RenameWorkspace],
) -> WorkspaceResponse:
    """Admin or owner. A personal workspace cannot be renamed (`409 personal_workspace`)."""
    return _workspace(await rename.execute(actor, WorkspaceId(workspace_id), payload.name))


@router.delete(
    "/{workspace_id}",
    responses=SCOPED | CONFLICTS,
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a team",
)
async def delete_workspace(
    workspace_id: UUID, actor: CurrentPrincipal, delete: FromDishka[DeleteWorkspace]
) -> None:
    """Owner only. Every pull link of its playbooks answers 410 at once; an owner can restore it
    for 30 days, after which it is gone for good."""
    await delete.execute(actor, WorkspaceId(workspace_id))


@router.post("/{workspace_id}/restore", responses=SCOPED, summary="Restore a deleted team")
async def restore_workspace(
    workspace_id: UUID, actor: CurrentPrincipal, restore: FromDishka[RestoreWorkspace]
) -> WorkspaceResponse:
    return _workspace(await restore.execute(actor, WorkspaceId(workspace_id)))


@router.get("/{workspace_id}/members", responses=SCOPED, summary="Who belongs to a workspace")
async def list_members(
    workspace_id: UUID, actor: CurrentPrincipal, members: FromDishka[ListMembers]
) -> MemberListResponse:
    """Owners first. Email addresses only for admins and owners."""
    return MemberListResponse(
        items=[_member(found) for found in await members.execute(actor, WorkspaceId(workspace_id))]
    )


@router.patch(
    "/{workspace_id}/members/{user_id}",
    responses=SCOPED | CONFLICTS,
    summary="Change a member's role",
)
async def change_role(
    workspace_id: UUID,
    user_id: int,
    actor: CurrentPrincipal,
    payload: RoleRequest,
    change: FromDishka[ChangeRole],
) -> MemberResponse:
    """Only on members below the caller's role, and only to a role below it - an owner may do
    anything. `409 last_owner` when it would leave the team without one."""
    return _member(
        await change.execute(actor, WorkspaceId(workspace_id), UserId(user_id), payload.role)
    )


@router.delete(
    "/{workspace_id}/members/{user_id}",
    responses=SCOPED | CONFLICTS,
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Remove a member, or leave",
)
async def remove_member(
    workspace_id: UUID,
    user_id: int,
    actor: CurrentPrincipal,
    remove: FromDishka[RemoveMember],
) -> None:
    """Your own id leaves. Anyone else needs a role above theirs."""
    await remove.execute(actor, WorkspaceId(workspace_id), UserId(user_id))


@router.post(
    "/{workspace_id}/members",
    responses=SCOPED | CONFLICTS,
    status_code=status.HTTP_201_CREATED,
    summary="Add an organisation member to a team",
)
async def add_team_member(
    workspace_id: UUID,
    actor: CurrentPrincipal,
    payload: TeamMemberRequest,
    add: FromDishka[AddTeamMember],
) -> MemberResponse:
    """Admin or owner of a team inside an organisation, granting a role strictly below their
    own, to a person who already belongs to the organisation. `409 organization_required` for
    a standalone team, `409 not_organization_member`, `409 already_member`,
    `409 invitation_limit` past 100 members."""
    return _member(
        await add.execute(actor, WorkspaceId(workspace_id), UserId(payload.user_id), payload.role)
    )


@router.get("/{workspace_id}/invitations", responses=SCOPED, summary="Pending invitations")
async def list_invitations(
    workspace_id: UUID, actor: CurrentPrincipal, invitations: FromDishka[ListInvitations]
) -> InvitationListResponse:
    return InvitationListResponse(
        items=[
            _invitation(found)
            for found in await invitations.execute(actor, WorkspaceId(workspace_id))
        ]
    )


@router.post(
    "/{workspace_id}/invitations",
    responses=SCOPED | CONFLICTS | THROTTLED,
    status_code=status.HTTP_201_CREATED,
    summary="Invite somebody by email",
)
async def invite_member(
    workspace_id: UUID,
    actor: CurrentPrincipal,
    payload: InvitationRequest,
    invite: FromDishka[InviteMember],
) -> InvitationResponse:
    """Mails a link valid for seven days. Re-inviting an address replaces its pending
    invitation. Twenty invitations per hour per inviter. The inviter's own address must be
    verified (`403 email_unverified`). A team inside an organisation takes its people from the
    organisation: `409 organization_managed`."""
    return _invitation(
        await invite.execute(actor, WorkspaceId(workspace_id), payload.email, payload.role)
    )


@router.delete(
    "/{workspace_id}/invitations/{invitation_id}",
    responses=SCOPED,
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Revoke a pending invitation",
)
async def revoke_invitation(
    workspace_id: UUID,
    invitation_id: int,
    actor: CurrentPrincipal,
    revoke: FromDishka[RevokeInvitation],
) -> None:
    await revoke.execute(actor, WorkspaceId(workspace_id), invitation_id)


@invitations_router.post(
    "/inspect", responses=REQUIRES_TOKEN | MAY_BE_MISSING, summary="What an invitation is for"
)
async def inspect_invitation(
    _actor: CurrentPrincipal,
    payload: InvitationTokenRequest,
    inspect: FromDishka[InspectInvitation],
) -> InvitationPreviewResponse:
    """Signed in, so a link alone does not tell a stranger which team it opens. The token
    travels in the body, never in a URL that would end up in logs."""
    return _preview(await inspect.execute(payload.token))


@invitations_router.post(
    "/accept", responses=REQUIRES_TOKEN | FORBIDDEN | MAY_BE_MISSING, summary="Join a workspace"
)
async def accept_invitation(
    actor: CurrentPrincipal,
    payload: InvitationTokenRequest,
    accept: FromDishka[AcceptInvitation],
) -> WorkspaceResponse:
    """Only for the account whose verified address the invitation was sent to
    (`403 invitation_mismatch`)."""
    return _workspace(await accept.execute(actor, payload.token))
