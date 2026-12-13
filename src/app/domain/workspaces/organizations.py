"""Organisations group teams under one wallet (`ORGANIZATIONS_SPEC.md`).

An organisation role grants nothing inside a team: a team's own member list stays the truth of
who may touch its servers (D3). Org roles decide who runs the organisation itself.
"""

from __future__ import annotations

import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Final, Self

from src.app.domain.shared.value_object import ValueObject
from src.app.domain.workspaces.entities import INVITATION_TTL
from src.app.domain.workspaces.value_objects import Role

if TYPE_CHECKING:
    from datetime import datetime
    from decimal import Decimal

    from src.app.domain.users.value_objects.user_id import UserId
    from src.app.domain.workspaces.entities import Workspace
    from src.app.domain.workspaces.value_objects import WorkspaceId, WorkspaceName

MAX_TEAMS_PER_ORGANIZATION: Final = 50
MAX_OWNED_ORGANIZATIONS: Final = 10
MAX_ORGANIZATION_MEMBERS: Final = 500
MAX_PENDING_ORGANIZATION_INVITATIONS: Final = 50
ORGANIZATION_EVENT_RETENTION: Final = timedelta(days=365)


@dataclass(frozen=True, slots=True)
class OrganizationId(ValueObject):
    value: uuid.UUID

    @classmethod
    def generate(cls) -> Self:
        return cls(uuid.uuid4())

    def __str__(self) -> str:
        return str(self.value)


class OrgRole(StrEnum):
    """Ordered: each role holds everything the ones below it hold."""

    MEMBER = "member"
    ADMIN = "admin"
    OWNER = "owner"

    @property
    def rank(self) -> int:
        return _RANKS[self]

    def at_least(self, other: OrgRole) -> bool:
        return self.rank >= other.rank


_RANKS: Final = {OrgRole.MEMBER: 0, OrgRole.ADMIN: 1, OrgRole.OWNER: 2}

# The highest team role an org manager may hand out. An admin cannot create or grant a team
# owner: only an org owner decides who owns a team (D6, D10).
GRANT_CAP: Final = {OrgRole.OWNER: Role.OWNER, OrgRole.ADMIN: Role.ADMIN}


class OrgAction(StrEnum):
    ORGANIZATION_CREATED = "organization.created"
    ORGANIZATION_RENAMED = "organization.renamed"
    ORGANIZATION_DELETED = "organization.deleted"
    ORGANIZATION_RESTORED = "organization.restored"
    MEMBER_JOINED = "org_member.joined"
    MEMBER_ROLE_CHANGED = "org_member.role_changed"
    MEMBER_REMOVED = "org_member.removed"
    MEMBER_LEFT = "org_member.left"
    INVITATION_SENT = "org_invitation.sent"
    INVITATION_REVOKED = "org_invitation.revoked"
    TEAM_CREATED = "team.created"
    TEAM_ARCHIVED = "team.archived"
    TEAM_RESTORED = "team.restored"
    TEAM_MEMBER_GRANTED = "team.member_granted"
    TEAM_MOVED_IN = "team.moved_in"
    TEAM_DETACHED = "team.detached"
    AI_PROVIDER_ADDED = "ai_provider.added"
    AI_PROVIDER_CHANGED = "ai_provider.changed"
    AI_PROVIDER_REMOVED = "ai_provider.removed"
    AI_PROVIDER_TESTED = "ai_provider.tested"


@dataclass(frozen=True, slots=True)
class Organization:
    id: OrganizationId
    name: WorkspaceName
    created_at: datetime
    deleted_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class OrgMembership:
    organization_id: OrganizationId
    user_id: UserId
    role: OrgRole
    created_at: datetime


@dataclass(frozen=True, slots=True)
class OrganizationListing:
    organization: Organization
    role: OrgRole
    member_count: int
    team_count: int


@dataclass(frozen=True, slots=True)
class OrgMemberListing:
    user_id: UserId
    username: str | None
    email: str
    role: OrgRole
    joined_at: datetime
    team_ids: list[WorkspaceId]


@dataclass(frozen=True, slots=True)
class TeamSummary:
    workspace: Workspace
    member_count: int
    machine_count: int
    spend_month_usd: Decimal
    my_role: Role | None
    owners: list[tuple[UserId, str | None]]


@dataclass(frozen=True, slots=True)
class OrgInvitation:
    """`team_id` and `team_role` name the team the person is put into on top of the
    organisation, if it still has room (D8). A purged team nulls `team_id` and leaves the role,
    which means "no team"."""

    organization_id: OrganizationId
    email: str
    role: OrgRole
    token_hash: str
    invited_by: UserId | None
    created_at: datetime
    expires_at: datetime
    team_id: WorkspaceId | None = None
    team_role: Role | None = None
    id: int | None = None
    accepted_at: datetime | None = None
    revoked_at: datetime | None = None

    @classmethod
    def issue(
        cls,
        *,
        organization_id: OrganizationId,
        email: str,
        role: OrgRole,
        team_id: WorkspaceId | None,
        team_role: Role | None,
        token_hash: str,
        invited_by: UserId,
        at: datetime,
    ) -> Self:
        return cls(
            organization_id=organization_id,
            email=email,
            role=role,
            team_id=team_id,
            team_role=team_role,
            token_hash=token_hash,
            invited_by=invited_by,
            created_at=at,
            expires_at=at + INVITATION_TTL,
        )


