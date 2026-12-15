from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from src.app.application.common.policies.access_policy import Permission, assert_can
from src.app.application.common.ports.event_bus import Signal
from src.app.application.fleet.use_cases import live_machine
from src.app.application.machine_jobs.signing import sign_job
from src.app.application.playbooks.services.pull_throttle import PullThrottle
from src.app.domain.fleet.errors import MachineNotFoundError
from src.app.domain.fleet.machine import Selector
from src.app.domain.machine_jobs.errors import (
    AwaitingApprovalError,
    CheckUnsupportedError,
    ConcurrentDispatchError,
    InvalidFinishError,
    InvalidResultError,
    InvalidTargetError,
    JobLogNotFoundError,
    JobNotFoundError,
    JobNotQueuedError,
    LeaseLostError,
    LogTooLargeError,
    NoMachinesError,
    ResultTooLargeError,
    SigningOffError,
    UnknownMachinesError,
    VersionRejectedError,
)
from src.app.domain.machine_jobs.job import (
    CHECK_SINCE,
    JOB_RETENTION,
    JOB_TTL,
    MAX_ERROR,
    MAX_LOG_BYTES,
    MAX_POLL_WAIT,
    MAX_RESULT_BYTES,
    POLLED_STAMP_EVERY,
    SUPERSEDED,
    Accepted,
    ClaimedJob,
    Finish,
    Job,
    JobKind,
    JobQuery,
    JobState,
    NewJob,
    ReportedStep,
    Requester,
    SkipReason,
    accept_steps,
    outcome_of,
)
from src.app.domain.playbooks.errors.playbook_errors import (
    PlaybookNotFoundError,
    VersionNotCompiledError,
    VersionNotFoundError,
    VersionRevokedError,
)
from src.app.domain.playbooks.repositories.approval_repository import ApprovalState
from src.app.domain.playbooks.value_objects.identifiers import PlaybookId, VersionId
from src.app.domain.users.value_objects.user_id import UserId
from src.app.domain.workspaces.activity import Action

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Mapping, Sequence

    from src.app.application.common.policies.access_policy import Principal
    from src.app.application.common.ports.blob_store import BlobStore
    from src.app.application.common.ports.event_bus import EventBus
    from src.app.application.common.ports.live_samples import LiveSamples
    from src.app.application.common.ports.script_signer import ScriptSigner
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.application.common.signals import CommitSignals
    from src.app.domain.fleet.machine import Machine, MachineRepository
    from src.app.domain.machine_jobs.job import Candidate, JobRepository
    from src.app.domain.playbooks.entities.playbook import Playbook
    from src.app.domain.playbooks.entities.playbook_version import PlaybookVersion
    from src.app.domain.playbooks.repositories.approval_repository import ApprovalRepository
    from src.app.domain.playbooks.repositories.compiled_script_repository import (
        CompiledScriptRepository,
    )
    from src.app.domain.playbooks.repositories.playbook_repository import PlaybookRepository
    from src.app.domain.playbooks.repositories.version_repository import VersionRepository
    from src.app.domain.workspaces.activity import ActivityLog
    from src.app.domain.workspaces.machine_tokens import MachineToken, MachineTokenRepository
    from src.app.domain.workspaces.policy import WorkspacePolicyRepository
    from src.app.domain.workspaces.value_objects import WorkspaceId


class JobPollThrottle(PullThrottle):
    _key = "jobs:poll:machine"
    _message = "Polled too recently; wait before asking for the next job."


def _permission_for(kind: JobKind) -> Permission:
    return Permission.MANAGE if kind in {JobKind.APPLY, JobKind.REBOOT} else Permission.EDIT


@dataclass(frozen=True, slots=True)
class DispatchedJob:
    id: uuid.UUID
    machine_id: uuid.UUID
    machine_name: str


@dataclass(frozen=True, slots=True)
class SkippedMachine:
    machine_id: uuid.UUID
    machine_name: str
    reason: SkipReason


@dataclass(frozen=True, slots=True)
class Dispatched:
    dispatch_id: uuid.UUID
    jobs: list[DispatchedJob]
    skipped: list[SkippedMachine]


@dataclass(frozen=True, slots=True)
class Target:
    machine_ids: frozenset[uuid.UUID] | None
    selector: Selector | None

    @classmethod
    def of(cls, machine_ids: Sequence[uuid.UUID] | None, selector: str | None) -> Target:
        if (machine_ids is None) == (selector is None):
            raise InvalidTargetError
        if machine_ids is not None:
            return cls(frozenset(machine_ids), None)
        return cls(None, Selector.parse(selector))


