"""Signing an operator's drift check in the worker (SIGNING_V2 V3, A-r3-2).

`mcp` holds no signing key, so it inserts the rows unsigned and enqueues `SignChecksTask`. Nothing
in the task is trusted beyond the ids: the operator, its bounds, the version and the machines are
read again, put through `DriftChecks.authorize` - the very checks the request met - and through the
dispatch's own token-scope rule, and only then is each row signed. A row that fails is cancelled.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final

from src.app.application.capabilities.pipeline import background_session, principal
from src.app.application.common.ports.event_bus import Signal
from src.app.application.common.ports.task_queue import PermanentTaskError
from src.app.application.common.tasks import Registration, TaskPolicy
from src.app.application.machine_jobs.signing import sign_job
from src.app.application.machine_jobs.tasks import SignChecksTask
from src.app.domain.machine_jobs.job import JobKind, JobState
from src.app.domain.operators.errors import OperatorRefusedError
from src.app.domain.operators.operator import KeyHolder
from src.app.domain.workspaces.activity import Action

if TYPE_CHECKING:
    import uuid

    from src.app.application.change_requests.use_cases import DriftChecks
    from src.app.application.common.ports.assistant_sessions import AssistantSessions
    from src.app.application.common.ports.script_signer import ScriptSigner
    from src.app.application.common.ports.task_queue import Task
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.application.common.signals import CommitSignals
    from src.app.application.machine_jobs.use_cases import DispatchJobs
    from src.app.domain.machine_jobs.job import Job, JobRepository
    from src.app.domain.operators.operator import OperatorRepository
    from src.app.domain.workspaces.activity import ActivityLog
    from src.app.domain.workspaces.machine_tokens import MachineToken

NOT_A_CHECK: Final = "not an operator check"
OPERATOR_GONE: Final = "operator revoked"
SIGNING_OFF: Final = "refused: signing_off"


class SignOperatorChecks:
    def __init__(
        self,
        jobs: JobRepository,
        operators: OperatorRepository,
        sessions: AssistantSessions,
        checks: DriftChecks,
        dispatch: DispatchJobs,
        signer: ScriptSigner,
        activity: ActivityLog,
        signals: CommitSignals,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._jobs = jobs
        self._operators = operators
        self._sessions = sessions
        self._checks = checks
        self._dispatch = dispatch
        self._signer = signer
        self._activity = activity
        self._signals = signals
        self._unit_of_work = unit_of_work

    async def execute(self, task: SignChecksTask) -> None:
        waiting = [
            job
            for job in await self._jobs.many(task.job_ids)
            if job.state is JobState.QUEUED and job.signature is None
        ]
        if self._signer.public_key() is None:
            for job in waiting:
                await self._cancel(job, SIGNING_OFF)
            await self._unit_of_work.commit()
            return
        groups: dict[tuple[uuid.UUID, uuid.UUID], list[Job]] = defaultdict(list)
        for job in waiting:
            if (
                job.kind is not JobKind.CHECK
                or job.requested_by_operator_id is None
                or job.version_id is None
            ):
                await self._cancel(job, NOT_A_CHECK)
            else:
                groups[job.requested_by_operator_id, job.version_id].append(job)
        for (operator_id, version_id), rows in groups.items():
            await self._settle(task, operator_id, version_id, rows)
        await self._unit_of_work.commit()

    async def _settle(
        self, task: SignChecksTask, operator_id: uuid.UUID, version_id: uuid.UUID, rows: list[Job]
    ) -> None:
        operator = await self._operators.get(operator_id)
        if operator is None:
            for job in rows:
                await self._cancel(job, OPERATOR_GONE)
            return
        session = await background_session(self._sessions, operator, task.session_id)
        caller = principal(KeyHolder(task.key_id, False, operator), session)
        try:
            authorized = await self._checks.authorize(
                caller, version_id, sorted({job.machine_id for job in rows}), None
            )
        except OperatorRefusedError as refused:
            for job in rows:
                await self._cancel(job, f"refused: {refused.code}")
            return
        machines = {machine.machine_id: machine for machine in authorized.machines}
        tokens: dict[int, MachineToken | None] = {}
        now = datetime.now(UTC)
        for job in rows:
            reason = await self._dispatch.skip_reason(
                machines[job.machine_id], authorized.playbook, tokens, now
            )
            if reason is not None:
                await self._cancel(job, f"refused: {reason.value}")
                continue
            signature = sign_job(
                self._signer,
                job_id=job.id,
                machine_id=job.machine_id,
                kind=job.kind,
                version_id=job.version_id,
                expires_at=job.expires_at,
            )
            if signature is not None and await self._jobs.sign(job.id, signature):
                self._signals.after_commit(Signal.JOBS, str(job.machine_id))

    async def _cancel(self, job: Job, reason: str) -> None:
        if not await self._jobs.cancel(job.id, reason):
            return
        details = {"job_id": str(job.id), "reason": reason}
        if job.requested_by_operator_id is not None:
            details["operator_id"] = str(job.requested_by_operator_id)
        await self._activity.record(
            job.workspace_id, None, Action.JOBS_CANCELLED, details, datetime.now(UTC)
        )


class SignChecksHandler:
    def __init__(self, sign: SignOperatorChecks) -> None:
        self._sign = sign

    async def handle(self, task: Task) -> None:
        if not isinstance(task, SignChecksTask):
            raise PermanentTaskError(task.kind)
        await self._sign.execute(task)


SIGN_CHECKS: Final = Registration(SignChecksTask, SignChecksHandler, TaskPolicy())
