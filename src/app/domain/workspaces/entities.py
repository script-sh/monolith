"""A workspace owns playbooks; a member holds one role in it (`WORKSPACES_SPEC.md`)."""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Final, Self

from src.app.domain.workspaces.value_objects import (
    Role,
    WorkspaceId,
    WorkspaceKind,
    WorkspaceName,
)

if TYPE_CHECKING:
    from src.app.domain.users.value_objects.user_id import UserId
    from src.app.domain.workspaces.organizations import OrganizationId

PERSONAL_NAME: Final = "Personal"
INVITATION_TTL: Final = timedelta(days=7)
RESTORE_WINDOW: Final = timedelta(days=30)
MAX_OWNED_TEAMS: Final = 10
MAX_MEMBERS: Final = 100
MAX_PENDING_INVITATIONS: Final = 50
INVITATIONS_PER_HOUR: Final = 20


@dataclass(frozen=True, slots=True)
class Workspace:
    id: WorkspaceId
    kind: WorkspaceKind
    name: WorkspaceName
    personal_owner_id: UserId | None
    created_at: datetime
    deleted_at: datetime | None = None
    organization_id: OrganizationId | None = None

    @classmethod
    def personal(cls, owner: UserId, at: datetime | None = None) -> Self:
        return cls(
            id=WorkspaceId.generate(),
            kind=WorkspaceKind.PERSONAL,
            name=WorkspaceName(PERSONAL_NAME),
            personal_owner_id=owner,
            created_at=at or datetime.now(UTC),
        )

    @classmethod
    def team(
        cls,
        name: WorkspaceName,
        organization_id: OrganizationId | None = None,
        at: datetime | None = None,
    ) -> Self:
        return cls(
            id=WorkspaceId.generate(),
            kind=WorkspaceKind.TEAM,
            name=name,
            personal_owner_id=None,
            created_at=at or datetime.now(UTC),
            organization_id=organization_id,
        )

    @property
    def is_personal(self) -> bool:
        return self.kind is WorkspaceKind.PERSONAL

    def restorable(self, now: datetime) -> bool:
        return self.deleted_at is not None and now - self.deleted_at <= RESTORE_WINDOW


@dataclass(frozen=True, slots=True)
class Membership:
    workspace_id: WorkspaceId
    user_id: UserId
    role: Role
    created_at: datetime


def new_invitation_secret() -> str:
    return secrets.token_urlsafe(32)


def hash_invitation_secret(secret: str) -> str:
    """sha256, as for access tokens: 256 random bits cannot be recovered from their hash (K15)."""
    return hashlib.sha256(secret.encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class Invitation:
    workspace_id: WorkspaceId
    email: str
    role: Role
    token_hash: str
    invited_by: UserId | None
    created_at: datetime
    expires_at: datetime
    id: int | None = None
    accepted_at: datetime | None = None
    revoked_at: datetime | None = None

    @classmethod
    def issue(
        cls,
        *,
        workspace_id: WorkspaceId,
        email: str,
        role: Role,
        token_hash: str,
        invited_by: UserId,
        at: datetime,
    ) -> Self:
        return cls(
            workspace_id=workspace_id,
            email=email,
            role=role,
            token_hash=token_hash,
            invited_by=invited_by,
            created_at=at,
            expires_at=at + INVITATION_TTL,
        )

    def is_open(self, now: datetime) -> bool:
        return self.accepted_at is None and self.revoked_at is None and now < self.expires_at
