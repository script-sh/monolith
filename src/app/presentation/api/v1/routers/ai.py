from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, Query, status
from pydantic import BaseModel, Field

from src.app.application.ai.assignments import (
    AssignmentDTO,
    ListAssignments,
    ListRoutes,
    RemoveAssignment,
    RouteDTO,
    SetAssignment,
)
from src.app.application.ai.budget import (
    BudgetDTO,
    GetBudget,
    GetUsage,
    PersonLimit,
    PersonLimitDTO,
    SetBudget,
    UsageDTO,
)
from src.app.application.ai.catalog import BrowseCatalog, RequestCatalogRefresh
from src.app.application.ai.chat_models import (
    AddChatModel,
    ChangeChatModel,
    ChatModelDTO,
    ListChatModels,
    NewChatModel,
    RemoveChatModel,
    SetDefaultChatModel,
)
from src.app.application.ai.providers import (
    AddProvider,
    ChangeProvider,
    ListProviders,
    ProviderDTO,
    RemoveProvider,
    TestProvider,
)
from src.app.domain.ai.assignments import MAX_OUTPUT_TOKENS, MIN_OUTPUT_TOKENS
from src.app.domain.ai.budget import DEFAULT_USAGE_DAYS, MAX_USAGE_DAYS, MIN_USAGE_DAYS
from src.app.domain.ai.chat_models import MAX_CHAT_MODEL_ID, MAX_LABEL, ChatModelChange
from src.app.domain.ai.providers import MAX_BASE_URL, MAX_KEY, MAX_MODEL, MAX_NAME
from src.app.domain.workspaces.value_objects import WorkspaceId
from src.app.presentation.api.v1.dependencies.auth import CurrentPrincipal
from src.app.presentation.api.v1.responses import (
    COMMON_ERRORS,
    CONFLICTS,
    FORBIDDEN,
    MAY_BE_MISSING,
    REQUIRES_TOKEN,
    THROTTLED,
)

router = APIRouter(tags=["ai"], route_class=DishkaRoute, responses=COMMON_ERRORS)

SCOPED = REQUIRES_TOKEN | FORBIDDEN | MAY_BE_MISSING
PROVIDERS = "/workspaces/{workspace_id}/ai/providers"
ASSIGNMENTS = "/workspaces/{workspace_id}/ai/assignments"
CHAT_MODELS = "/workspaces/{workspace_id}/ai/chat-models"

ProviderKindName = Literal["openrouter", "openai", "anthropic", "openai_compatible"]
PurposeName = Literal["generate", "explain", "analyze", "agent", "transcribe"]


class ProviderResponse(BaseModel):
    id: UUID
    kind: ProviderKindName
    funding: Literal["byok"]
    name: str
    base_url: str | None
    key_hint: str
    status: Literal["ok", "unfunded", "invalid", "down"]
    last_error: str | None
    last_error_at: datetime | None
    last_used_at: datetime | None
    last_tested_at: datetime | None
    disabled: bool
    created_by: str | None
    created_at: datetime
    organization_id: UUID | None


class ProviderListResponse(BaseModel):
    items: list[ProviderResponse]


class ProviderRequest(BaseModel):
    kind: ProviderKindName
    name: str = Field(min_length=1, max_length=MAX_NAME)
    api_key: str = Field(min_length=1, max_length=MAX_KEY)
    base_url: str | None = Field(default=None, max_length=MAX_BASE_URL)


class ProviderChangeRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=MAX_NAME)
    api_key: str | None = Field(default=None, min_length=1, max_length=MAX_KEY)
    base_url: str | None = Field(default=None, max_length=MAX_BASE_URL)
    disabled: bool | None = None


class ProviderTestRequest(BaseModel):
    model: str = Field(min_length=1, max_length=MAX_MODEL)


class ProviderTestResponse(BaseModel):
    ok: bool
    outcome: Literal[
        "ok",
        "insufficient_funds",
        "invalid_key",
        "rate_limited",
        "provider_down",
        "model_rejected",
        "no_structured_output",
        "no_tool_calls",
        "effort_rejected",
    ]
    latency_ms: int
    reply: str | None
    cost_usd: Decimal | None
    balance_usd: Decimal | None
    status: Literal["ok", "unfunded", "invalid", "down"]