class DispatchJobs:
    def __init__(
        self,
        versions: VersionRepository,
        compiled: CompiledScriptRepository,
        approvals: ApprovalRepository,
        policies: WorkspacePolicyRepository,
        tokens: MachineTokenRepository,
        jobs: JobRepository,
        activity: ActivityLog,
        unit_of_work: UnitOfWork,
        signals: CommitSignals,
        signer: ScriptSigner,
    ) -> None:
        self._versions = versions
        self._compiled = compiled
        self._approvals = approvals
        self._policies = policies
        self._tokens = tokens
        self._jobs = jobs
        self._activity = activity
        self._unit_of_work = unit_of_work
        self._signals = signals
        self._signer = signer

    @property
    def signs(self) -> bool:
        return self._signer.public_key() is not None

    async def execute(
        self, actor: Principal, version_id: uuid.UUID, kind: JobKind, target: Target
    ) -> Dispatched:
        if not self.signs:
            raise SigningOffError
        found = await self._versions.for_pull(VersionId(version_id))
        if found is None:
            raise VersionNotFoundError
        version, playbook = found
        assert_can(actor, playbook.workspace_id, _permission_for(kind))
        await self.check_runnable(version, playbook, kind)
        dispatched = await self.dispatch(
            Requester(user_id=actor.user_id.value), version, playbook, kind, target
        )
        await self._unit_of_work.commit()
        return dispatched

    async def check_runnable(
        self, version: PlaybookVersion, playbook: Playbook, kind: JobKind
    ) -> None:
        if version.revoked_at is not None:
            raise VersionRevokedError
        approval = await self._approvals.get(version.id)
        if approval is not None:
            if approval.state is ApprovalState.REJECTED:
                raise VersionRejectedError
            four_eyes = (await self._policies.get(playbook.workspace_id)).four_eyes
            if approval.blocks(four_eyes=four_eyes):
                raise AwaitingApprovalError
        compiled = await self._compiled.get(version.id)
        if compiled is None:
            raise VersionNotCompiledError
        if kind is JobKind.CHECK and compiled.compiler_version < CHECK_SINCE:
            raise CheckUnsupportedError

    async def dispatch(
        self,
        requester: Requester,
        version: PlaybookVersion,
        playbook: Playbook,
        kind: JobKind,
        target: Target,
        *,
        supersede: bool = True,
        within: Mapping[str, str] | None = None,
        require_any: bool = True,
        sign: bool = True,
    ) -> Dispatched:
        """`sign=False` leaves the rows unsigned, so no agent can claim them until a worker
        re-checks and signs them (an operator's drift check, which `mcp` dispatches). With
        signing off a signed dispatch is refused before anything is written: its rows could
        never be claimed."""
        if sign and not self.signs:
            raise SigningOffError
        workspace_id = playbook.workspace_id
        candidates = await self._jobs.candidates(
            workspace_id, selector=target.selector, machine_ids=target.machine_ids
        )
        if target.machine_ids is not None:
            unknown = target.machine_ids - {candidate.machine_id for candidate in candidates}
            if unknown:
                raise UnknownMachinesError(sorted(unknown))
        now = datetime.now(UTC)
        tokens: dict[int, MachineToken | None] = {}
        chosen: list[Candidate] = []
        skipped: list[SkippedMachine] = []
        queued = (
            set()
            if supersede
            else await self._jobs.queued_on(
                [candidate.machine_id for candidate in candidates], playbook.id.value, kind
            )
        )
        for candidate in candidates:
            reason = await self.skip_reason(candidate, playbook, tokens, now)
            if reason is None and within is not None and not _carries(candidate.labels, within):
                reason = SkipReason.OUT_OF_SCOPE
            if reason is None and candidate.machine_id in queued:
                reason = SkipReason.ALREADY_QUEUED
            if reason is None:
                chosen.append(candidate)
            else:
                skipped.append(SkippedMachine(candidate.machine_id, candidate.name, reason))
        if not chosen:
            if require_any:
                raise NoMachinesError([(item.machine_name, item.reason.value) for item in skipped])
            return Dispatched(uuid.uuid7(), [], skipped)
        dispatch_id = uuid.uuid7()
        expires_at = await self._jobs.now() + JOB_TTL
        new_jobs = []
        for candidate in chosen:
            job_id = uuid.uuid7()
            new_jobs.append(
                NewJob(
                    id=job_id,
                    workspace_id=workspace_id,
                    machine_id=candidate.machine_id,
                    playbook_id=playbook.id.value,
                    version_id=version.id.value,
                    dispatch_id=dispatch_id,
                    kind=kind,
                    requested_by_user_id=requester.user_id,
                    expires_at=expires_at,
                    requested_by_operator_id=requester.operator_id,
                    change_request_id=requester.change_request_id,
                    signature=sign_job(
                        self._signer,
                        job_id=job_id,
                        machine_id=candidate.machine_id,
                        kind=kind,
                        version_id=version.id.value,
                        expires_at=expires_at,
                    )
                    if sign
                    else None,
                )
            )
        try:
            replaced = await self._jobs.dispatch(new_jobs)
        except ConcurrentDispatchError:
            replaced = await self._jobs.dispatch(new_jobs)
        actor = None if requester.user_id is None else UserId(requester.user_id)
        details = _attribution(requester)
        await self._record(
            actor, details, workspace_id, version, kind, dispatch_id, new_jobs, skipped
        )
        for job_id in replaced:
            await self._activity.record(
                workspace_id,
                actor,
                Action.JOBS_CANCELLED,
                {"job_id": str(job_id), "reason": SUPERSEDED, **details},
                now,
            )
        for job in new_jobs:
            if job.signature is not None:
                self._signals.after_commit(Signal.JOBS, str(job.machine_id))
        return Dispatched(
            dispatch_id,
            [
                DispatchedJob(job.id, c.machine_id, c.name)
                for job, c in zip(new_jobs, chosen, strict=True)
            ],
            skipped,
        )

    async def skip_reason(
        self,
        candidate: Candidate,
        playbook: Playbook,
        tokens: dict[int, MachineToken | None],
        now: datetime,
    ) -> SkipReason | None:
        if candidate.revoked or candidate.token_id is None:
            return SkipReason.REVOKED
        if candidate.token_id not in tokens:
            tokens[candidate.token_id] = await self._tokens.get(candidate.token_id)
        token = tokens[candidate.token_id]
        if token is None or not token.is_live(now):
            return SkipReason.REVOKED
        if not token.opens(playbook.workspace_id, playbook.id, now):
            return SkipReason.OUT_OF_SCOPE
        if not candidate.polled:
            return SkipReason.NO_JOB_CHANNEL
        return None

    async def _record(
        self,
        actor: UserId | None,
        details: dict[str, str],
        workspace_id: WorkspaceId,
        version: PlaybookVersion,
        kind: JobKind,
        dispatch_id: uuid.UUID,
        jobs: list[NewJob],
        skipped: list[SkippedMachine],
    ) -> None:
        await self._activity.record(
            workspace_id,
            actor,
            Action.JOBS_DISPATCHED,
            {
                **details,
                "version_id": str(version.id.value),
                "kind": kind.value,
                "dispatch_id": str(dispatch_id),
                "jobs": len(jobs),
                "skipped": [
                    {"machine_id": str(item.machine_id), "reason": item.reason.value}
                    for item in skipped
                ],
            },
            datetime.now(UTC),
        )


