"""Ask a machine to inspect itself and read the answer (`MACHINE_INSIGHT_PLAN` 11.2)."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from src.app.application.common.policies.access_policy import Permission, assert_can
from src.app.application.machine_jobs.use_cases import Target
from src.app.application.playbooks.services.pull_throttle import PullThrottle
from src.app.domain.fleet.errors import MachineNotFoundError
from src.app.domain.machine_jobs.errors import JobNotFoundError
from src.app.domain.machine_jobs.inspections import PRIVATE_INSPECTIONS, complete
from src.app.domain.machine_jobs.job import Job, JobKind, JobState, Outcome

if TYPE_CHECKING:
    import uuid

    from src.app.application.common.policies.access_policy import Principal
    from src.app.application.common.ports.blob_store import BlobStore
    from src.app.application.machine_jobs.machine_tasks import DispatchMachineTask
    from src.app.domain.fleet.machine import MachineRepository
    from src.app.domain.machine_jobs.job import JobRepository


class InspectionThrottle(PullThrottle):
    _key = "inspections:person"
    _message = "Too many inspections; wait a minute."


class RequestInspection:
    def __init__(
        self,
        machines: MachineRepository,
        dispatch: DispatchMachineTask,
        throttle: InspectionThrottle,
    ) -> None:
        self._machines = machines
        self._dispatch = dispatch
        self._throttle = throttle

    async def execute(
        self, actor: Principal, machine_id: uuid.UUID, inspection: str, params: dict[str, Any]
    ) -> uuid.UUID:
        found = await self._machines.get(machine_id)
        if found is None:
            raise MachineNotFoundError
        workspace_id = found.machine.workspace_id
        assert_can(actor, workspace_id, Permission.EDIT)
        await self._throttle.check(client_ip=str(actor.user_id.value))
        facts = await self._machines.facts_of(found.machine)
        completed = complete(inspection, params, facts)
        dispatched = await self._dispatch.execute(
            actor, workspace_id, JobKind.INSPECT, completed, Target.of([machine_id], None)
        )
        return dispatched.jobs[0].id


def _finished_ok(job: Job) -> bool:
    return job.state is JobState.FINISHED and job.outcome is Outcome.OK


class Inspected:
    __slots__ = ("expired", "job", "result")

    def __init__(self, job: Job, result: dict[str, Any] | None, *, expired: bool) -> None:
        self.job = job
        self.result = result
        self.expired = expired


class ReadInspection:
    def __init__(self, jobs: JobRepository, blobs: BlobStore) -> None:
        self._jobs = jobs
        self._blobs = blobs

    async def execute(self, actor: Principal, job_id: uuid.UUID) -> Inspected:
        job = await self._jobs.get(job_id)
        if job is None or job.kind is not JobKind.INSPECT:
            raise JobNotFoundError
        assert_can(actor, job.workspace_id, Permission.VIEW)
        named = json.loads(job.params).get("inspection")
        mine = job.requested_by_user_id == actor.user_id.value
        if named in PRIVATE_INSPECTIONS and not mine:
            assert_can(actor, job.workspace_id, Permission.MANAGE)
        if job.result_hash is None:
            return Inspected(job, None, expired=_finished_ok(job))
        data = await self._blobs.get(job.result_hash)
        if data is None:
            return Inspected(job, None, expired=True)
        result: dict[str, Any] = json.loads(data)
        return Inspected(job, result, expired=False)