def _provider(found: ProviderDTO) -> ProviderResponse:
    return ProviderResponse.model_validate(found, from_attributes=True)


@router.get(PROVIDERS, responses=SCOPED, summary="Model providers")
async def list_providers(
    workspace_id: UUID, actor: CurrentPrincipal, providers: FromDishka[ListProviders]
) -> ProviderListResponse:
    """Admin or owner. Never the key: only its last four characters when it is long enough."""
    found = await providers.execute(actor, WorkspaceId(workspace_id))
    return ProviderListResponse(items=[_provider(item) for item in found])


@router.post(
    PROVIDERS,
    responses=SCOPED | CONFLICTS,
    status_code=status.HTTP_201_CREATED,
    summary="Add a model provider",
)
async def add_provider(
    workspace_id: UUID,
    actor: CurrentPrincipal,
    payload: ProviderRequest,
    add: FromDishka[AddProvider],
) -> ProviderResponse:
    """Admin or owner. `base_url` only for `openai_compatible`: https, a public address.
    `422 ai_invalid_base_url`; `409 ai_provider_name_taken` / `ai_provider_limit`;
    `503 ai_providers_disabled` when the deployment cannot seal keys."""
    added = await add.execute(
        actor,
        WorkspaceId(workspace_id),
        kind=payload.kind,
        name=payload.name,
        api_key=payload.api_key,
        base_url=payload.base_url,
    )
    return _provider(added)


@router.patch(
    PROVIDERS + "/{provider_id}", responses=SCOPED | CONFLICTS, summary="Change a model provider"
)
async def change_provider(
    workspace_id: UUID,
    provider_id: UUID,
    actor: CurrentPrincipal,
    payload: ProviderChangeRequest,
    change: FromDishka[ChangeProvider],
) -> ProviderResponse:
    """Admin or owner. A new key resets the status to `ok` and asks for a new test."""
    changed = await change.execute(
        actor,
        WorkspaceId(workspace_id),
        provider_id,
        name=payload.name,
        api_key=payload.api_key,
        base_url=payload.base_url,
        disabled=payload.disabled,
    )
    return _provider(changed)


@router.delete(
    PROVIDERS + "/{provider_id}",
    responses=SCOPED | CONFLICTS,
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Remove a model provider",
)
async def remove_provider(
    workspace_id: UUID,
    provider_id: UUID,
    actor: CurrentPrincipal,
    remove: FromDishka[RemoveProvider],
) -> None:
    await remove.execute(actor, WorkspaceId(workspace_id), provider_id)


@router.post(
    PROVIDERS + "/{provider_id}/test",
    responses=SCOPED | THROTTLED,
    summary="Test a model provider",
)
async def test_provider(
    workspace_id: UUID,
    provider_id: UUID,
    actor: CurrentPrincipal,
    payload: ProviderTestRequest,
    test: FromDishka[TestProvider],
) -> ProviderTestResponse:
    """Admin or owner. One tiny structured call with `model`; a provider failure is an
    `outcome`, never an error status. Ten per minute per workspace."""
    result = await test.execute(actor, WorkspaceId(workspace_id), provider_id, payload.model)
    return ProviderTestResponse.model_validate(result, from_attributes=True)


UnavailableReason = Literal["missing", "no_tools", "provider", "price"]


class ChatModelChoiceResponse(BaseModel):
    id: UUID
    source: Literal["platform", "workspace"]
    provider_id: UUID | None
    provider_name: str | None
    provider_kind: ProviderKindName | None
    model: str | None
    name: str | None
    label: str | None
    is_default: bool
    efforts: list[Literal["low", "medium", "high"]]
    context_window: int | None
    input_usd_per_mtok: Decimal | None
    output_usd_per_mtok: Decimal | None
    price_known: bool
    usable: bool
    unavailable_reason: UnavailableReason | None


class ChatModelResponse(ChatModelChoiceResponse):
    max_output_tokens: int
    price_source: Literal["override", "provider", "table"] | None
    override: bool
    tool_calling: bool | None
    forced_tools: bool
    missing: bool
    created_at: datetime