def _carries(labels: Mapping[str, str], selector: Mapping[str, str]) -> bool:
    return all(labels.get(key) == value for key, value in selector.items())


def _attribution(requester: Requester) -> dict[str, str]:
    details: dict[str, str] = {}
    if requester.operator_id is not None:
        details["operator_id"] = str(requester.operator_id)
    if requester.change_request_id is not None:
        details["change_request_id"] = str(requester.change_request_id)
    return details


@dataclass(frozen=True, slots=True)
class Polled:
    job: ClaimedJob | None
    live_until: datetime | None


class NextJob:
    def __init__(
        self,
        machines: MachineRepository,
        tokens: MachineTokenRepository,
        jobs: JobRepository,
        throttle: JobPollThrottle,
        bus: EventBus,
        unit_of_work: UnitOfWork,
        samples: LiveSamples | None = None,
    ) -> None:
        self._samples = samples
        self._machines = machines
        self._tokens = tokens
        self._jobs = jobs
        self._throttle = throttle
        self._bus = bus
        self._unit_of_work = unit_of_work

    async def execute(
        self, bearer: str | None, wait: int, gone: Callable[[], Awaitable[bool]] | None = None
    ) -> ClaimedJob | None:
        return (await self.poll(bearer, wait, gone)).job

    async def poll(
        self, bearer: str | None, wait: int, gone: Callable[[], Awaitable[bool]] | None = None
    ) -> Polled:
        """`gone` tells whether the agent hung up while it waited: a job claimed for a closed
        connection would be leased to nobody and sit until the lease lapsed. An empty answer
        still tells the agent whether a page wants live metrics (`live_until`)."""
        machine = await live_machine(self._machines, self._tokens, bearer)
        await self._throttle.check(client_ip=str(machine.id))
        await self._jobs.stamp_polled(machine.id, POLLED_STAMP_EVERY)
        claimed = await self._attempt(machine)
        if claimed is not None:
            return Polled(claimed, None)
        if wait > 0:
            await self._bus.wait([Signal.JOBS], min(wait, MAX_POLL_WAIT), key=str(machine.id))
            if gone is not None and await gone():
                return Polled(None, None)
            machine = await live_machine(self._machines, self._tokens, bearer)
            claimed = await self._attempt(machine)
        live_until = None
        if claimed is None and self._samples is not None:
            live_until = await self._samples.until(machine.id, datetime.now(UTC))
        return Polled(claimed, live_until)

    async def _attempt(self, machine: Machine) -> ClaimedJob | None:
        claimed = await self._jobs.claim(machine.id, machine.agent_capabilities)
        await self._unit_of_work.commit()
        return claimed


