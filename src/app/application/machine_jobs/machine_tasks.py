"""Jobs that run no version: an inspection, a reboot (`MACHINE_INSIGHT_PLAN` 2.2).

The row carries its params as the exact string whose hash the signature binds, so the agent can
verify it before it parses anything. What an inspection's params mean is the inspection's own
business and is validated where the inspection is defined; here they are only bounded.
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Final

from src.app.application.common.policies.access_policy import Permission, assert_can
from src.app.application.common.ports.event_bus import Signal
from src.app.application.machine_jobs.signing import sign_job
from src.app.application.machine_jobs.use_cases import (
    Dispatched,
    DispatchedJob,
    SkippedMachine,
    Target,
)
from src.app.domain.machine_jobs.errors import (
    AgentTooOldError,
    InvalidJobParamsError,
    NoMachinesError,
    SigningOffError,
    UnknownMachinesError,
)
from src.app.domain.machine_jobs.job import (
    JOB_TTL,
    MAX_PARAMS_BYTES,
    Candidate,
    JobKind,
    NewJob,
    SkipReason,
)
from src.app.domain.workspaces.activity import Action

if TYPE_CHECKING:
    from src.app.application.common.policies.access_policy import Principal
    from src.app.application.common.ports.script_signer import ScriptSigner
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.application.common.signals import CommitSignals
    from src.app.domain.machine_jobs.job import JobRepository
    from src.app.domain.workspaces.activity import ActivityLog
    from src.app.domain.workspaces.machine_tokens import MachineToken, MachineTokenRepository
    from src.app.domain.workspaces.value_objects import WorkspaceId

VERSIONLESS: Final = (JobKind.INSPECT, JobKind.REBOOT)
_INSPECTION: Final = re.compile(r"^[a-z][a-z_]{0,39}$")


def canonical_params(kind: JobKind, params: dict[str, Any]) -> str:
    if kind not in VERSIONLESS:
        raise InvalidJobParamsError("Only an inspection or a reboot has no version.")
    if kind is JobKind.REBOOT and params:
        raise InvalidJobParamsError("A reboot takes no params.")
    if kind is JobKind.INSPECT:
        named = params.get("inspection")
        if not isinstance(named, str) or not _INSPECTION.match(named):
            raise InvalidJobParamsError('An inspection names itself: {"inspection": "..."}.')
    text = json.dumps(params, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    if len(text.encode()) > MAX_PARAMS_BYTES:
        raise InvalidJobParamsError(f"Params are at most {MAX_PARAMS_BYTES} bytes.")
    return text


def _permission(kind: JobKind) -> Permission:
    return Permission.MANAGE if kind is JobKind.REBOOT else Permission.EDIT


class DispatchMachineTask:
    def __init__(
        self,
        tokens: MachineTokenRepository,
        jobs: JobRepository,
        activity: ActivityLog,
        unit_of_work: UnitOfWork,
        signals: CommitSignals,
        signer: ScriptSigner,
    ) -> None:
        self._tokens = tokens
        self._jobs = jobs
        self._activity = activity
        self._unit_of_work = unit_of_work
        self._signals = signals
        self._signer = signer

    async def execute(
        self,
        actor: Principal,
        workspace_id: WorkspaceId,
        kind: JobKind,
        params: dict[str, Any],
        target: Target,
    ) -> Dispatched:
        assert_can(actor, workspace_id, _permission(kind))
        encoded = canonical_params(kind, params)
        if self._signer.public_key() is None:
            raise SigningOffError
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
        for candidate in candidates:
            reason = await self._skip_reason(candidate, kind, tokens, now)
            if reason is None:
                chosen.append(candidate)
            else:
                skipped.append(SkippedMachine(candidate.machine_id, candidate.name, reason))
        if not chosen:
            if skipped and all(item.reason is SkipReason.AGENT_TOO_OLD for item in skipped):
                raise AgentTooOldError(kind.value)
            raise NoMachinesError([(item.machine_name, item.reason.value) for item in skipped])
        dispatch_id = uuid.uuid7()
        expires_at = await self._jobs.now() + JOB_TTL
        new_jobs = [
            self._new_job(workspace_id, actor, kind, encoded, dispatch_id, expires_at, machine)
            for machine in chosen
        ]
        replaced = await self._jobs.dispatch(new_jobs)
        await self._record(actor, workspace_id, kind, encoded, dispatch_id, new_jobs, skipped, now)
        for job_id in replaced:
            await self._activity.record(
                workspace_id,
                actor.user_id,
                Action.JOBS_CANCELLED,
                {"job_id": str(job_id), "reason": "superseded"},
                now,
            )
        for job in new_jobs:
            self._signals.after_commit(Signal.JOBS, str(job.machine_id))
        await self._unit_of_work.commit()
        return Dispatched(
            dispatch_id,
            [
                DispatchedJob(job.id, machine.machine_id, machine.name)
                for job, machine in zip(new_jobs, chosen, strict=True)
            ],
            skipped,
        )

    def _new_job(
        self,
        workspace_id: WorkspaceId,
        actor: Principal,
        kind: JobKind,
        params: str,
        dispatch_id: uuid.UUID,
        expires_at: datetime,
        machine: Candidate,
    ) -> NewJob:
        job_id = uuid.uuid7()
        return NewJob(
            id=job_id,
            workspace_id=workspace_id,
            machine_id=machine.machine_id,
            playbook_id=None,
            version_id=None,
            dispatch_id=dispatch_id,
            kind=kind,
            requested_by_user_id=actor.user_id.value,
            expires_at=expires_at,
            signature=sign_job(
                self._signer,
                job_id=job_id,
                machine_id=machine.machine_id,
                kind=kind,
                version_id=None,
                expires_at=expires_at,
                params=params,
            ),
            params=params,
        )

    async def _skip_reason(
        self,
        candidate: Candidate,
        kind: JobKind,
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
        if not candidate.polled:
            return SkipReason.NO_JOB_CHANNEL
        if kind.value not in candidate.capabilities:
            return SkipReason.AGENT_TOO_OLD
        return None

    async def _record(
        self,
        actor: Principal,
        workspace_id: WorkspaceId,
        kind: JobKind,
        params: str,
        dispatch_id: uuid.UUID,
        jobs: list[NewJob],
        skipped: list[SkippedMachine],
        now: datetime,
    ) -> None:
        details: dict[str, Any] = {
            "kind": kind.value,
            "dispatch_id": str(dispatch_id),
            "jobs": len(jobs),
            "skipped": [
                {"machine_id": str(item.machine_id), "reason": item.reason.value}
                for item in skipped
            ],
        }
        if kind is JobKind.INSPECT:
            details["inspection"] = json.loads(params)["inspection"]
        await self._activity.record(
            workspace_id, actor.user_id, Action.JOBS_DISPATCHED, details, now
        )