class ChatModelListResponse(BaseModel):
    items: list[ChatModelResponse]


class ChatModelRequest(BaseModel):
    provider_id: UUID | None = None
    model: str | None = Field(default=None, min_length=1, max_length=MAX_CHAT_MODEL_ID)
    label: str | None = Field(default=None, max_length=MAX_LABEL)
    max_output_tokens: int | None = Field(default=None, ge=MIN_OUTPUT_TOKENS, le=MAX_OUTPUT_TOKENS)
    input_usd_per_mtok: Decimal | None = None
    output_usd_per_mtok: Decimal | None = None
    tool_calling: bool | None = None
    context_window: int | None = Field(default=None, ge=1)
    effort: bool | None = None


class ChatModelChangeRequest(BaseModel):
    label: str | None = Field(default=None, max_length=MAX_LABEL)
    context_window: int | None = Field(default=None, ge=1)
    input_usd_per_mtok: Decimal | None = None
    output_usd_per_mtok: Decimal | None = None


class DefaultChatModelRequest(BaseModel):
    entry_id: UUID


def _chat_model(found: ChatModelDTO) -> ChatModelResponse:
    return ChatModelResponse.model_validate(found, from_attributes=True)


@router.get(CHAT_MODELS, responses=SCOPED, summary="The models a chat may use")
async def list_chat_models(
    workspace_id: UUID, actor: CurrentPrincipal, models: FromDishka[ListChatModels]
) -> ChatModelListResponse:
    """Admin or owner. The default comes first; `unavailable_reason` says why an entry cannot
    be used now (`missing`, `no_tools`, `provider`, `price`)."""
    found = await models.execute(actor, WorkspaceId(workspace_id))
    return ChatModelListResponse(items=[_chat_model(item) for item in found])


@router.post(
    CHAT_MODELS,
    responses=SCOPED | CONFLICTS | THROTTLED,
    status_code=status.HTTP_201_CREATED,
    summary="Allow a model in chats",
)
async def add_chat_model(
    workspace_id: UUID,
    actor: CurrentPrincipal,
    payload: ChatModelRequest,
    add: FromDishka[AddChatModel],
) -> ChatModelResponse:
    """Admin or owner. Without `provider_id`, the script.sh platform model. A provider's model
    must be in its catalogue (an OpenAI-compatible id may be typed while its catalogue is
    incomplete), call tools and have a known price; support the catalogue does not state is
    tested with one paid call (`422 ai_test_failed`). `effort: true` asks for reasoning effort,
    refused when the catalogue denies it (`422 ai_effort_unsupported`) and tested when it does not
    state it. The first entry becomes the default."""
    found = await add.execute(
        actor,
        WorkspaceId(workspace_id),
        NewChatModel(
            provider_id=payload.provider_id,
            model=payload.model,
            label=payload.label,
            max_output_tokens=payload.max_output_tokens,
            input_usd_per_mtok=payload.input_usd_per_mtok,
            output_usd_per_mtok=payload.output_usd_per_mtok,
            tool_calling=payload.tool_calling,
            context_window=payload.context_window,
            effort=payload.effort,
        ),
    )
    return _chat_model(found)


@router.patch(CHAT_MODELS + "/{entry_id}", responses=SCOPED, summary="Change a chat model")
async def change_chat_model(
    workspace_id: UUID,
    entry_id: UUID,
    actor: CurrentPrincipal,
    payload: ChatModelChangeRequest,
    change: FromDishka[ChangeChatModel],
) -> ChatModelResponse:
    """Admin or owner. A field sent as `null` is cleared; prices are set and cleared together."""
    given = payload.model_fields_set
    prices_given = bool(given & {"input_usd_per_mtok", "output_usd_per_mtok"})
    prices = (payload.input_usd_per_mtok, payload.output_usd_per_mtok)
    found = await change.execute(
        actor,
        WorkspaceId(workspace_id),
        entry_id,
        ChatModelChange(
            label=payload.label,
            clear_label="label" in given and payload.label is None,
            context_window=payload.context_window,
            clear_context_window="context_window" in given and payload.context_window is None,
            prices=prices if prices_given and prices != (None, None) else None,
            clear_prices=prices_given and prices == (None, None),
        ),
    )
    return _chat_model(found)


