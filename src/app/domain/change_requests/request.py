from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Final

if TYPE_CHECKING:
    import uuid
    from collections.abc import Sequence
    from datetime import datetime

    from src.app.domain.workspaces.value_objects import WorkspaceId

MAX_RATIONALE: Final = 2000
MAX_REASON: Final = 500
STEPS_SCHEMA: Final = 1
LIST_LIMIT: Final = 100


class RequestState(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    WITHDRAWN = "withdrawn"
    SUPERSEDED = "superseded"


class RequestKind(StrEnum):
    CHANGE = "change"
    CREATE = "create"


class RolloutState(StrEnum):
    NONE = "none"
    WAITING = "waiting"
    DISPATCHED = "dispatched"
    CANCELLED = "cancelled"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class ChangeRequest:
    id: uuid.UUID
    workspace_id: WorkspaceId
    operator_id: uuid.UUID
    operator_name: str
    playbook_id: uuid.UUID | None
    playbook_title: str
    base_version_id: uuid.UUID | None
    restored_from_version_id: uuid.UUID | None
    steps: dict[str, Any]
    rollout: dict[str, Any] | None
    rationale: str
    state: RequestState
    superseded_by: uuid.UUID | None
    decided_by_user_id: int | None
    decided_by_username: str | None
    decided_at: datetime | None
    reason: str | None
    version_id: uuid.UUID | None
    rollout_state: RolloutState
    rollout_reason: str | None
    dispatch_id: uuid.UUID | None
    created_at: datetime
    kind: RequestKind = RequestKind.CHANGE
    title: str | None = None
    requested_for_user_id: int | None = None
    requested_for_username: str | None = None


@dataclass(frozen=True, slots=True)
class NewChangeRequest:
    id: uuid.UUID
    workspace_id: WorkspaceId
    operator_id: uuid.UUID
    playbook_id: uuid.UUID | None
    base_version_id: uuid.UUID | None
    restored_from_version_id: uuid.UUID | None
    steps: dict[str, Any]
    rollout: dict[str, Any] | None
    rationale: str
    kind: RequestKind = RequestKind.CHANGE
    title: str | None = None
    requested_for_user_id: int | None = None


class ChangeRequestRepository(ABC):
    @abstractmethod
    async def add(self, request: NewChangeRequest) -> None: ...

    @abstractmethod
    async def get(self, request_id: uuid.UUID) -> ChangeRequest | None: ...

    @abstractmethod
    async def page(
        self,
        workspace_id: WorkspaceId,
        *,
        operator_id: uuid.UUID | None,
        state: RequestState | None,
        limit: int,
        offset: int,
    ) -> tuple[list[ChangeRequest], int]: ...

    @abstractmethod
    async def count_pending(
        self, operator_id: uuid.UUID, *, requested_for_user_id: int | None = None
    ) -> int: ...

    @abstractmethod
    async def move(
        self,
        request_id: uuid.UUID,
        to: RequestState,
        *,
        operator_id: uuid.UUID | None = None,
        playbook_id: uuid.UUID | None = None,
        superseded_by: uuid.UUID | None = None,
        kind: RequestKind | None = None,
    ) -> bool: ...

    @abstractmethod
    async def decide(
        self,
        request_id: uuid.UUID,
        to: RequestState,
        *,
        by: int,
        reason: str | None,
        at: datetime,
        version_id: uuid.UUID | None,
        rollout_state: RolloutState,
        playbook_id: uuid.UUID | None = None,
    ) -> bool: ...

    @abstractmethod
    async def settle_rollout(
        self,
        request_id: uuid.UUID,
        to: RolloutState,
        *,
        reason: str | None,
        dispatch_id: uuid.UUID | None = None,
        skipped: Sequence[dict[str, str]] = (),
    ) -> bool: ...

    @abstractmethod
    async def waiting_for(self, version_id: uuid.UUID) -> list[uuid.UUID]: ...

    @abstractmethod
    async def waiting_overdue(self) -> list[uuid.UUID]: ...

    @abstractmethod
    async def waiting_in(self, workspace_id: WorkspaceId) -> list[uuid.UUID]: ...

    @abstractmethod
    async def withdraw_pending(
        self, *, operator_id: uuid.UUID | None = None, playbook_id: uuid.UUID | None = None
    ) -> int: ...

    @abstractmethod
    async def cancel_waiting(
        self,
        *,
        workspace_id: WorkspaceId | None = None,
        operator_id: uuid.UUID | None = None,
        reason: str,
    ) -> int: ...

    @abstractmethod
    async def jobs_of(self, request_id: uuid.UUID) -> list[dict[str, Any]]: ...
