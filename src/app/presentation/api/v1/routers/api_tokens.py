from datetime import datetime

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, Request, status
from pydantic import BaseModel, Field

from src.app.application.users.use_cases.api_tokens import (
    MAX_NAME_LENGTH,
    ApiTokenDTO,
    CreateApiToken,
    ListApiTokens,
    RevokeApiToken,
)
from src.app.core.config.settings import Settings
from src.app.domain.users.value_objects.user_id import UserId
from src.app.presentation.api.client_ip import resolve_client_ip
from src.app.presentation.api.v1.dependencies.auth import CurrentUser
from src.app.presentation.api.v1.responses import (
    COMMON_ERRORS,
    CONFLICTS,
    MAY_BE_MISSING,
    REQUIRES_REAUTH,
    REQUIRES_TOKEN,
    THROTTLED,
)
from src.app.presentation.api.v1.schemas.auth_schemas import ReauthenticationRequest

router = APIRouter(
    prefix="/users/me/tokens", tags=["users"], route_class=DishkaRoute, responses=COMMON_ERRORS
)


class ApiTokenRequest(ReauthenticationRequest):
    name: str = Field(min_length=1, max_length=MAX_NAME_LENGTH)


class ApiTokenResponse(BaseModel):
    id: int
    name: str
    # The first characters, for telling tokens apart. Never enough to use.
    prefix: str
    created_at: datetime
    last_used_at: datetime | None
    revoked_at: datetime | None


class CreatedApiTokenResponse(ApiTokenResponse):
    # Shown once. Only its hash is stored, so it cannot be shown again.
    token: str


class ApiTokenListResponse(BaseModel):
    items: list[ApiTokenResponse]


def _response(token: ApiTokenDTO) -> ApiTokenResponse:
    return ApiTokenResponse(
        id=token.id,
        name=token.name,
        prefix=token.prefix,
        created_at=token.created_at,
        last_used_at=token.last_used_at,
        revoked_at=token.revoked_at,
    )


@router.get("", responses=REQUIRES_TOKEN, summary="The caller's access tokens")
async def list_tokens(
    current_user: CurrentUser, tokens: FromDishka[ListApiTokens]
) -> ApiTokenListResponse:
    """Newest first, revoked ones included. The secret is never returned here."""
    return ApiTokenListResponse(
        items=[_response(token) for token in await tokens.execute(UserId(current_user.id))]
    )


@router.post(
    "",
    responses=REQUIRES_REAUTH | CONFLICTS | THROTTLED,
    status_code=status.HTTP_201_CREATED,
    summary="Create an access token for pulling private playbooks",
)
async def create_token(
    request: Request,
    current_user: CurrentUser,
    payload: ApiTokenRequest,
    create: FromDishka[CreateApiToken],
    settings: FromDishka[Settings],
) -> CreatedApiTokenResponse:
    """`token` is in this response and nowhere else, ever. Send it as `Authorization: Bearer` on
    `/pull`. It opens the caller's own playbooks only, and a deny rule still wins over it. D22:
    `password` (or `code` for an account without one) is required - `403
    reauthentication_required`, `401 invalid_credentials` for a wrong proof."""
    created = await create.execute(
        UserId(current_user.id),
        payload.name,
        password=payload.password,
        code=payload.code,
        client_ip=resolve_client_ip(request, settings.platform.trusted_proxy_hops),
    )
    return CreatedApiTokenResponse(**_response(created.token).model_dump(), token=created.secret)


@router.delete(
    "/{token_id}",
    responses=REQUIRES_TOKEN | MAY_BE_MISSING,
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Revoke an access token",
)
async def revoke_token(
    token_id: int, current_user: CurrentUser, revoke: FromDishka[RevokeApiToken]
) -> None:
    """Takes effect on the next pull."""
    await revoke.execute(UserId(current_user.id), token_id)
