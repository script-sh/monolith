from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    import uuid
    from collections.abc import Collection, Iterable, Mapping, Sequence
    from datetime import datetime

    from src.app.domain.fleet.machine import Selector
    from src.app.domain.workspaces.value_objects import WorkspaceId

JOB_TTL: Final = timedelta(hours=1)
LEASE: Final = timedelta(minutes=2)
MAX_ATTEMPTS: Final = 2
MAX_DISPATCH: Final = 500
MAX_LOG_BYTES: Final = 256 * 1024
MAX_ERROR: Final = 500
MAX_POLL_WAIT: Final = 30
POLL_EVERY_SECONDS: Final = 5
POLLED_STAMP_EVERY: Final = timedelta(minutes=10)
JOB_RETENTION: Final = timedelta(days=90)
STEPS_SCHEMA: Final = 1
STATUS_LINES_SINCE: Final = 9
CHECK_SINCE: Final = 6
MAX_RESULT_BYTES: Final = 256 * 1024
MAX_PARAMS_BYTES: Final = 4096
REBOOT_WAIT: Final = timedelta(minutes=10)
RESULT_RETENTION: Final = timedelta(hours=24)

SUPERSEDED: Final = "superseded"
MACHINE_REVOKED: Final = "machine revoked"
STOPPED_REPORTING: Final = "the machine stopped reporting"
NOT_COMING_BACK: Final = "the machine did not come back"


class JobKind(StrEnum):
    APPLY = "apply"
    CHECK = "check"
    INSPECT = "inspect"
    REBOOT = "reboot"

    @property
    def needs_version(self) -> bool:
        return self in {JobKind.APPLY, JobKind.CHECK}


