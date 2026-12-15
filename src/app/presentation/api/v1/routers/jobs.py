import json
from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, Query, Request, Response, status
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field

from src.app.application.machine_jobs.use_cases import (
    CancelJob,
    Dispatched,
    DispatchJobs,
    FinishJob,
    NextJob,
    ReadJobs,
    ReportProgress,
    Target,
)
from src.app.domain.machine_jobs.job import (
    MAX_DISPATCH,
    MAX_ERROR,
    MAX_POLL_WAIT,
    Job,
    JobKind,
    ReportedStep,
)
from src.app.domain.playbooks.entities.playbook_version import MAX_STEPS_PER_VERSION
from src.app.presentation.api.v1.dependencies.auth import CurrentPrincipal
from src.app.presentation.api.v1.responses import (
    COMMON_ERRORS,
    CONFLICTS,
    FORBIDDEN,
    MAY_BE_MISSING,
    REQUIRES_TOKEN,
)

router = APIRouter(tags=["jobs"], route_class=DishkaRoute, responses=COMMON_ERRORS)


def _bearer(request: Request) -> str | None:
    scheme, _, value = request.headers.get("authorization", "").partition(" ")
    return value.strip() or None if scheme.lower() == "bearer" else None


class DispatchRequest(BaseModel):
    kind: JobKind
    machine_ids: Annotated[list[UUID] | None, Field(min_length=1, max_length=MAX_DISPATCH)] = None
    selector: Annotated[str | None, Field(max_length=1000)] = None


class DispatchedJobResponse(BaseModel):
    id: UUID
    machine_id: UUID
    machine_name: str


class SkippedMachineResponse(BaseModel):
    machine_id: UUID
    machine_name: str
    reason: Literal["revoked", "out_of_scope", "no_job_channel", "agent_too_old"]


class DispatchResponse(BaseModel):
    dispatch_id: UUID
    jobs: list[DispatchedJobResponse]
    skipped: list[SkippedMachineResponse]


class MachineRef(BaseModel):
    id: UUID
    name: str


class RequestingOperator(BaseModel):
    id: UUID
    name: str


class Requester(BaseModel):
    id: int
    username: str | None


class StepResultModel(BaseModel):
    index: int
    status: Literal["ok", "changed", "ran", "drift", "unchecked", "failed"]
    seconds: int


class JobResponse(BaseModel):
    id: UUID
    dispatch_id: UUID
    machine: MachineRef
    playbook_id: UUID | None
    version_id: UUID | None
    version_number: int | None
    kind: JobKind
    state: Literal["queued", "running", "awaiting_reboot", "finished", "cancelled", "expired"]
    outcome: Literal["ok", "failed", "clean", "drift"] | None
    error: str | None
    attempt: int
    exit_code: int | None
    created_at: datetime
    expires_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    requested_by: Requester | None
    requested_by_operator: RequestingOperator | None
    change_request_id: UUID | None
    steps: list[StepResultModel] | None
    steps_rejected: int
    steps_reported: bool
    has_log: bool
    params: dict[str, Any] | None
    has_result: bool


class JobPageResponse(BaseModel):
    items: list[JobResponse]
    total: int


class AgentJob(BaseModel):
    id: UUID
    kind: JobKind
    version_id: UUID | None
    playbook_id: UUID | None
    params: str = Field(
        description="Inspect and reboot only: the exact string whose SHA-256 the job signature "
        "binds (`params_sha256`). Check the hash before parsing it; `{}` for apply and check."
    )


class ClaimResponse(BaseModel):
    job: AgentJob
    lease: UUID
    job_signature: str = Field(
        description="minisign signature of the job line, which is also its trusted comment: "
        "`script.sh-job 1 job=<uuid> machine=<uuid> kind=<apply|check> version=<uuid> "
        "not_after=<unix> key=<key id>`, or for inspect and reboot `script.sh-job 2 job=<uuid> "
        "machine=<uuid> kind=<inspect|reboot> version= params_sha256=<hex> not_after=<unix> "
        "key=<key id>`. The agent runs nothing it cannot verify."
    )


class StepLine(BaseModel):
    index: int
    status: Annotated[str, Field(max_length=16)]
    seconds: Annotated[int, Field(ge=0)]


