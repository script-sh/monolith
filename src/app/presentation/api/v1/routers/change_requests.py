from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from src.app.application.change_requests.use_cases import (
    ChangeRequestView,
    DecideChangeRequest,
    ReadChangeRequests,
)
from src.app.domain.change_requests.impact import confirmation_phrase
from src.app.domain.change_requests.request import (
    LIST_LIMIT,
    MAX_REASON,
    ChangeRequest,
    RequestState,
)
from src.app.domain.workspaces.value_objects import WorkspaceId
from src.app.presentation.api.v1.dependencies.auth import CurrentPrincipal
from src.app.presentation.api.v1.responses import (
    COMMON_ERRORS,
    CONFLICTS,
    FORBIDDEN,
    MAY_BE_MISSING,
)

router = APIRouter(tags=["change requests"], route_class=DishkaRoute, responses=COMMON_ERRORS)

State = Literal["pending", "approved", "rejected", "withdrawn", "superseded"]
Rollout = Literal["none", "waiting", "dispatched", "cancelled", "failed"]


class NamedOperator(BaseModel):
    id: UUID
    name: str


class Decider(BaseModel):
    id: int
    username: str | None


class RequestedFor(BaseModel):
    user_id: int
    username: str | None


class SkippedMachine(BaseModel):
    machine_id: UUID
    reason: str


class ReadMachineResponse(BaseModel):
    id: UUID
    name: str


class ProvenanceResponse(BaseModel):
    capabilities: list[str]
    machines: list[ReadMachineResponse]
    more_machines: int


class RolloutResponse(BaseModel):
    kind: Literal["apply"]
    machine_ids: list[UUID]
    skipped: list[SkippedMachine]


class ChangeRequestResponse(BaseModel):
    id: UUID
    workspace_id: UUID
    kind: Literal["change", "create"]
    title: str | None
    operator: NamedOperator
    requested_for: RequestedFor | None
    playbook_id: UUID | None
    playbook_title: str
    base_version_id: UUID | None
    restored_from_version_id: UUID | None
    rationale: str
    state: State
    superseded_by: UUID | None
    decided_by: Decider | None
    decided_at: datetime | None
    reason: str | None
    version_id: UUID | None
    targets: list[str]
    rollout: RolloutResponse | None
    rollout_state: Rollout
    rollout_reason: str | None
    dispatch_id: UUID | None
    created_at: datetime
    provenance: ProvenanceResponse | None
    confirm_phrase: str | None


class ChangeRequestPage(BaseModel):
    items: list[ChangeRequestResponse]
    total: int


class RequestJob(BaseModel):
    job_id: UUID
    machine_id: UUID
    machine_name: str
    state: str
    outcome: str | None
    error: str | None
    steps: list[dict[str, Any]] | None


class RequestStep(BaseModel):
    index: int
    hash_id: str
    payload: dict[str, Any]
    context: dict[str, Any] | None


class ChangeRequestDetail(ChangeRequestResponse):
    context: dict[str, Any] | None
    base_targets: list[str] | None
    base_context: dict[str, Any] | None
    base_steps: list[RequestStep] | None
    proposed_steps: list[RequestStep]
    jobs: list[RequestJob]


class DecisionRequest(BaseModel):
    reason: Annotated[str | None, Field(max_length=MAX_REASON)] = None
    confirm: Annotated[str | None, Field(max_length=300)] = None


def _rollout(rollout: dict[str, Any] | None) -> RolloutResponse | None:
    if rollout is None:
        return None
    return RolloutResponse(
        kind="apply",
        machine_ids=rollout.get("machine_ids", []),
        skipped=rollout.get("skipped", []),
    )


