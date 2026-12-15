from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import uuid
    from datetime import datetime

    from src.app.domain.workspaces.value_objects import WorkspaceId


class LiveLimitError(Exception):
    def __init__(self, scope: str) -> None:
        super().__init__(scope)
        self.scope = scope


class LiveUnavailableError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class LiveEntry:
    id: str
    sample: str


class LiveSamples(ABC):
    @abstractmethod
    async def request(
        self,
        workspace_id: WorkspaceId,
        machine_id: uuid.UUID,
        now: datetime,
        *,
        window_seconds: int,
        workspace_limit: int,
        deployment_limit: int,
    ) -> datetime:
        """Live until `now + window`; `LiveLimitError` when the machine is not already live and a
        cap is full."""

    @abstractmethod
    async def until(self, machine_id: uuid.UUID, now: datetime) -> datetime | None: ...

    @abstractmethod
    async def publish(self, machine_id: uuid.UUID, sample: str, *, keep: int) -> None: ...

    @abstractmethod
    async def read(self, machine_id: uuid.UUID, after: str, count: int) -> list[LiveEntry]: ...
