"""A machine token: the workspace's key for a server or a CI runner (`MACHINES_SPEC.md`).

It belongs to the workspace, not to whoever made it, so a server keeps pulling after that person
leaves. It opens `/pull` and run reports and nothing else (M6).
"""

from __future__ import annotations

import secrets
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from datetime import datetime

    from src.app.domain.playbooks.value_objects.identifiers import PlaybookId
    from src.app.domain.users.value_objects.user_id import UserId
    from src.app.domain.workspaces.value_objects import WorkspaceId

MACHINE_TOKEN_PREFIX: Final = "ssmt_"
MAX_ACTIVE_MACHINE_TOKENS: Final = 50
MAX_MACHINE_TOKEN_NAME: Final = 60
MAX_EXPIRY_DAYS: Final = 365
ONBOARDING_TOKEN_NAME: Final = "Onboarding"
ONBOARDING_WINDOW: Final = timedelta(hours=1)
ONBOARDING_ENROLMENTS: Final = 5


class TokenPurpose(StrEnum):
    MANUAL = "manual"
    ONBOARDING = "onboarding"


def new_machine_secret() -> str:
    return MACHINE_TOKEN_PREFIX + secrets.token_urlsafe(32)


def looks_like_a_machine_token(value: str) -> bool:
    return value.startswith(MACHINE_TOKEN_PREFIX) and 30 <= len(value) <= 100


def expiry_after(now: datetime, days: int | None) -> datetime | None:
    return None if days is None else now + timedelta(days=days)


@dataclass(frozen=True, slots=True)
class MachineToken:
    workspace_id: WorkspaceId
    name: str
    prefix: str
    token_hash: str
    # Explicit rather than "an empty list means all" (M3): a scoped token whose last playbook
    # was deleted must open nothing, never widen into everything.
    all_playbooks: bool
    playbook_ids: frozenset[PlaybookId] = field(default_factory=frozenset)
    created_by: UserId | None = None
    id: int | None = None
    created_at: datetime | None = None
    expires_at: datetime | None = None
    last_used_at: datetime | None = None
    revoked_at: datetime | None = None
    # The enrolment window (ONBOARDING_PLAN O1): null is no limit. Only enrolment reads them. An
    # onboarding token also expires with its window until its first enrolment clears the expiry,
    # so an unused one dies and the machine of a used one keeps pulling as it.
    enroll_until: datetime | None = None
    enrollments_left: int | None = None
    purpose: TokenPurpose = TokenPurpose.MANUAL
    # T6: whether a machine enrolling with it may choose its own labels. Off, the labels it sends
    # are dropped and an admin sets them, so a server cannot name itself `env=prod`.
    agent_labels: bool = False

    def is_live(self, now: datetime) -> bool:
        return self.revoked_at is None and (self.expires_at is None or now < self.expires_at)

    def opens(self, workspace_id: WorkspaceId, playbook_id: PlaybookId, now: datetime) -> bool:
        """M4: the playbook's workspace is read at the moment of the pull, so a playbook moved
        out closes to this token at once."""
        return (
            self.is_live(now)
            and workspace_id == self.workspace_id
            and (self.all_playbooks or playbook_id in self.playbook_ids)
        )


@dataclass(frozen=True, slots=True)
class ClosedOnboarding:
    revoked: list[int]
    closed: list[int]


@dataclass(frozen=True, slots=True)
class ScopedPlaybook:
    id: PlaybookId
    title: str


@dataclass(frozen=True, slots=True)
class MachineTokenListing:
    token: MachineToken
    playbooks: list[ScopedPlaybook]
    created_by: str | None


class MachineTokenRepository(ABC):
    @abstractmethod
    async def add(self, token: MachineToken) -> MachineToken: ...

    @abstractmethod
    async def list_for(self, workspace_id: WorkspaceId) -> list[MachineTokenListing]:
        """Newest first, revoked and expired ones included (M9)."""

    @abstractmethod
    async def count_active(self, workspace_id: WorkspaceId, now: datetime) -> int: ...

    @abstractmethod
    async def revoke(self, workspace_id: WorkspaceId, token_id: int, at: datetime) -> bool:
        """Conditional on the workspace and on not being revoked already; False otherwise."""

    @abstractmethod
    async def find(self, token_hash: str) -> MachineToken | None:
        """Whatever its state: whether it opens anything is `MachineToken.opens`."""

    @abstractmethod
    async def get(self, token_id: int) -> MachineToken | None:
        """By id, whatever its state - for a machine enrolled with it (`FLEET_SPEC.md` E3)."""

    @abstractmethod
    async def spend_enrolment(self, token_id: int) -> bool:
        """One enrolment off the token, conditional on it being unrevoked, inside its window and
        with enrolments left, on the database clock; False when any of them fails."""

    @abstractmethod
    async def close_onboarding(
        self, workspace_id: WorkspaceId, created_by: UserId
    ) -> ClosedOnboarding:
        """For `created_by`'s live onboarding tokens in the workspace: revokes those with no
        live machine and closes the enrolment window of the others, on the database clock."""

    @abstractmethod
    async def unscope(self, playbook_id: PlaybookId) -> None:
        """Drops the playbook from every token's chosen list (M5)."""
