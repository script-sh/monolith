from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping
    from datetime import datetime

    from src.app.domain.users.value_objects.user_id import UserId
    from src.app.domain.workspaces.entities import Invitation, Membership, Workspace
    from src.app.domain.workspaces.organizations import OrganizationId, OrgRole
    from src.app.domain.workspaces.value_objects import Role, WorkspaceId


@dataclass(frozen=True, slots=True)
class WorkspaceListing:
    workspace: Workspace
    role: Role
    member_count: int
    organization_name: str | None = None
    organization_role: OrgRole | None = None


@dataclass(frozen=True, slots=True)
class PrincipalRoles:
    """Team and personal roles, and organisation roles, in one read. They are kept apart: an
    organisation role is never a team role (D3)."""

    workspaces: Mapping[WorkspaceId, Role]
    organizations: Mapping[OrganizationId, OrgRole]


@dataclass(frozen=True, slots=True)
class MemberListing:
    user_id: UserId
    username: str | None
    email: str
    role: Role
    joined_at: datetime


@dataclass(frozen=True, slots=True)
class OpenInvitation:
    invitation: Invitation
    workspace_name: str
    invited_by: str | None


class WorkspaceRepository(ABC):
    """Workspaces and their members. Every read that answers "may this user act here" sees
    live workspaces only, so a deleted team stops granting anything at once."""

    @abstractmethod
    async def add(self, workspace: Workspace, owner: Membership) -> None: ...

    @abstractmethod
    async def get(self, workspace_id: WorkspaceId) -> Workspace | None:
        """Live only."""

    @abstractmethod
    async def get_deleted(self, workspace_id: WorkspaceId) -> Workspace | None: ...

    @abstractmethod
    async def lock(
        self, workspace_id: WorkspaceId, *, include_deleted: bool = False
    ) -> Workspace | None:
        """Live only unless asked, `FOR UPDATE`: membership changes serialise on it, so two
        owners stepping down at once cannot both pass the last-owner check."""

    @abstractmethod
    async def personal_of(self, user_id: UserId) -> Workspace | None: ...

    @abstractmethod
    async def list_for(self, user_id: UserId) -> list[WorkspaceListing]:
        """Personal first; then standalone teams by name; then teams of organisations by the
        organisation's name, then their own."""

    @abstractmethod
    async def count_owned_standalone_teams(self, user_id: UserId) -> int: ...

    @abstractmethod
    async def set_name(self, workspace_id: WorkspaceId, name: str) -> None: ...

    @abstractmethod
    async def set_deleted(self, workspace_id: WorkspaceId, at: datetime | None) -> None: ...

    @abstractmethod
    async def set_organization(
        self, workspace_id: WorkspaceId, organization_id: OrganizationId | None
    ) -> None:
        """Move in or detach. The caller holds the team's row lock."""

    @abstractmethod
    async def roles_of(self, user_id: UserId) -> PrincipalRoles:
        """Every live workspace and every live organisation the user belongs to."""

    @abstractmethod
    async def role_of(
        self, workspace_id: WorkspaceId, user_id: UserId, *, include_deleted: bool = False
    ) -> Role | None:
        """None for a non-member, and for a deleted workspace unless asked to look there."""

    @abstractmethod
    async def members(self, workspace_id: WorkspaceId) -> list[MemberListing]:
        """Owners first, then by join time."""

    @abstractmethod
    async def add_member(self, membership: Membership) -> None: ...

    @abstractmethod
    async def set_role(self, workspace_id: WorkspaceId, user_id: UserId, role: Role) -> None: ...

    @abstractmethod
    async def remove_member(self, workspace_id: WorkspaceId, user_id: UserId) -> None: ...

    @abstractmethod
    async def count_members(self, workspace_id: WorkspaceId) -> int: ...

    @abstractmethod
    async def count_owners(self, workspace_id: WorkspaceId) -> int: ...

    @abstractmethod
    async def has_member_with_email(self, workspace_id: WorkspaceId, email: str) -> bool: ...

    @abstractmethod
    async def standalone_teams_of_owner(
        self, user_id: UserId
    ) -> list[tuple[WorkspaceId, int, int]]:
        """Live teams outside any organisation the user owns, each with its owner count and
        member count."""

    @abstractmethod
    async def purgeable(self, cutoff: datetime, limit: int) -> list[WorkspaceId]:
        """Teams deleted before the cutoff."""

    @abstractmethod
    async def hard_delete(self, workspace_id: WorkspaceId) -> None:
        """Playbooks, versions and invitations cascade."""


class InvitationRepository(ABC):
    @abstractmethod
    async def add(self, invitation: Invitation) -> Invitation: ...

    @abstractmethod
    async def pending(self, workspace_id: WorkspaceId, now: datetime) -> list[Invitation]: ...

    @abstractmethod
    async def count_pending(self, workspace_id: WorkspaceId, now: datetime) -> int: ...

    @abstractmethod
    async def revoke(self, workspace_id: WorkspaceId, invitation_id: int, at: datetime) -> bool:
        """Conditional on still being pending; False when there was nothing to revoke."""

    @abstractmethod
    async def revoke_for_email(
        self, workspace_id: WorkspaceId, email: str, at: datetime
    ) -> None: ...

    @abstractmethod
    async def find_open(self, token_hash: str, now: datetime) -> OpenInvitation | None:
        """Open means not accepted, not revoked, not expired, and its workspace is live."""

    @abstractmethod
    async def mark_accepted(self, invitation_id: int, at: datetime) -> bool:
        """Conditional, so two tabs accepting one link add the member once."""
