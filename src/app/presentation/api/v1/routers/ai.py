from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, status
from pydantic import BaseModel, Field

from src.app.application.ai.providers import (
    AddProvider,
    ChangeProvider,
    ListProviders,
    ProviderDTO,
    RemoveProvider,
    TestProvider,
)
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

ProviderKindName = Literal["openrouter", "openai", "anthropic", "openai_compatible"]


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