class JobState(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    AWAITING_REBOOT = "awaiting_reboot"
    FINISHED = "finished"
    CANCELLED = "cancelled"
    EXPIRED = "expired"


class Outcome(StrEnum):
    OK = "ok"
    FAILED = "failed"
    CLEAN = "clean"
    DRIFT = "drift"


class StepStatus(StrEnum):
    OK = "ok"
    CHANGED = "changed"
    RAN = "ran"
    DRIFT = "drift"
    UNCHECKED = "unchecked"
    FAILED = "failed"


class SkipReason(StrEnum):
    REVOKED = "revoked"
    OUT_OF_SCOPE = "out_of_scope"
    NO_JOB_CHANNEL = "no_job_channel"
    ALREADY_QUEUED = "already_queued"
    AGENT_TOO_OLD = "agent_too_old"


_ONLY_IN: Final = {
    StepStatus.CHANGED: JobKind.APPLY,
    StepStatus.RAN: JobKind.APPLY,
    StepStatus.DRIFT: JobKind.CHECK,
    StepStatus.UNCHECKED: JobKind.CHECK,
}


def outcome_of(kind: JobKind, exit_code: int | None) -> Outcome:
    if exit_code is None:
        return Outcome.FAILED
    if kind is not JobKind.CHECK:
        return Outcome.OK if exit_code == 0 else Outcome.FAILED
    if exit_code == 0:
        return Outcome.CLEAN
    return Outcome.DRIFT if exit_code == 3 else Outcome.FAILED


@dataclass(frozen=True, slots=True)
class StepResult:
    index: int
    status: StepStatus
    seconds: int


@dataclass(frozen=True, slots=True)
class ReportedStep:
    index: int
    status: str
    seconds: int


@dataclass(frozen=True, slots=True)
class Accepted:
    steps: tuple[StepResult, ...]
    rejected: int


def accept_steps(
    kind: JobKind, total: int, reported: Iterable[StepResult], arriving: Sequence[ReportedStep]
) -> Accepted:
    kept = list(reported)
    seen = {step.index for step in kept}
    rejected = 0
    for item in arriving:
        status = StepStatus(item.status) if item.status in StepStatus else None
        allowed = status is not None and _ONLY_IN.get(status, kind) is kind
        if status is None or not allowed or not 1 <= item.index <= total or item.index in seen:
            rejected += 1
            continue
        seen.add(item.index)
        kept.append(StepResult(item.index, status, max(item.seconds, 0)))
    return Accepted(tuple(sorted(kept, key=lambda step: step.index)), rejected)


@dataclass(frozen=True, slots=True)
class Candidate:
    machine_id: uuid.UUID
    name: str
    revoked: bool
    token_id: int | None
    polled: bool
    labels: dict[str, str] = field(default_factory=dict)
    capabilities: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Requester:
    user_id: int | None = None
    operator_id: uuid.UUID | None = None
    change_request_id: uuid.UUID | None = None


@dataclass(frozen=True, slots=True)
class NewJob:
    id: uuid.UUID
    workspace_id: WorkspaceId
    machine_id: uuid.UUID
    playbook_id: uuid.UUID | None
    version_id: uuid.UUID | None
    dispatch_id: uuid.UUID
    kind: JobKind
    requested_by_user_id: int | None
    expires_at: datetime
    requested_by_operator_id: uuid.UUID | None = None
    change_request_id: uuid.UUID | None = None
    signature: str | None = field(default=None, repr=False)
    params: str = "{}"


@dataclass(frozen=True, slots=True)
class ClaimedJob:
    id: uuid.UUID
    kind: JobKind
    version_id: uuid.UUID | None
    playbook_id: uuid.UUID | None
    lease: uuid.UUID
    signature: str = field(repr=False)
    params: str = "{}"


@dataclass(frozen=True, slots=True)
class Job:
    id: uuid.UUID
    workspace_id: WorkspaceId
    dispatch_id: uuid.UUID
    machine_id: uuid.UUID
    machine_name: str
    playbook_id: uuid.UUID | None
    version_id: uuid.UUID | None
    version_number: int | None
    kind: JobKind
    state: JobState
    outcome: Outcome | None
    error: str | None
    attempt: int
    exit_code: int | None
    created_at: datetime
    expires_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    requested_by_user_id: int | None
    requested_by_username: str | None
    steps: tuple[StepResult, ...] | None
    steps_rejected: int
    compiler_version: int | None
    step_count: int
    log_hash: str | None
    requested_by_operator_id: uuid.UUID | None = None
    requested_by_operator_name: str | None = None
    change_request_id: uuid.UUID | None = None
    lease_token: uuid.UUID | None = field(default=None, repr=False)
    signature: str | None = field(default=None, repr=False)
    params: str = "{}"
    result_hash: str | None = None

    @property
    def steps_reported(self) -> bool:
        return self.compiler_version is not None and self.compiler_version >= STATUS_LINES_SINCE


@dataclass(frozen=True, slots=True)
class JobQuery:
    workspace_id: WorkspaceId
    playbook_id: uuid.UUID | None = None
    machine_id: uuid.UUID | None = None
    dispatch_id: uuid.UUID | None = None
    kind: JobKind | None = None
    within_labels: Mapping[str, str] | None = None
    playbook_ids: frozenset[uuid.UUID] | None = None
    versioned_only: bool = False
    limit: int = 50
    offset: int = 0


@dataclass(frozen=True, slots=True)
class Finish:
    exit_code: int | None
    error: str | None
    outcome: Outcome
    steps: Accepted
    log_hash: str | None
    result_hash: str | None = None


@dataclass(frozen=True, slots=True)
class Reaped:
    expired: int = 0
    requeued: tuple[uuid.UUID, ...] = ()
    failed: int = 0
    rebooted: int = 0


@dataclass(frozen=True, slots=True)
class FinishedInspection:
    machine_id: uuid.UUID
    result_hash: str
    finished_at: datetime


class JobRepository(ABC):
    @abstractmethod
    async def latest_inspections(
        self, workspace_id: WorkspaceId, inspection: str
    ) -> list[FinishedInspection]:
        """The newest successful run of `inspection` on each machine whose result is still kept."""

    @abstractmethod
    async def candidates(
        self,
        workspace_id: WorkspaceId,
        *,
        selector: Selector | None,
        machine_ids: frozenset[uuid.UUID] | None,
    ) -> list[Candidate]: ...

    @abstractmethod
    async def dispatch(self, jobs: Sequence[NewJob]) -> list[uuid.UUID]: ...

    @abstractmethod
    async def queued_on(
        self, machine_ids: Sequence[uuid.UUID], playbook_id: uuid.UUID, kind: JobKind
    ) -> set[uuid.UUID]: ...

    @abstractmethod
    async def now(self) -> datetime:
        """The database clock: the transaction's own `now()`, constant within it."""

    @abstractmethod
    async def claim(
        self, machine_id: uuid.UUID, capabilities: Collection[str]
    ) -> ClaimedJob | None:
        """Never an unsigned row, and never a kind the machine's agent has not advertised."""

    @abstractmethod
    async def many(self, job_ids: Sequence[uuid.UUID]) -> list[Job]: ...

    @abstractmethod
    async def sign(self, job_id: uuid.UUID, signature: str) -> bool:
        """Conditional on the row still being queued and unsigned."""

    @abstractmethod
    async def stamp_polled(self, machine_id: uuid.UUID, older_than: timedelta) -> None: ...

    @abstractmethod
    async def get(self, job_id: uuid.UUID) -> Job | None: ...

    @abstractmethod
    async def page(self, query: JobQuery) -> tuple[list[Job], int]: ...

    @abstractmethod
    async def await_reboot(
        self, job_id: uuid.UUID, lease: uuid.UUID, exit_code: int, log_hash: str | None
    ) -> bool:
        """Conditional on the lease; the outcome stays NULL until the reaper sees the new boot."""

    @abstractmethod
    async def record_steps(self, job_id: uuid.UUID, lease: uuid.UUID, steps: Accepted) -> bool: ...

    @abstractmethod
    async def finish(self, job_id: uuid.UUID, lease: uuid.UUID, finish: Finish) -> bool: ...

    @abstractmethod
    async def cancel(self, job_id: uuid.UUID, error: str | None) -> bool: ...

    @abstractmethod
    async def close_for_machines(self, machine_ids: Sequence[uuid.UUID]) -> list[uuid.UUID]: ...

    @abstractmethod
    async def machines_of_token(self, token_id: int) -> list[uuid.UUID]: ...

    @abstractmethod
    async def cancel_operator_jobs(
        self,
        *,
        workspace_id: WorkspaceId | None = None,
        operator_id: uuid.UUID | None = None,
        error: str,
    ) -> list[uuid.UUID]: ...

    @abstractmethod
    async def count_operator_checks(self, operator_id: uuid.UUID) -> int: ...

    @abstractmethod
    async def reap(self) -> Reaped: ...

    @abstractmethod
    async def delete_before(self, cutoff: datetime, limit: int) -> int: ...
