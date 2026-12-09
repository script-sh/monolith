from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, Query, status
from pydantic import BaseModel, Field

from src.app.application.capabilities import CAPABILITIES
from src.app.application.operators.use_cases import (
    AssistantStatus,
    ManageAssistant,
    ManageOperators,
    OperatorSettings,
)
from src.app.domain.assistant.mode import ChatMode
from src.app.domain.operators.operator import (
    EVENTS_PAGE,
    MAX_CAPABILITIES,
    MAX_NAME,
    MAX_PLAYBOOKS,
    Operator,
    OperatorKey,
)
from src.app.domain.workspaces.value_objects import WorkspaceId
from src.app.presentation.api.v1.dependencies.auth import CurrentPrincipal
from src.app.presentation.api.v1.responses import (
    COMMON_ERRORS,
    CONFLICTS,
    FORBIDDEN,
    MAY_BE_MISSING,
)
from src.app.presentation.api.v1.routers.ai import ChatModelChoiceResponse

router = APIRouter(tags=["operators"], route_class=DishkaRoute, responses=COMMON_ERRORS)

Risk = Literal["read", "propose", "act"]


class LimitsModel(BaseModel):
    calls_per_minute: Annotated[int, Field(ge=1, le=600)] = 60
    max_machines: Annotated[int, Field(ge=1, le=500)] = 20
    open_change_requests: Annotated[int, Field(ge=1, le=50)] = 5
    checks_per_day: Annotated[int, Field(ge=0, le=1000)] = 50


class OperatorSettingsRequest(BaseModel):
    name: Annotated[str | None, Field(min_length=1, max_length=MAX_NAME)] = None
    risk_ceiling: Risk | None = None
    capabilities: Annotated[list[str] | None, Field(max_length=MAX_CAPABILITIES)] = None
    selector: Annotated[str | None, Field(max_length=1000)] = None
    playbook_ids: Annotated[list[UUID] | None, Field(max_length=MAX_PLAYBOOKS)] = None
    limits: LimitsModel | None = None

    def settings(self) -> OperatorSettings:
        fields: dict[str, Any] = {}
        for name in self.model_fields_set:
            value = getattr(self, name)
            fields[name] = value.model_dump() if isinstance(value, LimitsModel) else value
        return OperatorSettings(fields)


class OperatorCreateRequest(OperatorSettingsRequest):
    name: Annotated[str, Field(min_length=1, max_length=MAX_NAME)]


class OperatorKeyResponse(BaseModel):
    id: UUID
    prefix: str
    created_at: datetime
    last_used_at: datetime | None
    revoked_at: datetime | None


class CreatedBy(BaseModel):
    id: int
    username: str | None


class OperatorResponse(BaseModel):
    id: UUID
    kind: Literal["external", "assistant"]
    name: str
    state: Literal["active", "paused", "revoked"]
    risk_ceiling: Risk
    capabilities: list[str] | None
    selector: dict[str, str] | None
    playbook_ids: list[UUID] | None
    limits: LimitsModel
    created_by: CreatedBy | None
    created_at: datetime
    revoked_at: datetime | None
    keys: list[OperatorKeyResponse]


class OperatorListResponse(BaseModel):
    items: list[OperatorResponse]
    frozen: bool


class CreatedOperatorResponse(BaseModel):
    operator: OperatorResponse
    secret: str


class CreatedKeyResponse(BaseModel):
    key: OperatorKeyResponse
    secret: str


class OperatorEventResponse(BaseModel):
    id: UUID
    created_at: datetime
    capability: str
    risk: Risk | None
    outcome: Literal["ok", "refused", "failed"]
    code: str | None
    duration_ms: int
    session_id: UUID | None


class ChatRefusalsResponse(BaseModel):
    session_id: UUID
    id_not_seen: int


class OperatorEventPageResponse(BaseModel):
    items: list[OperatorEventResponse]
    total: int
    chats: list[ChatRefusalsResponse]


class FrozenRequest(BaseModel):
    frozen: bool


class AllowanceResponse(BaseModel):
    limit_usd: float
    spent_usd: float


class DictationResponse(BaseModel):
    usable: bool
    source: Literal["workspace", "platform", "none"]
    max_seconds: int
    max_bytes: int


class AssistantResponse(BaseModel):
    enabled: bool
    operator_id: UUID | None
    usable: bool
    source: Literal["workspace", "platform", "none"]
    model: str | None
    dictation: DictationResponse
    allowance: AllowanceResponse | None
    modes: tuple[ChatMode, ...]
    models: list[ChatModelChoiceResponse]
    default_model: UUID | None


