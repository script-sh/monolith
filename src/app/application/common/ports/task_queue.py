from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar

from pydantic import BaseModel, ConfigDict

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import datetime, timedelta
    from uuid import UUID

    from src.app.domain.workspaces.value_objects import WorkspaceId


class Task(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")

    kind: ClassVar[str]


class PermanentTaskError(Exception):
    pass


class TaskQueue(ABC):
    @abstractmethod
    async def enqueue(
        self,
        task: Task,
        *,
        dedupe_key: str | None = None,
        run_at: datetime | None = None,
        workspace_id: WorkspaceId | None = None,
    ) -> None: ...


@dataclass(frozen=True, slots=True)
class ClaimedTask:
    id: UUID
    kind: str
    payload: dict[str, Any]
    attempts: int
    token: UUID


@dataclass(frozen=True, slots=True)
class DeadTask:
    id: UUID
    kind: str
    attempts: int
    last_error: str | None
    finished_at: datetime | None


@dataclass(frozen=True, slots=True)
class LeasePolicy:
    max_attempts: int
    waits: tuple[timedelta, ...]

    def wait_after(self, attempts: int) -> timedelta | None:
        if attempts >= self.max_attempts:
            return None
        return self.waits[min(attempts, len(self.waits)) - 1]


class TaskStore(ABC):
    @abstractmethod
    async def claim(
        self, kind: str, limit: int, lease: timedelta, *, fair: bool = False
    ) -> Sequence[ClaimedTask]:
        """`fair` takes the workspaces in turns - each one's oldest due task before anybody's
        second - so one workspace's flood cannot hold everyone else's work back (AV-6)."""

    @abstractmethod
    async def extend(self, task: ClaimedTask, lease: timedelta) -> bool: ...

    @abstractmethod
    async def finish(self, task: ClaimedTask) -> bool: ...

    @abstractmethod
    async def fail(self, task: ClaimedTask, error: str, retry_in: timedelta | None) -> bool: ...

    @abstractmethod
    async def release(self, task: ClaimedTask) -> bool: ...

    @abstractmethod
    async def reap(self, policy_of: dict[str, LeasePolicy], default: LeasePolicy) -> int: ...

    @abstractmethod
    async def prune(self, done_for: timedelta, dead_for: timedelta) -> int: ...

    @abstractmethod
    async def dead(self, limit: int) -> Sequence[DeadTask]: ...

    @abstractmethod
    async def retry(self, task_id: UUID) -> bool: ...
