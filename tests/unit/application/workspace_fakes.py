"""In-memory workspaces and invitations, holding the same invariants the tables do: one personal
workspace per user, one membership per user and workspace, live-only reads where the port says
so."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Any

from src.app.domain.playbooks.repositories.version_policy_repository import (
    Release,
    VersionPolicyRepository,
)
from src.app.domain.playbooks.value_objects.link_limits import LinkLimits
from src.app.domain.workspaces.activity import Action, ActivityEntry, ActivityLog
from src.app.domain.workspaces.machine_tokens import (
    ClosedOnboarding,
    MachineToken,
    MachineTokenListing,
    MachineTokenRepository,
)
from src.app.domain.workspaces.organizations import (
    OrgAction,
    Organization,
    OrganizationActivityLog,
    OrganizationId,
    OrganizationListing,
    OrganizationRepository,
    OrgMemberListing,
    OrgMembership,
    OrgRole,
    TeamSummary,
)
from src.app.domain.workspaces.repositories import (
    InvitationRepository,
    MemberListing,
    OpenInvitation,
    PrincipalRoles,
    WorkspaceListing,
    WorkspaceRepository,
)
from src.app.domain.workspaces.value_objects import Role, WorkspaceKind, WorkspaceName

if TYPE_CHECKING:
    from datetime import datetime

    from src.app.domain.playbooks.value_objects.identifiers import PlaybookId, VersionId
    from src.app.domain.users.value_objects.user_id import UserId
    from src.app.domain.workspaces.entities import Invitation, Membership, Workspace
    from src.app.domain.workspaces.organizations import OrganizationId
    from src.app.domain.workspaces.value_objects import WorkspaceId


class FakeWorkspaceRepository(WorkspaceRepository):
    def __init__(self) -> None:
        self.workspaces: dict[WorkspaceId, Workspace] = {}
        self.memberships: dict[tuple[WorkspaceId, UserId], Membership] = {}
        self.emails: dict[UserId, str] = {}
        self.hard_deleted: list[WorkspaceId] = []

    def _live(self, workspace_id: WorkspaceId) -> Workspace | None:
        found = self.workspaces.get(workspace_id)
        return found if found is not None and found.deleted_at is None else None

    async def add(self, workspace: Workspace, owner: Membership) -> None:
        if workspace.personal_owner_id is not None and any(
            other.personal_owner_id == workspace.personal_owner_id
            for other in self.workspaces.values()
        ):
            raise AssertionError("a second personal workspace for one user")
        self.workspaces[workspace.id] = workspace
        await self.add_member(owner)

    async def get(self, workspace_id: WorkspaceId) -> Workspace | None:
        return self._live(workspace_id)

    async def get_deleted(self, workspace_id: WorkspaceId) -> Workspace | None:
        found = self.workspaces.get(workspace_id)
        return found if found is not None and found.deleted_at is not None else None

    async def lock(
        self, workspace_id: WorkspaceId, *, include_deleted: bool = False
    ) -> Workspace | None:
        return self.workspaces.get(workspace_id) if include_deleted else self._live(workspace_id)

    async def personal_of(self, user_id: UserId) -> Workspace | None:
        return next((w for w in self.workspaces.values() if w.personal_owner_id == user_id), None)

    async def list_for(self, user_id: UserId) -> list[WorkspaceListing]:
        listings = [
            WorkspaceListing(
                workspace=workspace,
                role=self.memberships[(workspace.id, user_id)].role,
                member_count=await self.count_members(workspace.id),
            )
            for workspace in self.workspaces.values()
            if workspace.deleted_at is None and (workspace.id, user_id) in self.memberships
        ]
        return sorted(
            listings,
            key=lambda listing: (
                listing.workspace.kind is not WorkspaceKind.PERSONAL,
                listing.workspace.name.value.lower(),
            ),
        )

    async def count_owned_standalone_teams(self, user_id: UserId) -> int:
        return sum(
            1
            for (workspace_id, member), membership in self.memberships.items()
            if member == user_id
            and membership.role is Role.OWNER
            and (live := self._live(workspace_id)) is not None
            and not live.is_personal
            and live.organization_id is None
        )

    async def set_name(self, workspace_id: WorkspaceId, name: str) -> None:
        self.workspaces[workspace_id] = replace(
            self.workspaces[workspace_id], name=WorkspaceName(name)
        )

    async def set_deleted(self, workspace_id: WorkspaceId, at: datetime | None) -> None:
        self.workspaces[workspace_id] = replace(self.workspaces[workspace_id], deleted_at=at)

    async def set_organization(
        self, workspace_id: WorkspaceId, organization_id: OrganizationId | None
    ) -> None:
        self.workspaces[workspace_id] = replace(
            self.workspaces[workspace_id], organization_id=organization_id
        )

    async def roles_of(self, user_id: UserId) -> PrincipalRoles:
        return PrincipalRoles(
            workspaces={
                workspace_id: membership.role
                for (workspace_id, member), membership in self.memberships.items()
                if member == user_id and self._live(workspace_id) is not None
            },
            organizations={},
        )

    async def role_of(
        self, workspace_id: WorkspaceId, user_id: UserId, *, include_deleted: bool = False
    ) -> Role | None:
        if not include_deleted and self._live(workspace_id) is None:
            return None
        membership = self.memberships.get((workspace_id, user_id))
        return None if membership is None else membership.role

    async def members(self, workspace_id: WorkspaceId) -> list[MemberListing]:
        rows = [m for (w, _), m in self.memberships.items() if w == workspace_id]
        rows.sort(key=lambda m: (-m.role.rank, m.created_at))
        return [
            MemberListing(
                user_id=m.user_id,
                username=f"user{m.user_id.value}",
                email=self.emails.get(m.user_id, f"user{m.user_id.value}@example.com"),
                role=m.role,
                joined_at=m.created_at,
            )
            for m in rows
        ]

    async def add_member(self, membership: Membership) -> None:
        key = (membership.workspace_id, membership.user_id)
        if key in self.memberships:
            raise AssertionError("duplicate membership")
        self.memberships[key] = membership

    async def set_role(self, workspace_id: WorkspaceId, user_id: UserId, role: Role) -> None:
        self.memberships[(workspace_id, user_id)] = replace(
            self.memberships[(workspace_id, user_id)], role=role
        )

    async def remove_member(self, workspace_id: WorkspaceId, user_id: UserId) -> None:
        self.memberships.pop((workspace_id, user_id), None)

    async def count_members(self, workspace_id: WorkspaceId) -> int:
        return sum(1 for (w, _) in self.memberships if w == workspace_id)

    async def count_owners(self, workspace_id: WorkspaceId) -> int:
        return sum(
            1
            for (w, _), m in self.memberships.items()
            if w == workspace_id and m.role is Role.OWNER
        )

    async def has_member_with_email(self, workspace_id: WorkspaceId, email: str) -> bool:
        return any(listing.email == email for listing in await self.members(workspace_id))

    async def standalone_teams_of_owner(
        self, user_id: UserId
    ) -> list[tuple[WorkspaceId, int, int]]:
        return [
            (w, await self.count_owners(w), await self.count_members(w))
            for (w, member), m in sorted(
                self.memberships.items(), key=lambda item: item[0][0].value
            )
            if member == user_id
            and m.role is Role.OWNER
            and (live := self._live(w)) is not None
            and not live.is_personal
            and live.organization_id is None
        ]

    async def purgeable(self, cutoff: datetime, limit: int) -> list[WorkspaceId]:
        return [
            w.id
            for w in self.workspaces.values()
            if not w.is_personal and w.deleted_at is not None and w.deleted_at < cutoff
        ][:limit]

    async def hard_delete(self, workspace_id: WorkspaceId) -> None:
        self.workspaces.pop(workspace_id, None)
        for key in [key for key in self.memberships if key[0] == workspace_id]:
            del self.memberships[key]
        self.hard_deleted.append(workspace_id)


class NoOrganizations(OrganizationRepository):
    """For the tests that are not about organisations: there are none, and none can be made."""

    async def add(self, organization: Organization, owner: OrgMembership) -> None:
        raise AssertionError("NoOrganizations is read-only")

    async def get(self, organization_id: OrganizationId) -> Organization | None:
        return None

    async def get_deleted(self, organization_id: OrganizationId) -> Organization | None:
        return None

    async def lock(
        self, organization_id: OrganizationId, *, include_deleted: bool = False
    ) -> Organization | None:
        return None

    async def list_for(self, user_id: UserId) -> list[OrganizationListing]:
        return []

    async def role_of(
        self, organization_id: OrganizationId, user_id: UserId, *, include_deleted: bool = False
    ) -> OrgRole | None:
        return None

    async def members(self, organization_id: OrganizationId) -> list[OrgMemberListing]:
        return []

    async def add_member_if_absent(self, membership: OrgMembership) -> bool:
        raise AssertionError("NoOrganizations is read-only")

    async def set_role(
        self, organization_id: OrganizationId, user_id: UserId, role: OrgRole
    ) -> None:
        raise AssertionError("NoOrganizations is read-only")

    async def remove_member(
        self, organization_id: OrganizationId, user_id: UserId
    ) -> list[WorkspaceId]:
        raise AssertionError("NoOrganizations is read-only")

    async def count_owners(self, organization_id: OrganizationId) -> int:
        return 0

    async def count_members(self, organization_id: OrganizationId) -> int:
        return 0

    async def count_teams(self, organization_id: OrganizationId) -> int:
        return 0

    async def owned_by(self, user_id: UserId) -> list[OrganizationId]:
        return []

    async def set_name(self, organization_id: OrganizationId, name: str) -> None:
        raise AssertionError("NoOrganizations is read-only")

    async def set_deleted(self, organization_id: OrganizationId, at: datetime) -> list[WorkspaceId]:
        raise AssertionError("NoOrganizations is read-only")

    async def restore(self, organization_id: OrganizationId) -> list[WorkspaceId]:
        raise AssertionError("NoOrganizations is read-only")

    async def teams(
        self,
        organization_id: OrganizationId,
        viewer: UserId,
        *,
        workspace_id: WorkspaceId | None = None,
    ) -> list[TeamSummary]:
        return []

    async def purgeable(self, cutoff: datetime, limit: int) -> list[OrganizationId]:
        return []

    async def blocked_by_teams(self, cutoff: datetime) -> int:
        return 0

    async def hard_delete(self, organization_id: OrganizationId) -> None:
        raise AssertionError("NoOrganizations is read-only")


class NoOrganizationActivity(OrganizationActivityLog):
    async def record(
        self,
        organization_id: OrganizationId,
        actor: UserId | None,
        action: OrgAction,
        details: dict[str, Any],
        at: datetime,
    ) -> None:
        raise AssertionError("no organisation exists in this test")

    async def delete_before(self, cutoff: datetime, limit: int) -> int:
        return 0


class FakeInvitationRepository(InvitationRepository):
    def __init__(self, workspaces: FakeWorkspaceRepository) -> None:
        self._workspaces = workspaces
        self.rows: list[Invitation] = []

    def _open(self, invitation: Invitation, now: datetime) -> bool:
        return (
            invitation.is_open(now) and self._workspaces._live(invitation.workspace_id) is not None
        )

    async def add(self, invitation: Invitation) -> Invitation:
        stored = replace(invitation, id=len(self.rows) + 1)
        self.rows.append(stored)
        return stored

    async def pending(self, workspace_id: WorkspaceId, now: datetime) -> list[Invitation]:
        return [i for i in self.rows if i.workspace_id == workspace_id and i.is_open(now)]

    async def count_pending(self, workspace_id: WorkspaceId, now: datetime) -> int:
        return len(await self.pending(workspace_id, now))

    def _update(self, invitation_id: int, **changes: object) -> None:
        index = next(n for n, i in enumerate(self.rows) if i.id == invitation_id)
        self.rows[index] = replace(self.rows[index], **changes)  # type: ignore[arg-type]

    async def revoke(self, workspace_id: WorkspaceId, invitation_id: int, at: datetime) -> bool:
        for invitation in self.rows:
            if (
                invitation.id == invitation_id
                and invitation.workspace_id == workspace_id
                and invitation.accepted_at is None
                and invitation.revoked_at is None
            ):
                self._update(invitation_id, revoked_at=at)
                return True
        return False

    async def revoke_for_email(self, workspace_id: WorkspaceId, email: str, at: datetime) -> None:
        for invitation in list(self.rows):
            if (
                invitation.workspace_id == workspace_id
                and invitation.email == email
                and invitation.accepted_at is None
                and invitation.revoked_at is None
                and invitation.id is not None
            ):
                self._update(invitation.id, revoked_at=at)

    async def find_open(self, token_hash: str, now: datetime) -> OpenInvitation | None:
        for invitation in self.rows:
            if invitation.token_hash == token_hash and self._open(invitation, now):
                workspace = self._workspaces.workspaces[invitation.workspace_id]
                return OpenInvitation(invitation, workspace.name.value, "inviter")
        return None

    async def mark_accepted(self, invitation_id: int, at: datetime) -> bool:
        for invitation in self.rows:
            if (
                invitation.id == invitation_id
                and invitation.accepted_at is None
                and invitation.revoked_at is None
            ):
                self._update(invitation_id, accepted_at=at)
                return True
        return False


class FakeMachineTokenRepository(MachineTokenRepository):
    def __init__(self) -> None:
        self.rows: list[MachineToken] = []

    async def add(self, token: MachineToken) -> MachineToken:
        stored = replace(token, id=len(self.rows) + 1, created_at=token.created_at)
        self.rows.append(stored)
        return stored

    async def list_for(self, workspace_id: WorkspaceId) -> list[MachineTokenListing]:
        return [
            MachineTokenListing(token=token, playbooks=[], created_by=None)
            for token in reversed(self.rows)
            if token.workspace_id == workspace_id
        ]

    async def count_active(self, workspace_id: WorkspaceId, now: datetime) -> int:
        return sum(1 for t in self.rows if t.workspace_id == workspace_id and t.is_live(now))

    async def revoke(self, workspace_id: WorkspaceId, token_id: int, at: datetime) -> bool:
        for index, token in enumerate(self.rows):
            if token.id == token_id and token.workspace_id == workspace_id and not token.revoked_at:
                self.rows[index] = replace(token, revoked_at=at)
                return True
        return False

    async def find(self, token_hash: str) -> MachineToken | None:
        return next((t for t in self.rows if t.token_hash == token_hash), None)

    async def get(self, token_id: int) -> MachineToken | None:
        return next((t for t in self.rows if t.id == token_id), None)

    async def spend_enrolment(self, token_id: int) -> bool:
        raise NotImplementedError

    async def close_onboarding(
        self, workspace_id: WorkspaceId, created_by: UserId
    ) -> ClosedOnboarding:
        raise NotImplementedError

    async def unscope(self, playbook_id: PlaybookId) -> None:
        self.rows = [replace(t, playbook_ids=t.playbook_ids - {playbook_id}) for t in self.rows]


class RecordingActivityLog(ActivityLog):
    def __init__(self) -> None:
        self.entries: list[tuple[WorkspaceId, Action, dict[str, Any]]] = []

    async def record(
        self,
        workspace_id: WorkspaceId,
        actor: UserId | None,
        action: Action,
        details: dict[str, Any],
        at: datetime,
    ) -> None:
        self.entries.append((workspace_id, action, details))

    async def page(
        self, workspace_id: WorkspaceId, limit: int, offset: int
    ) -> tuple[list[ActivityEntry], int]:
        return [], 0

    async def delete_before(self, cutoff: datetime, limit: int) -> int:
        return 0


class NoVersionPolicy(VersionPolicyRepository):
    async def limits(self, version_id: VersionId) -> LinkLimits:
        return LinkLimits()

    async def save_limits(self, version_id: VersionId, limits: LinkLimits) -> None:
        raise AssertionError("read-only")

    async def release(self, version_id: VersionId) -> Release | None:
        return None

    async def add_release(self, version_id: VersionId, by: UserId, at: datetime) -> None:
        raise AssertionError("read-only")

    async def remove_release(self, version_id: VersionId) -> bool:
        return False

    async def remove_releases_of(self, playbook_id: PlaybookId) -> None:
        raise AssertionError("read-only")

    async def payloads(self, version_id: VersionId) -> list[tuple[int, dict[str, Any]]]:
        return []
