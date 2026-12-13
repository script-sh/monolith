from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from datetime import datetime


@dataclass(frozen=True, slots=True)
class WorkspaceDTO:
    id: str
    kind: str
    name: str
    role: str
    member_count: int
    created_at: datetime
    organization: OrganizationRefDTO | None = None


@dataclass(frozen=True, slots=True)
class MemberDTO:
    user_id: int
    username: str | None
    # Only for a caller who may manage members: a viewer sees who is there, not how to mail them.
    email: str | None
    role: str
    joined_at: datetime


@dataclass(frozen=True, slots=True)
class InvitationDTO:
    id: int
    email: str
    role: str
    created_at: datetime
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class InvitationPreviewDTO:
    workspace_name: str
    role: str
    invited_by: str | None
    email: str
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class OrganizationRefDTO:
    id: str
    name: str
    role: str | None


@dataclass(frozen=True, slots=True)
class OrganizationDTO:
    id: str
    name: str
    role: str
    member_count: int
    team_count: int
    created_at: datetime


@dataclass(frozen=True, slots=True)
class TeamOwnerDTO:
    user_id: int
    username: str | None


@dataclass(frozen=True, slots=True)
class TeamSummaryDTO:
    id: str
    name: str
    member_count: int
    machine_count: int
    spend_month_usd: str
    my_role: str | None
    owners: list[TeamOwnerDTO]
    created_at: datetime


@dataclass(frozen=True, slots=True)
class OrgMemberDTO:
    user_id: int
    username: str | None
    # Only for a caller who may manage the organisation.
    email: str | None
    role: str
    team_ids: list[str]
    joined_at: datetime


@dataclass(frozen=True, slots=True)
class OrgInvitationDTO:
    id: int
    email: str
    role: str
    team_id: str | None
    team_role: str | None
    created_at: datetime
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class OrgInvitationPreviewDTO:
    organization_name: str
    role: str
    team_name: str | None
    invited_by: str | None
    email: str
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class OrgInvitationAcceptedDTO:
    organization: OrganizationDTO
    team_id: str | None
    team_granted: bool


@dataclass(frozen=True, slots=True)
class DetachedDTO:
    removed_chat_models: int
    removed_assignments: int