@dataclass(frozen=True, slots=True)
class OpenOrgInvitation:
    invitation: OrgInvitation
    organization_name: str
    # None when the invitation names no team or the team is no longer a live team of the
    # organisation.
    team_name: str | None
    invited_by: str | None


class OrganizationRepository(ABC):
    """Every method runs in the caller's transaction. The organisation row is locked first in
    every path that also locks anything else (`CLAUDE.md`, lock order)."""

    @abstractmethod
    async def add(self, organization: Organization, owner: OrgMembership) -> None: ...

    @abstractmethod
    async def get(self, organization_id: OrganizationId) -> Organization | None:
        """Live only."""

    @abstractmethod
    async def get_deleted(self, organization_id: OrganizationId) -> Organization | None: ...

    @abstractmethod
    async def lock(
        self, organization_id: OrganizationId, *, include_deleted: bool = False
    ) -> Organization | None:
        """`FOR UPDATE`: member changes, joins and team creation serialise on it."""

    @abstractmethod
    async def list_for(self, user_id: UserId) -> list[OrganizationListing]: ...

    @abstractmethod
    async def role_of(
        self, organization_id: OrganizationId, user_id: UserId, *, include_deleted: bool = False
    ) -> OrgRole | None: ...

    @abstractmethod
    async def members(self, organization_id: OrganizationId) -> list[OrgMemberListing]:
        """Owners first, then by join time."""

    @abstractmethod
    async def add_member_if_absent(self, membership: OrgMembership) -> bool: ...

    @abstractmethod
    async def set_role(
        self, organization_id: OrganizationId, user_id: UserId, role: OrgRole
    ) -> None: ...

    @abstractmethod
    async def remove_member(
        self, organization_id: OrganizationId, user_id: UserId
    ) -> list[WorkspaceId]:
        """Deletes the org row and every team membership of that user in every team of the
        organisation, live or soft-deleted (D9). Returns the teams it left."""

    @abstractmethod
    async def count_owners(self, organization_id: OrganizationId) -> int: ...

    @abstractmethod
    async def count_members(self, organization_id: OrganizationId) -> int: ...

    @abstractmethod
    async def count_teams(self, organization_id: OrganizationId) -> int:
        """Live teams."""

    @abstractmethod
    async def owned_by(self, user_id: UserId) -> list[OrganizationId]:
        """Live organisations the user owns, in id order, unlocked."""

    @abstractmethod
    async def set_name(self, organization_id: OrganizationId, name: str) -> None: ...

    @abstractmethod
    async def set_deleted(self, organization_id: OrganizationId, at: datetime) -> list[WorkspaceId]:
        """The organisation, then its live teams, with one `at`. Returns those teams."""

    @abstractmethod
    async def restore(self, organization_id: OrganizationId) -> list[WorkspaceId]:
        """The organisation, and exactly the teams that were deleted with it."""

    @abstractmethod
    async def teams(
        self,
        organization_id: OrganizationId,
        viewer: UserId,
        *,
        workspace_id: WorkspaceId | None = None,
    ) -> list[TeamSummary]:
        """Live teams by name, with their aggregates; `workspace_id` narrows to one."""

    @abstractmethod
    async def purgeable(self, cutoff: datetime, limit: int) -> list[OrganizationId]:
        """Deleted before the cutoff with no team row left."""

    @abstractmethod
    async def blocked_by_teams(self, cutoff: datetime) -> int:
        """Organisations past the cutoff that still hold a team row."""

    @abstractmethod
    async def hard_delete(self, organization_id: OrganizationId) -> None: ...


class OrganizationActivityLog(ABC):
    """Writes into the caller's transaction, like the workspace log (D19)."""

    @abstractmethod
    async def record(
        self,
        organization_id: OrganizationId,
        actor: UserId | None,
        action: OrgAction,
        details: dict[str, Any],
        at: datetime,
    ) -> None: ...

    @abstractmethod
    async def delete_before(self, cutoff: datetime, limit: int) -> int: ...


class OrgInvitationRepository(ABC):
    """Mirrors `InvitationRepository`; every method runs in the caller's transaction."""

    @abstractmethod
    async def add(self, invitation: OrgInvitation) -> OrgInvitation: ...

    @abstractmethod
    async def pending(
        self, organization_id: OrganizationId, now: datetime
    ) -> list[OrgInvitation]: ...

    @abstractmethod
    async def count_pending(self, organization_id: OrganizationId, now: datetime) -> int: ...

    @abstractmethod
    async def revoke(
        self, organization_id: OrganizationId, invitation_id: int, at: datetime
    ) -> bool:
        """Conditional on still being pending; False when there was nothing to revoke."""

    @abstractmethod
    async def revoke_for_email(
        self, organization_id: OrganizationId, email: str, at: datetime
    ) -> None: ...

    @abstractmethod
    async def find_open(self, token_hash: str, now: datetime) -> OpenOrgInvitation | None:
        """Open means not accepted, not revoked, not expired, and its organisation is live."""

    @abstractmethod
    async def mark_accepted(self, invitation_id: int, at: datetime) -> bool:
        """Conditional, so two tabs accepting one link add the member once."""