def _fields(request: ChangeRequest) -> dict[str, Any]:
    return {
        "id": request.id,
        "workspace_id": request.workspace_id.value,
        "kind": request.kind.value,
        "title": request.title,
        "operator": NamedOperator(id=request.operator_id, name=request.operator_name),
        "requested_for": None
        if request.requested_for_user_id is None
        else RequestedFor(
            user_id=request.requested_for_user_id, username=request.requested_for_username
        ),
        "playbook_id": request.playbook_id,
        "playbook_title": request.playbook_title,
        "base_version_id": request.base_version_id,
        "restored_from_version_id": request.restored_from_version_id,
        "rationale": request.rationale,
        "state": request.state.value,
        "superseded_by": request.superseded_by,
        "decided_by": None
        if request.decided_by_user_id is None
        else Decider(id=request.decided_by_user_id, username=request.decided_by_username),
        "decided_at": request.decided_at,
        "reason": request.reason,
        "version_id": request.version_id,
        "targets": request.steps.get("targets", []),
        "rollout": _rollout(request.rollout),
        "rollout_state": request.rollout_state.value,
        "rollout_reason": request.rollout_reason,
        "dispatch_id": request.dispatch_id,
        "created_at": request.created_at,
        "provenance": None
        if request.provenance is None
        else ProvenanceResponse.model_validate(request.provenance.document()),
        "confirm_phrase": confirmation_phrase(request)
        if request.state is RequestState.PENDING
        else None,
    }


def _detail(view: ChangeRequestView) -> ChangeRequestDetail:
    return ChangeRequestDetail(
        **_fields(view.request),
        context=view.request.steps.get("context"),
        base_targets=view.base_targets,
        base_context=view.base_context,
        base_steps=None
        if view.base_steps is None
        else [RequestStep.model_validate(step) for step in view.base_steps],
        proposed_steps=[
            RequestStep.model_validate(step) for step in view.request.steps.get("items", [])
        ],
        jobs=[RequestJob.model_validate(job) for job in view.jobs],
    )


@router.get(
    "/workspaces/{workspace_id}/change-requests",
    responses=FORBIDDEN,
    summary="Change requests opened by the workspace's operators, newest first",
)
async def list_change_requests(
    workspace_id: UUID,
    actor: CurrentPrincipal,
    read: FromDishka[ReadChangeRequests],
    state: State | None = None,
    limit: Annotated[int, Query(ge=1, le=LIST_LIMIT)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> ChangeRequestPage:
    items, total = await read.page(
        actor,
        WorkspaceId(workspace_id),
        None if state is None else RequestState(state),
        limit,
        offset,
    )
    return ChangeRequestPage(
        items=[ChangeRequestResponse(**_fields(item)) for item in items], total=total
    )


@router.get(
    "/change-requests/{change_request_id}",
    responses=FORBIDDEN | MAY_BE_MISSING,
    summary="One change request with the current and proposed steps and its jobs",
)
async def get_change_request(
    change_request_id: UUID, actor: CurrentPrincipal, read: FromDishka[ReadChangeRequests]
) -> ChangeRequestDetail:
    return _detail(await read.get(actor, change_request_id))


@router.post(
    "/change-requests/{change_request_id}/approve",
    responses=FORBIDDEN | MAY_BE_MISSING | CONFLICTS,
    summary="Approve: publish the proposed steps as the playbook's next version",
)
async def approve_change_request(
    change_request_id: UUID,
    actor: CurrentPrincipal,
    decide: FromDishka[DecideChangeRequest],
    read: FromDishka[ReadChangeRequests],
    payload: DecisionRequest | None = None,
) -> ChangeRequestDetail:
    """Manage. A pending request from the assistant with a `confirm_phrase` - a rollout to more
    than 5 machines, or a `raw_shell`, `command`, `download` or `user` step, or a file written under
    a guarded SSH or sudoers path - needs that phrase as `confirm` (case and spacing aside);
    otherwise `409 confirmation_required` with `error.details.expected`."""
    await decide.approve(
        actor,
        change_request_id,
        None if payload is None else payload.reason,
        None if payload is None else payload.confirm,
    )
    return _detail(await read.get(actor, change_request_id))


@router.post(
    "/change-requests/{change_request_id}/reject",
    responses=FORBIDDEN | MAY_BE_MISSING | CONFLICTS,
    summary="Reject: nothing is published",
)
async def reject_change_request(
    change_request_id: UUID,
    actor: CurrentPrincipal,
    decide: FromDishka[DecideChangeRequest],
    read: FromDishka[ReadChangeRequests],
    payload: DecisionRequest | None = None,
) -> ChangeRequestDetail:
    await decide.reject(actor, change_request_id, None if payload is None else payload.reason)
    return _detail(await read.get(actor, change_request_id))