class _AgentJobs:
    def __init__(
        self,
        machines: MachineRepository,
        tokens: MachineTokenRepository,
        jobs: JobRepository,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._machines = machines
        self._tokens = tokens
        self._jobs = jobs
        self._unit_of_work = unit_of_work

    async def _running(self, bearer: str | None, job_id: uuid.UUID, lease: uuid.UUID) -> Job:
        machine = await live_machine(self._machines, self._tokens, bearer)
        job = await self._jobs.get(job_id)
        if job is None or job.machine_id != machine.id:
            raise JobNotFoundError
        if job.state is not JobState.RUNNING or job.lease_token != lease:
            raise LeaseLostError
        return job

    @staticmethod
    def _accept(job: Job, arriving: Sequence[ReportedStep]) -> Accepted:
        return accept_steps(job.kind, job.step_count, job.steps or (), arriving)


class ReportProgress(_AgentJobs):
    async def execute(
        self,
        bearer: str | None,
        job_id: uuid.UUID,
        lease: uuid.UUID,
        steps: Sequence[ReportedStep],
    ) -> None:
        job = await self._running(bearer, job_id, lease)
        accepted = self._accept(job, steps)
        if not await self._jobs.record_steps(job_id, lease, accepted):
            raise LeaseLostError
        await self._unit_of_work.commit()


class FinishJob(_AgentJobs):
    def __init__(
        self,
        machines: MachineRepository,
        tokens: MachineTokenRepository,
        jobs: JobRepository,
        unit_of_work: UnitOfWork,
        blobs: BlobStore,
    ) -> None:
        super().__init__(machines, tokens, jobs, unit_of_work)
        self._blobs = blobs

    async def execute(
        self,
        bearer: str | None,
        job_id: uuid.UUID,
        lease: uuid.UUID,
        *,
        exit_code: int | None,
        error: str | None,
        steps: Sequence[ReportedStep],
        log: str | None,
        rebooting: bool = False,
        result: dict[str, Any] | None = None,
    ) -> None:
        if (exit_code is None) == (error is None):
            raise InvalidFinishError
        data = None if log is None else log.encode()
        if data is not None and len(data) > MAX_LOG_BYTES:
            raise LogTooLargeError(MAX_LOG_BYTES)
        encoded = None if result is None else _encode_result(result)
        job = await self._running(bearer, job_id, lease)
        _check_extras(job.kind, exit_code, rebooting=rebooting, result=result)
        accepted = self._accept(job, steps)
        log_hash = None if not data else await self._blobs.put(data)
        if rebooting:
            assert exit_code is not None
            if not await self._jobs.await_reboot(job_id, lease, exit_code, log_hash):
                raise LeaseLostError
            await self._unit_of_work.commit()
            return
        result_hash = None if encoded is None else await self._blobs.put(encoded)
        finished = await self._jobs.finish(
            job_id,
            lease,
            Finish(
                exit_code=exit_code,
                error=None if error is None else error[:MAX_ERROR],
                outcome=outcome_of(job.kind, exit_code),
                steps=accepted,
                log_hash=log_hash,
                result_hash=result_hash,
            ),
        )
        if not finished:
            raise LeaseLostError
        await self._unit_of_work.commit()


def _encode_result(result: dict[str, Any]) -> bytes:
    encoded = json.dumps(result, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    if len(encoded) > MAX_RESULT_BYTES:
        raise ResultTooLargeError(MAX_RESULT_BYTES)
    return encoded


def _check_extras(
    kind: JobKind, exit_code: int | None, *, rebooting: bool, result: dict[str, Any] | None
) -> None:
    if rebooting and (kind is not JobKind.REBOOT or exit_code != 0):
        raise InvalidFinishError
    if result is not None and kind is not JobKind.INSPECT:
        raise InvalidResultError("Only an inspection carries a result.")


class ReadJobs:
    def __init__(
        self,
        jobs: JobRepository,
        playbooks: PlaybookRepository,
        machines: MachineRepository,
        blobs: BlobStore,
    ) -> None:
        self._jobs = jobs
        self._playbooks = playbooks
        self._machines = machines
        self._blobs = blobs

    async def for_playbook(
        self,
        actor: Principal,
        playbook_id: uuid.UUID,
        *,
        dispatch_id: uuid.UUID | None,
        machine_id: uuid.UUID | None,
        limit: int,
        offset: int,
    ) -> tuple[list[Job], int]:
        playbook = await self._playbooks.get(PlaybookId(playbook_id))
        if playbook is None:
            raise PlaybookNotFoundError
        assert_can(actor, playbook.workspace_id, Permission.VIEW)
        return await self._jobs.page(
            JobQuery(
                workspace_id=playbook.workspace_id,
                playbook_id=playbook_id,
                machine_id=machine_id,
                dispatch_id=dispatch_id,
                limit=limit,
                offset=offset,
            )
        )

    async def for_machine(
        self, actor: Principal, machine_id: uuid.UUID, *, limit: int, offset: int
    ) -> tuple[list[Job], int]:
        found = await self._machines.get(machine_id)
        if found is None:
            raise MachineNotFoundError
        workspace_id = found.machine.workspace_id
        assert_can(actor, workspace_id, Permission.VIEW)
        return await self._jobs.page(
            JobQuery(workspace_id=workspace_id, machine_id=machine_id, limit=limit, offset=offset)
        )

    async def get(self, actor: Principal, job_id: uuid.UUID) -> Job:
        job = await self._jobs.get(job_id)
        if job is None:
            raise JobNotFoundError
        assert_can(actor, job.workspace_id, Permission.VIEW)
        return job

    async def has_log(self, job: Job) -> bool:
        return job.log_hash is not None and await self._blobs.get(job.log_hash) is not None

    async def log(self, actor: Principal, job_id: uuid.UUID) -> str:
        job = await self.get(actor, job_id)
        assert_can(actor, job.workspace_id, Permission.MANAGE)
        data = None if job.log_hash is None else await self._blobs.get(job.log_hash)
        if data is None:
            raise JobLogNotFoundError
        return data.decode(errors="replace")


class CancelJob:
    def __init__(
        self, jobs: JobRepository, activity: ActivityLog, unit_of_work: UnitOfWork
    ) -> None:
        self._jobs = jobs
        self._activity = activity
        self._unit_of_work = unit_of_work

    async def execute(self, actor: Principal, job_id: uuid.UUID) -> None:
        job = await self._jobs.get(job_id)
        if job is None:
            raise JobNotFoundError
        assert_can(actor, job.workspace_id, _permission_for(job.kind))
        if not await self._jobs.cancel(job_id, None):
            raise JobNotQueuedError
        await self._activity.record(
            job.workspace_id,
            actor.user_id,
            Action.JOBS_CANCELLED,
            {"job_id": str(job_id), "reason": "cancelled"},
            datetime.now(UTC),
        )
        await self._unit_of_work.commit()


class ReapJobs:
    def __init__(
        self, jobs: JobRepository, unit_of_work: UnitOfWork, signals: CommitSignals
    ) -> None:
        self._jobs = jobs
        self._unit_of_work = unit_of_work
        self._signals = signals

    async def execute(self) -> int:
        reaped = await self._jobs.reap()
        for machine_id in reaped.requeued:
            self._signals.after_commit(Signal.JOBS, str(machine_id))
        await self._unit_of_work.commit()
        return reaped.expired + len(reaped.requeued) + reaped.failed + reaped.rebooted


class PruneJobs:
    def __init__(self, jobs: JobRepository, unit_of_work: UnitOfWork) -> None:
        self._jobs = jobs
        self._unit_of_work = unit_of_work

    async def execute(self, *, batch: int = 1000) -> int:
        cutoff = datetime.now(UTC) - JOB_RETENTION
        deleted = 0
        while True:
            count = await self._jobs.delete_before(cutoff, batch)
            await self._unit_of_work.commit()
            deleted += count
            if count < batch:
                return deleted
