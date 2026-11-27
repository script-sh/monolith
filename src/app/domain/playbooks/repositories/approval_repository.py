"""Whether a second admin let a version through (`FOUR_EYES_SPEC.md`)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Final

from src.app.core.errors.base import ConflictError, ForbiddenError

if TYPE_CHECKING:
    from datetime import datetime

    from src.app.domain.playbooks.value_objects.identifiers import PlaybookId, VersionId
    from src.app.domain.users.value_objects.user_id import UserId
    from src.app.domain.workspaces.value_objects import WorkspaceId


FOUR_EYES_OFF: Final = "four-eyes turned off"


class ApprovalState(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class OwnVersionError(ForbiddenError):
    code = "own_version"

    def __init__(self) -> None:
        super().__init__("Somebody other than the person who published it must decide.")


class NotPendingError(ConflictError):
    code = "not_pending"

    def __init__(self) -> None:
        super().__init__("This version is not waiting for approval.")


@dataclass(frozen=True, slots=True)
class Approval:
    state: ApprovalState
    requested_by: UserId | None
    requested_by_name: str | None
    requested_at: datetime
    decided_by_name: str | None = None
    decided_at: datetime | None = None
    reason: str | None = None

    def blocks(self, *, four_eyes: bool) -> bool:
        """F5, F7: a rejection always blocks; waiting blocks only while four-eyes is on."""
        if self.state is ApprovalState.REJECTED:
            return True
        return self.state is ApprovalState.PENDING and four_eyes


@dataclass(frozen=True, slots=True)
class PendingVersion:
    version_id: VersionId
    playbook_id: PlaybookId
    playbook_title: str
    version_number: int
    requested_by: str | None
    requested_at: datetime


class ApprovalRepository(ABC):
    @abstractmethod
    async def get(self, version_id: VersionId) -> Approval | None:
        """None is a version minted without four-eyes: approved by construction."""

    @abstractmethod
    async def request(self, version_id: VersionId, by: UserId, at: datetime) -> None: ...

    @abstractmethod
    async def decide(
        self,
        version_id: VersionId,
        state: ApprovalState,
        by: UserId,
        at: datetime,
        reason: str | None,
    ) -> bool:
        """Conditional on still being pending; False when somebody decided first."""

    @abstractmethod
    async def approve_pending(
        self,
        *,
        workspace_id: WorkspaceId | None = None,
        playbook_id: PlaybookId | None = None,
        by: UserId | None,
        at: datetime,
        reason: str,
    ) -> list[VersionId]:
        """Approves every pending row of a workspace's or a playbook's versions with one
        conditional UPDATE and returns only the rows it changed: a concurrent reject keeps its
        row, and the caller signs nothing it did not approve. `by` is None only for the signing
        backfill, which no person decided."""

    @abstractmethod
    async def waiting_without_four_eyes(self) -> list[WorkspaceId]:
        """Workspaces whose four-eyes is off but that still hold pending rows: switched off
        before switching off approved what waited, so nothing ever signed them."""

    @abstractmethod
    async def latest_servable(
        self, playbook_id: PlaybookId, *, four_eyes: bool
    ) -> VersionId | None:
        """F6: the newest version no approval blocks."""

    @abstractmethod
    async def pending_in(self, workspace_id: WorkspaceId) -> list[PendingVersion]:
        """Oldest first."""
