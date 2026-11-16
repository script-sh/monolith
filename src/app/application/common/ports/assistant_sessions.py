from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import uuid

    from src.app.domain.workspaces.value_objects import Role, WorkspaceId


@dataclass(frozen=True, slots=True)
class LiveSession:
    session_id: uuid.UUID
    workspace_id: WorkspaceId
    operator_id: uuid.UUID
    user_id: int
    role: Role
    state: str
    stop_requested: bool
    over_allotment: bool


class AssistantSessions(ABC):
    @abstractmethod
    async def live(self, session_id: uuid.UUID) -> LiveSession | None: ...

    @abstractmethod
    async def pause(self, session_id: uuid.UUID, reason: str) -> bool: ...

    @abstractmethod
    async def end_all(self, workspace_id: WorkspaceId) -> int: ...

    @abstractmethod
    async def forget_key(self, workspace_id: WorkspaceId) -> None: ...