class AssistantRequest(BaseModel):
    enabled: bool


class CapabilityResponse(BaseModel):
    name: str
    summary: str
    risk: Risk


def _key(key: OperatorKey) -> OperatorKeyResponse:
    return OperatorKeyResponse(
        id=key.id,
        prefix=key.prefix,
        created_at=key.created_at,
        last_used_at=key.last_used_at,
        revoked_at=key.revoked_at,
    )


def _operator(operator: Operator) -> OperatorResponse:
    return OperatorResponse(
        id=operator.id,
        kind=operator.kind.value,
        name=operator.name,
        state=operator.state.value,
        risk_ceiling=operator.risk_ceiling.value,
        capabilities=None if operator.capabilities is None else list(operator.capabilities),
        selector=operator.selector,
        playbook_ids=None if operator.playbook_ids is None else list(operator.playbook_ids),
        limits=LimitsModel(
            calls_per_minute=operator.limits.calls_per_minute,
            max_machines=operator.limits.max_machines,
            open_change_requests=operator.limits.open_change_requests,
            checks_per_day=operator.limits.checks_per_day,
        ),
        created_by=None
        if operator.created_by_user_id is None
        else CreatedBy(id=operator.created_by_user_id, username=operator.created_by_username),
        created_at=operator.created_at,
        revoked_at=operator.revoked_at,
        keys=[_key(key) for key in operator.keys],
    )


@router.get(
    "/workspaces/{workspace_id}/operators",
    responses=FORBIDDEN,
    summary="The workspace's operators (AI agents) and whether they are frozen",
)
async def list_operators(
    workspace_id: UUID, actor: CurrentPrincipal, manage: FromDishka[ManageOperators]
) -> OperatorListResponse:
    operators, frozen = await manage.listing(actor, WorkspaceId(workspace_id))
    return OperatorListResponse(items=[_operator(each) for each in operators], frozen=frozen)


@router.post(
    "/workspaces/{workspace_id}/operators",
    responses=FORBIDDEN | CONFLICTS,
    status_code=status.HTTP_201_CREATED,
    summary="Create an operator; its first key is shown once",
)
async def create_operator(
    workspace_id: UUID,
    payload: OperatorCreateRequest,
    actor: CurrentPrincipal,
    manage: FromDishka[ManageOperators],
) -> CreatedOperatorResponse:
    created = await manage.create(actor, WorkspaceId(workspace_id), payload.settings())
    return CreatedOperatorResponse(operator=_operator(created.operator), secret=created.secret)


@router.patch(
    "/operators/{operator_id}",
    responses=FORBIDDEN | MAY_BE_MISSING | CONFLICTS,
    summary="Change an operator's bounds; an explicit null clears one",
)
async def update_operator(
    operator_id: UUID,
    payload: OperatorSettingsRequest,
    actor: CurrentPrincipal,
    manage: FromDishka[ManageOperators],
) -> OperatorResponse:
    return _operator(await manage.update(actor, operator_id, payload.settings()))


@router.post(
    "/operators/{operator_id}/pause",
    responses=FORBIDDEN | MAY_BE_MISSING | CONFLICTS,
    summary="Refuse the operator's calls until resumed",
)
async def pause_operator(
    operator_id: UUID, actor: CurrentPrincipal, manage: FromDishka[ManageOperators]
) -> OperatorResponse:
    return _operator(await manage.pause(actor, operator_id))


@router.post(
    "/operators/{operator_id}/resume",
    responses=FORBIDDEN | MAY_BE_MISSING | CONFLICTS,
    summary="Let a paused operator call again",
)
async def resume_operator(
    operator_id: UUID, actor: CurrentPrincipal, manage: FromDishka[ManageOperators]
) -> OperatorResponse:
    return _operator(await manage.resume(actor, operator_id))


@router.delete(
    "/operators/{operator_id}",
    responses=FORBIDDEN | MAY_BE_MISSING,
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Revoke an operator and every key it has",
)
async def revoke_operator(
    operator_id: UUID, actor: CurrentPrincipal, manage: FromDishka[ManageOperators]
) -> None:
    await manage.revoke(actor, operator_id)