_Steps = Annotated[list[StepLine], Field(max_length=MAX_STEPS_PER_VERSION * 2)]


class ProgressRequest(BaseModel):
    lease: UUID
    steps: _Steps = []


class FinishRequest(BaseModel):
    lease: UUID
    exit_code: Annotated[int | None, Field(ge=0, le=255)] = None
    error: Annotated[str | None, Field(min_length=1, max_length=MAX_ERROR)] = None
    steps: _Steps = []
    log: str | None = None
    rebooting: bool = Field(
        default=False,
        description="Reboot only, with `exit_code` 0: the machine is about to go down. The job "
        "waits (`awaiting_reboot`) until the next boot id is reported, 10 minutes at most.",
    )
    result: dict[str, Any] | None = Field(
        default=None,
        description="Inspect only: the inspection's result, at most 256 KiB serialised.",
    )


def _reported(lines: list[StepLine]) -> list[ReportedStep]:
    return [ReportedStep(line.index, line.status, line.seconds) for line in lines]


def _params_of(job: Job) -> dict[str, Any]:
    parsed = json.loads(job.params)
    return parsed if isinstance(parsed, dict) else {}


async def _response(job: Job, read: ReadJobs) -> JobResponse:
    return JobResponse(
        id=job.id,
        dispatch_id=job.dispatch_id,
        machine=MachineRef(id=job.machine_id, name=job.machine_name),
        playbook_id=job.playbook_id,
        version_id=job.version_id,
        version_number=job.version_number,
        kind=job.kind,
        state=job.state.value,
        outcome=None if job.outcome is None else job.outcome.value,
        error=job.error,
        attempt=job.attempt,
        exit_code=job.exit_code,
        created_at=job.created_at,
        expires_at=job.expires_at,
        started_at=job.started_at,
        finished_at=job.finished_at,
        requested_by=None
        if job.requested_by_user_id is None
        else Requester(id=job.requested_by_user_id, username=job.requested_by_username),
        requested_by_operator=None
        if job.requested_by_operator_id is None
        else RequestingOperator(
            id=job.requested_by_operator_id, name=job.requested_by_operator_name or ""
        ),
        change_request_id=job.change_request_id,
        steps=None
        if job.steps is None
        else [
            StepResultModel(index=step.index, status=step.status.value, seconds=step.seconds)
            for step in job.steps
        ],
        steps_rejected=job.steps_rejected,
        steps_reported=job.steps_reported,
        has_log=await read.has_log(job),
        params=None if job.kind.needs_version else _params_of(job),
        has_result=job.result_hash is not None,
    )


def _dispatch_response(dispatched: Dispatched) -> DispatchResponse:
    return DispatchResponse(
        dispatch_id=dispatched.dispatch_id,
        jobs=[
            DispatchedJobResponse(
                id=job.id, machine_id=job.machine_id, machine_name=job.machine_name
            )
            for job in dispatched.jobs
        ],
        skipped=[
            SkippedMachineResponse(
                machine_id=item.machine_id, machine_name=item.machine_name, reason=item.reason.value
            )
            for item in dispatched.skipped
        ],
    )


@router.post(
    "/versions/{version_id}/jobs",
    responses=FORBIDDEN | MAY_BE_MISSING | CONFLICTS,
    status_code=status.HTTP_201_CREATED,
    summary="Apply or check a version on machines",
    description=(
        "Apply needs manage, check needs edit. A machine that follows the playbook's latest "
        "link applies the newest version again within one interval, so applying an older one "
        "is momentary; restore is the durable way back."
    ),
)
async def dispatch_jobs(
    version_id: UUID,
    payload: DispatchRequest,
    actor: CurrentPrincipal,
    dispatch: FromDishka[DispatchJobs],
) -> DispatchResponse:
    dispatched = await dispatch.execute(
        actor, version_id, payload.kind, Target.of(payload.machine_ids, payload.selector)
    )
    return _dispatch_response(dispatched)