@router.put(CHAT_MODELS + "/default", responses=SCOPED, summary="Choose the default chat model")
async def set_default_chat_model(
    workspace_id: UUID,
    actor: CurrentPrincipal,
    payload: DefaultChatModelRequest,
    set_default: FromDishka[SetDefaultChatModel],
) -> ChatModelResponse:
    """Admin or owner. A message that names no model uses the default at the time it runs."""
    found = await set_default.execute(actor, WorkspaceId(workspace_id), payload.entry_id)
    return _chat_model(found)


@router.delete(
    CHAT_MODELS + "/{entry_id}",
    responses=SCOPED | CONFLICTS,
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Remove a chat model",
)
async def remove_chat_model(
    workspace_id: UUID,
    entry_id: UUID,
    actor: CurrentPrincipal,
    remove: FromDishka[RemoveChatModel],
) -> None:
    """Admin or owner. The default goes last (`409 ai_chat_model_is_default`); removing the
    last entry leaves the assistant without a model."""
    await remove.execute(actor, WorkspaceId(workspace_id), entry_id)


class CatalogModelResponse(BaseModel):
    model: str
    name: str | None
    context_window: int | None
    max_output_tokens: int | None
    input_usd_per_mtok: Decimal | None
    output_usd_per_mtok: Decimal | None
    price_source: Literal["provider", "table"] | None
    tool_calling: bool | None
    effort: bool | None
    forced_tools: bool | None
    image_input: bool | None
    missing: bool
    last_seen_at: datetime


class CatalogResponse(BaseModel):
    provider_id: UUID
    refreshed_at: datetime | None
    outcome: Literal["ok", "invalid_key", "unsupported"] | None
    complete: bool
    models: list[CatalogModelResponse]


@router.post(
    PROVIDERS + "/{provider_id}/catalog/refresh",
    responses=SCOPED | THROTTLED,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Ask for a provider's model list to be read again",
)
async def refresh_catalog(
    workspace_id: UUID,
    provider_id: UUID,
    actor: CurrentPrincipal,
    refresh: FromDishka[RequestCatalogRefresh],
) -> None:
    """Admin or owner. Queues one read of the provider's model list; once a minute per
    provider (`429 ai_catalog_rate_limited`)."""
    await refresh.execute(actor, WorkspaceId(workspace_id), provider_id)


@router.get(
    "/workspaces/{workspace_id}/ai/catalog",
    responses=SCOPED,
    summary="The models a provider lists",
)
async def browse_catalog(
    workspace_id: UUID,
    actor: CurrentPrincipal,
    browse: FromDishka[BrowseCatalog],
    provider_id: UUID = Query(),
) -> CatalogResponse:
    """Admin or owner. What the last refresh read: `missing` models were not in the latest
    complete listing; `outcome` null means the list was never read yet."""
    found = await browse.execute(actor, WorkspaceId(workspace_id), provider_id)
    return CatalogResponse.model_validate(found, from_attributes=True)


class AssignmentResponse(BaseModel):
    purpose: PurposeName
    provider_id: UUID
    provider_name: str
    kind: ProviderKindName
    model: str
    max_output_tokens: int
    updated_at: datetime
    input_usd_per_mtok: Decimal | None
    output_usd_per_mtok: Decimal | None
    usd_per_minute: Decimal | None


class AssignmentListResponse(BaseModel):
    items: list[AssignmentResponse]


class AssignmentRequest(BaseModel):
    provider_id: UUID
    model: str = Field(min_length=1, max_length=MAX_MODEL)
    max_output_tokens: int | None = Field(default=None, ge=MIN_OUTPUT_TOKENS, le=MAX_OUTPUT_TOKENS)
    input_usd_per_mtok: Decimal | None = None
    output_usd_per_mtok: Decimal | None = None
    usd_per_minute: Decimal | None = None


class RouteResponse(BaseModel):
    purpose: PurposeName
    source: Literal["workspace", "platform", "none"]
    provider_kind: ProviderKindName | None
    provider_name: str | None
    model: str | None
    usable: bool


