"""Ask a machine to look at itself: processes, a service's log, where the disk went
(`MACHINE_INSIGHT_PLAN` 11.2)."""

import json
from typing import Annotated, Any, Literal
from uuid import UUID

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, status
from pydantic import BaseModel, Field

from src.app.application.machine_jobs.inspections import ReadInspection, RequestInspection
from src.app.application.machine_jobs.use_cases import ReadJobs
from src.app.presentation.api.v1.dependencies.auth import CurrentPrincipal
from src.app.presentation.api.v1.responses import (
    COMMON_ERRORS,
    CONFLICTS,
    FORBIDDEN,
    MAY_BE_MISSING,
)
from src.app.presentation.api.v1.routers.jobs import JobResponse, _response

router = APIRouter(tags=["inspections"], route_class=DishkaRoute, responses=COMMON_ERRORS)

InspectionName = Literal[
    "top_processes", "process_tree", "service_log", "disk_usage", "connections"
]


class InspectionRequest(BaseModel):
    inspection: InspectionName
    params: Annotated[dict[str, Any], Field(max_length=8)] = {}


class InspectionQueuedResponse(BaseModel):
    job_id: UUID


class InspectionResponse(BaseModel):
    job: JobResponse
    inspection: InspectionName
    result: dict[str, Any] | None
    result_expired: bool


@router.post(
    "/machines/{machine_id}/inspections",
    responses=FORBIDDEN | MAY_BE_MISSING | CONFLICTS,
    status_code=status.HTTP_201_CREATED,
    summary="Ask a machine to inspect itself",
    description=(
        "Editor. The agent runs it at its next job poll and answers with a result of at most 256 "
        "KiB. The parameters are checked here against what the machine reported, completed with "
        "their defaults and signed as they are: `top_processes {sort: cpu|memory, limit <= 30}`, "
        "`process_tree {}`, `service_log {unit (a reported service), lines <= 500, priority: "
        "err|warning|info}`, `disk_usage {path (under a reported mount), depth <= 3}`, "
        "`connections {}`. One "
        "inspection of each kind waits per machine, and a new request replaces the waiting one. "
        "`409 agent_too_old` when the machine's agent cannot inspect, `422 no_machines` when it is "
        "revoked or has never polled for jobs, `429` after 6 requests a minute."
    ),
)
async def request_inspection(
    machine_id: UUID,
    payload: InspectionRequest,
    actor: CurrentPrincipal,
    inspect: FromDishka[RequestInspection],
) -> InspectionQueuedResponse:
    job_id = await inspect.execute(actor, machine_id, payload.inspection, payload.params)
    return InspectionQueuedResponse(job_id=job_id)


@router.get(
    "/inspections/{job_id}",
    responses=FORBIDDEN | MAY_BE_MISSING,
    summary="An inspection and, once the agent has answered, its result",
    description=(
        "Viewer. The result is kept 24 hours (`result_expired`). A service log is readable only by "
        "whoever asked for it and by admins: journal lines can carry what the agent's redactor did "
        "not recognise."
    ),
)
async def get_inspection(
    job_id: UUID,
    actor: CurrentPrincipal,
    read: FromDishka[ReadInspection],
    jobs: FromDishka[ReadJobs],
) -> InspectionResponse:
    found = await read.execute(actor, job_id)
    named = json.loads(found.job.params)["inspection"]
    return InspectionResponse(
        job=await _response(found.job, jobs),
        inspection=named,
        result=found.result,
        result_expired=found.expired,
    )
