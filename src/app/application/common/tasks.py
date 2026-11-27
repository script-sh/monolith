from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from typing import TYPE_CHECKING, Protocol

from src.app.application.common.ports.task_queue import LeasePolicy

if TYPE_CHECKING:
    from collections.abc import Iterable

    from src.app.application.common.ports.task_queue import Task

DEFAULT_WAITS = (
    timedelta(seconds=10),
    timedelta(minutes=1),
    timedelta(minutes=5),
    timedelta(minutes=30),
)


@dataclass(frozen=True, slots=True)
class TaskPolicy:
    max_attempts: int = 5
    waits: tuple[timedelta, ...] = DEFAULT_WAITS
    lease: timedelta = timedelta(seconds=60)
    concurrency: int | None = None
    fair: bool = False

    def __post_init__(self) -> None:
        if self.max_attempts < 1 or not self.waits:
            raise ValueError("a task policy needs at least one attempt and one wait")

    @property
    def leasing(self) -> LeasePolicy:
        return LeasePolicy(self.max_attempts, self.waits)


class TaskHandler(Protocol):
    async def handle(self, task: Task) -> None: ...


@dataclass(frozen=True, slots=True)
class Registration:
    task: type[Task]
    handler: type[TaskHandler]
    policy: TaskPolicy = field(default_factory=TaskPolicy)

    @property
    def kind(self) -> str:
        return self.task.kind


class DuplicateTaskKindError(Exception):
    pass


class TaskRegistry:
    def __init__(self, registrations: Iterable[Registration]) -> None:
        self._by_kind: dict[str, Registration] = {}
        for registration in registrations:
            if registration.kind in self._by_kind:
                raise DuplicateTaskKindError(registration.kind)
            self._by_kind[registration.kind] = registration

    def __getitem__(self, kind: str) -> Registration:
        return self._by_kind[kind]

    @property
    def kinds(self) -> tuple[str, ...]:
        return tuple(self._by_kind)

    @property
    def registrations(self) -> tuple[Registration, ...]:
        return tuple(self._by_kind.values())

    def leasing(self) -> dict[str, LeasePolicy]:
        return {kind: item.policy.leasing for kind, item in self._by_kind.items()}
