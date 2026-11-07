"""The pull audit, read back per identity (`MACHINES_SPEC.md` M11, M16, M17)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from datetime import datetime

    from src.app.domain.playbooks.value_objects.identifiers import PlaybookId, VersionId
    from src.app.domain.playbooks.value_objects.origin import Origin, OriginKind
    from src.app.domain.playbooks.value_objects.run_report import RunStatus

AUDIT_RETENTION: Final = timedelta(days=90)
MAX_MACHINES: Final = 200
MAX_TIMELINE: Final = 200


@dataclass(frozen=True, slots=True)
class PullEvent:
    playbook_id: PlaybookId
    version_id: VersionId
    origin: Origin
    user_agent: str | None
    cached: bool
    at: datetime


@dataclass(frozen=True, slots=True)
class LastPull:
    at: datetime
    version_id: VersionId
    version_number: int


@dataclass(frozen=True, slots=True)
class LastRun:
    at: datetime
    version_number: int
    status: RunStatus
    step: int
    total: int
    exit_code: int
    os: str | None
    drifted: tuple[int, ...] = ()


@dataclass(frozen=True, slots=True)
class Machine:
    """One identity. The labels are read when asked, so a purged user or a deleted token shows
    none rather than a name that should no longer exist."""

    key: str
    kind: OriginKind
    address: str | None
    username: str | None
    token_name: str | None
    pulls: int
    last_pull: LastPull | None
    last_run: LastRun | None

    @property
    def last_seen_at(self) -> datetime:
        seen = [event.at for event in (self.last_pull, self.last_run) if event is not None]
        return max(seen)


@dataclass(frozen=True, slots=True)
class TimelineEntry:
    type: str
    at: datetime
    version_id: VersionId
    version_number: int
    address: str | None
    cached: bool | None = None
    user_agent: str | None = None
    status: RunStatus | None = None
    step: int | None = None
    total: int | None = None
    exit_code: int | None = None
    seconds: int | None = None
    os: str | None = None
    drifted: tuple[int, ...] = ()


class MachineActivityRepository(ABC):
    @abstractmethod
    async def machines(
        self, playbook_id: PlaybookId, since: datetime, *, hosts_only: bool = False
    ) -> list[Machine]:
        """Every identity with a pull or a report since `since`, most recently seen first, at
        most `MAX_MACHINES`."""

    @abstractmethod
    async def timeline(
        self, playbook_id: PlaybookId, key: str, since: datetime
    ) -> list[TimelineEntry]:
        """Pulls and reports of one identity, newest first, at most `MAX_TIMELINE`."""

    @abstractmethod
    async def delete_pulls_before(self, cutoff: datetime, limit: int) -> int: ...