@router.post(
    "/operators/{operator_id}/keys",
    responses=FORBIDDEN | MAY_BE_MISSING | CONFLICTS,
    status_code=status.HTTP_201_CREATED,
    summary="A new key for the operator, shown once",
)
async def create_operator_key(
    operator_id: UUID, actor: CurrentPrincipal, manage: FromDishka[ManageOperators]
) -> CreatedKeyResponse:
    made = await manage.add_key(actor, operator_id)
    return CreatedKeyResponse(key=_key(made.key), secret=made.secret)


@router.delete(
    "/operators/{operator_id}/keys/{key_id}",
    responses=FORBIDDEN | MAY_BE_MISSING,
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Revoke one key of an operator",
)
async def revoke_operator_key(
    operator_id: UUID,
    key_id: UUID,
    actor: CurrentPrincipal,
    manage: FromDishka[ManageOperators],
) -> None:
    await manage.revoke_key(actor, operator_id, key_id)


@router.get(
    "/operators/{operator_id}/events",
    responses=FORBIDDEN | MAY_BE_MISSING,
    summary="Every call the operator made, newest first; no inputs or outputs are kept",
)
async def operator_events(
    operator_id: UUID,
    actor: CurrentPrincipal,
    manage: FromDishka[ManageOperators],
    limit: Annotated[int, Query(ge=1, le=EVENTS_PAGE)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> OperatorEventPageResponse:
    items, total, unseen = await manage.events(actor, operator_id, limit, offset)
    return OperatorEventPageResponse(
        items=[
            OperatorEventResponse(
                id=event.id,
                created_at=event.created_at,
                capability=event.capability,
                risk=event.risk,
                outcome=event.outcome,
                code=event.code,
                duration_ms=event.duration_ms,
                session_id=event.session_id,
            )
            for event in items
        ],
        total=total,
        chats=[
            ChatRefusalsResponse(session_id=session_id, id_not_seen=count)
            for session_id, count in unseen.items()
        ],
    )


@router.put(
    "/workspaces/{workspace_id}/operators/frozen",
    responses=FORBIDDEN,
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Freeze or unfreeze every operator of the workspace",
)
async def freeze_operators(
    workspace_id: UUID,
    payload: FrozenRequest,
    actor: CurrentPrincipal,
    manage: FromDishka[ManageOperators],
) -> None:
    await manage.set_frozen(actor, WorkspaceId(workspace_id), payload.frozen)


def _assistant(status_: AssistantStatus) -> AssistantResponse:
    return AssistantResponse(
        enabled=status_.enabled,
        operator_id=status_.operator_id,
        usable=status_.usable,
        source=status_.source,
        model=status_.model,
        modes=status_.modes,
        models=[
            ChatModelChoiceResponse.model_validate(found, from_attributes=True)
            for found in status_.models
        ],
        default_model=status_.default_model,
        dictation=DictationResponse(
            usable=status_.dictation.usable,
            source=status_.dictation.source,
            max_seconds=status_.dictation.max_seconds,
            max_bytes=status_.dictation.max_bytes,
        ),
        allowance=None
        if status_.allowance is None
        else AllowanceResponse(
            limit_usd=float(status_.allowance.limit_usd),
            spent_usd=float(status_.allowance.spent_usd),
        ),
    )


@router.get(
    "/workspaces/{workspace_id}/assistant",
    responses=FORBIDDEN,
    summary="Whether the workspace's assistant is on and what model would answer",
)
async def get_assistant(
    workspace_id: UUID, actor: CurrentPrincipal, assistant: FromDishka[ManageAssistant]
) -> AssistantResponse:
    """`allowance` is the caller's free daily allowance in dollars (UTC day) and is set only when
    the platform's key would answer the assistant or dictation; null when the workspace has its
    own model or none. `dictation.usable` says whether the composer may offer the microphone."""
    return _assistant(await assistant.status(actor, WorkspaceId(workspace_id)))


@router.put(
    "/workspaces/{workspace_id}/assistant",
    responses=FORBIDDEN,
    summary="Turn the assistant off, or back on with a fresh operator",
)
async def put_assistant(
    workspace_id: UUID,
    payload: AssistantRequest,
    actor: CurrentPrincipal,
    assistant: FromDishka[ManageAssistant],
) -> AssistantResponse:
    return _assistant(
        await assistant.set_enabled(actor, WorkspaceId(workspace_id), payload.enabled)
    )


@router.get("/capabilities", summary="What an operator could be allowed to call")
async def list_capabilities(actor: CurrentPrincipal) -> list[CapabilityResponse]:
    return [
        CapabilityResponse(name=cls.name, summary=cls.summary, risk=cls.risk.value)
        for cls in CAPABILITIES.values()
    ]