@router.get(
    "/playbooks/{playbook_id}/jobs",
    responses=FORBIDDEN | MAY_BE_MISSING,
    summary="The playbook's jobs, newest first",
)
async def list_playbook_jobs(
    playbook_id: UUID,
    actor: CurrentPrincipal,
    read: FromDishka[ReadJobs],
    dispatch_id: UUID | None = None,
    machine_id: UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> JobPageResponse:
    items, total = await read.for_playbook(
        actor,
        playbook_id,
        dispatch_id=dispatch_id,
        machine_id=machine_id,
        limit=limit,
        offset=offset,
    )
    return JobPageResponse(items=[await _response(job, read) for job in items], total=total)


@router.get(
    "/machines/{machine_id}/jobs",
    responses=FORBIDDEN | MAY_BE_MISSING,
    summary="The machine's jobs, newest first",
)
async def list_machine_jobs(
    machine_id: UUID,
    actor: CurrentPrincipal,
    read: FromDishka[ReadJobs],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> JobPageResponse:
    items, total = await read.for_machine(actor, machine_id, limit=limit, offset=offset)
    return JobPageResponse(items=[await _response(job, read) for job in items], total=total)


@router.get("/jobs/{job_id}", responses=FORBIDDEN | MAY_BE_MISSING, summary="One job")
async def get_job(job_id: UUID, actor: CurrentPrincipal, read: FromDishka[ReadJobs]) -> JobResponse:
    return await _response(await read.get(actor, job_id), read)


@router.get(
    "/jobs/{job_id}/log",
    responses=FORBIDDEN | MAY_BE_MISSING,
    response_class=PlainTextResponse,
    summary="What the run printed (manage)",
    description="Whatever the steps printed, so it is readable with manage only.",
)
async def get_job_log(job_id: UUID, actor: CurrentPrincipal, read: FromDishka[ReadJobs]) -> str:
    return await read.log(actor, job_id)


@router.post(
    "/jobs/{job_id}/cancel",
    responses=FORBIDDEN | MAY_BE_MISSING | CONFLICTS,
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Cancel a job that has not started",
)
async def cancel_job(job_id: UUID, actor: CurrentPrincipal, cancel: FromDishka[CancelJob]) -> None:
    await cancel.execute(actor, job_id)


@router.get(
    "/agent/jobs/next",
    responses=REQUIRES_TOKEN | {204: {"description": "Nothing to run before the wait ended."}},
    summary="Take this machine's next job, waiting up to `wait` seconds",
    description="Machine credential (`ssmc_...`). The lease goes back with every report.",
    response_model=ClaimResponse,
)
async def next_job(
    request: Request,
    take: FromDishka[NextJob],
    wait: Annotated[int, Query(ge=0, le=MAX_POLL_WAIT)] = MAX_POLL_WAIT,
) -> ClaimResponse | Response:
    polled = await take.poll(_bearer(request), wait, request.is_disconnected)
    claimed = polled.job
    if claimed is None:
        empty = Response(status_code=status.HTTP_204_NO_CONTENT)
        if polled.live_until is not None:
            empty.headers["X-Scriptsh-Live-Until"] = polled.live_until.isoformat()
        return empty
    return ClaimResponse(
        job=AgentJob(
            id=claimed.id,
            kind=claimed.kind,
            version_id=claimed.version_id,
            playbook_id=claimed.playbook_id,
            params=claimed.params,
        ),
        lease=claimed.lease,
        job_signature=claimed.signature,
    )


@router.post(
    "/agent/jobs/{job_id}/progress",
    responses=REQUIRES_TOKEN | MAY_BE_MISSING | CONFLICTS,
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Report finished steps and keep the lease",
)
async def report_progress(
    request: Request, job_id: UUID, payload: ProgressRequest, report: FromDishka[ReportProgress]
) -> None:
    await report.execute(_bearer(request), job_id, payload.lease, _reported(payload.steps))


@router.post(
    "/agent/jobs/{job_id}/finish",
    responses=REQUIRES_TOKEN | MAY_BE_MISSING | CONFLICTS,
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Finish the job with its exit code, or the reason it never ran",
)
async def finish_job(
    request: Request, job_id: UUID, payload: FinishRequest, finish: FromDishka[FinishJob]
) -> None:
    await finish.execute(
        _bearer(request),
        job_id,
        payload.lease,
        exit_code=payload.exit_code,
        error=payload.error,
        steps=_reported(payload.steps),
        log=payload.log,
        rebooting=payload.rebooting,
        result=payload.result,
    )