class RouteListResponse(BaseModel):
    items: list[RouteResponse]


def _assignment(found: AssignmentDTO) -> AssignmentResponse:
    return AssignmentResponse.model_validate(found, from_attributes=True)


@router.get(ASSIGNMENTS, responses=SCOPED, summary="Which model serves each purpose")
async def list_assignments(
    workspace_id: UUID, actor: CurrentPrincipal, assignments: FromDishka[ListAssignments]
) -> AssignmentListResponse:
    """Admin or owner. A purpose without an assignment is served by the platform when it may be."""
    found = await assignments.execute(actor, WorkspaceId(workspace_id))
    return AssignmentListResponse(items=[_assignment(item) for item in found])


@router.put(
    ASSIGNMENTS + "/{purpose}",
    responses=SCOPED | CONFLICTS | THROTTLED,
    summary="Choose the provider and model for a purpose",
)
async def set_assignment(
    workspace_id: UUID,
    purpose: PurposeName,
    actor: CurrentPrincipal,
    payload: AssignmentRequest,
    assign: FromDishka[SetAssignment],
) -> AssignmentResponse:
    """Admin or owner. Runs the connection test with this model first and stores nothing unless
    it passes: `422 ai_test_failed` names the outcome. `409 ai_provider_is_disabled`; `404
    ai_provider_not_found`; ten tests and saves per minute per workspace. `transcribe` (dictation)
    takes only an OpenAI or OpenAI-compatible provider (`422 ai_purpose_unsupported`), is priced
    by `usd_per_minute` instead of tokens, and its test sends one second of silence."""
    saved = await assign.execute(
        actor,
        WorkspaceId(workspace_id),
        purpose,
        provider_id=payload.provider_id,
        model=payload.model,
        max_output_tokens=payload.max_output_tokens,
        input_usd_per_mtok=payload.input_usd_per_mtok,
        output_usd_per_mtok=payload.output_usd_per_mtok,
        usd_per_minute=payload.usd_per_minute,
    )
    return _assignment(saved)


@router.delete(
    ASSIGNMENTS + "/{purpose}",
    responses=SCOPED,
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Return a purpose to the platform's model",
)
async def remove_assignment(
    workspace_id: UUID,
    purpose: PurposeName,
    actor: CurrentPrincipal,
    remove: FromDishka[RemoveAssignment],
) -> None:
    """Admin or owner. Idempotent."""
    await remove.execute(actor, WorkspaceId(workspace_id), purpose)


def _route(found: RouteDTO) -> RouteResponse:
    return RouteResponse.model_validate(found, from_attributes=True)


@router.get(
    "/workspaces/{workspace_id}/ai/routes",
    responses=REQUIRES_TOKEN | FORBIDDEN | MAY_BE_MISSING,
    summary="Whose model serves each purpose here",
)
async def list_routes(
    workspace_id: UUID, actor: CurrentPrincipal, routes: FromDishka[ListRoutes]
) -> RouteListResponse:
    """Any member. `source` is `workspace`, `platform` or `none`; `usable` is false when the
    workspace's provider is disabled, unfunded or refused its key. Never a key or a status."""
    found = await routes.execute(actor, WorkspaceId(workspace_id))
    return RouteListResponse(items=[_route(item) for item in found])


BUDGET = "/workspaces/{workspace_id}/ai/budget"
USAGE = "/workspaces/{workspace_id}/ai/usage"
PERSON_LIMIT = "/workspaces/{workspace_id}/ai/person-limit"


class BudgetRequest(BaseModel):
    monthly_usd: Decimal | None = None
    daily_usd: Decimal | None = None


class BudgetResponse(BaseModel):
    monthly_usd: Decimal | None
    daily_usd: Decimal | None
    spent_month_usd: Decimal
    spent_today_usd: Decimal
    held_usd: Decimal


class UsageLineResponse(BaseModel):
    purpose: Literal["generate", "explain", "analyze", "agent", "test", "transcribe"]
    source: Literal["workspace", "platform"]
    provider_id: UUID | None
    provider_kind: ProviderKindName | None
    model: str
    calls: int
    input_tokens: int
    output_tokens: int
    cost_usd: Decimal
    unknown_cost_calls: int
    audio_seconds: int


