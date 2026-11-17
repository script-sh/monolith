from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import uuid

    from src.app.domain.workspaces.value_objects import WorkspaceId


class AssistantKeys(ABC):
    @abstractmethod
    async def sealed_operator(self, workspace_id: WorkspaceId) -> uuid.UUID | None: ...

    @abstractmethod
    async def store(
        self, workspace_id: WorkspaceId, operator_id: uuid.UUID, sealed: bytes
    ) -> None: ...


class AssistantSealer(ABC):
    @property
    @abstractmethod
    def available(self) -> bool: ...

    @abstractmethod
    def seal(self, operator_id: uuid.UUID, secret: str) -> bytes: ...