class PersonUsageResponse(BaseModel):
    user_id: int
    username: str | None
    calls: int
    cost_usd: Decimal
    unknown_cost_calls: int


class UsageResponse(BaseModel):
    items: list[UsageLineResponse]
    total_cost_usd: Decimal
    people: list[PersonUsageResponse]


class PersonLimitRequest(BaseModel):
    daily_usd: Decimal


class PersonLimitResponse(BaseModel):
    daily_usd: Decimal


def _budget(found: BudgetDTO) -> BudgetResponse:
    return BudgetResponse.model_validate(found, from_attributes=True)


@router.get(BUDGET, responses=SCOPED, summary="The workspace's AI budget and what it has spent")
async def get_budget(
    workspace_id: UUID, actor: CurrentPrincipal, budget: FromDishka[GetBudget]
) -> BudgetResponse:
    """Admin or owner. UTC calendar month and day; `held_usd` is what calls in flight, or lost
    before they settled, still count for. Nulls when no cap is set."""
    return _budget(await budget.execute(actor, WorkspaceId(workspace_id)))


@router.put(BUDGET, responses=SCOPED, summary="Set or remove the workspace's AI budget")
async def set_budget(
    workspace_id: UUID,
    actor: CurrentPrincipal,
    payload: BudgetRequest,
    budget: FromDishka[SetBudget],
) -> BudgetResponse:
    """Admin or owner. 0.01 to 1 000 000 dollars in whole cents; both null removes the budget. It
    counts the workspace's own providers only. `422 ai_budget_needs_cost` when an assigned model
    is neither OpenRouter nor priced. A call over the cap is `402 ai_budget_exceeded`, a model
    with no cost source `402 ai_cost_unknown`."""
    saved = await budget.execute(
        actor,
        WorkspaceId(workspace_id),
        monthly_usd=payload.monthly_usd,
        daily_usd=payload.daily_usd,
    )
    return _budget(saved)


def _usage(found: UsageDTO) -> UsageResponse:
    return UsageResponse.model_validate(found, from_attributes=True)


@router.get(USAGE, responses=SCOPED, summary="What the workspace's model calls cost")
async def get_usage(
    workspace_id: UUID,
    actor: CurrentPrincipal,
    usage: FromDishka[GetUsage],
    days: int = Query(default=DEFAULT_USAGE_DAYS, ge=MIN_USAGE_DAYS, le=MAX_USAGE_DAYS),
) -> UsageResponse:
    """Admin or owner. Calls grouped by purpose, source and model over the last `days`;
    `unknown_cost_calls` are calls whose cost could not be measured."""
    return _usage(await usage.execute(actor, WorkspaceId(workspace_id), days))


def _person_limit(found: PersonLimitDTO) -> PersonLimitResponse:
    return PersonLimitResponse(daily_usd=found.daily_usd)


@router.get(PERSON_LIMIT, responses=SCOPED, summary="Each person's daily AI spend cap here")
async def get_person_limit(
    workspace_id: UUID, actor: CurrentPrincipal, limit: FromDishka[PersonLimit]
) -> PersonLimitResponse:
    """Admin or owner. What one person may spend a UTC day on the workspace's own models for the
    assistant and dictation; 5.00 until an admin changes it, 0 is off."""
    return _person_limit(await limit.get(actor, WorkspaceId(workspace_id)))


@router.put(PERSON_LIMIT, responses=SCOPED, summary="Set each person's daily AI spend cap here")
async def set_person_limit(
    workspace_id: UUID,
    actor: CurrentPrincipal,
    payload: PersonLimitRequest,
    limit: FromDishka[PersonLimit],
) -> PersonLimitResponse:
    """Admin or owner. 0 (off) or 0.01 to 1 000 000 in whole cents (`422 validation_error` on
    `daily_usd`). A call over it is `402 ai_person_limit_reached`, which pauses the chat; the hold
    is kept in Redis and fails closed (`503 ai_allowance_unavailable`)."""
    return _person_limit(await limit.set(actor, WorkspaceId(workspace_id), payload.daily_usd))
