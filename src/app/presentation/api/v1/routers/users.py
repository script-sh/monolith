from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, Request, Response, status

from src.app.application.users.use_cases.account_lifecycle import DeactivateAccount
from src.app.application.users.use_cases.get_public_profile import GetPublicProfile
from src.app.core.config.settings import Settings
from src.app.domain.users.value_objects.user_id import UserId
from src.app.presentation.api.v1.cookies import clear_refresh_cookie
from src.app.presentation.api.v1.dependencies.auth import CurrentUser, presented_access_token
from src.app.presentation.api.v1.responses import (
    COMMON_ERRORS,
    MAY_BE_MISSING,
    REQUIRES_TOKEN,
)
from src.app.presentation.api.v1.schemas.user_schemas import (
    DeactivateRequest,
    PublicProfileResponse,
    UserResponse,
)

router = APIRouter(
    prefix="/users", tags=["users"], route_class=DishkaRoute, responses=COMMON_ERRORS
)


@router.get("/me", responses=REQUIRES_TOKEN, summary="The authenticated user")
async def read_current_user(current_user: CurrentUser) -> UserResponse:
    return UserResponse(
        id=current_user.id,
        email=current_user.email,
        username=current_user.username,
        email_verified_at=current_user.email_verified_at,
        created_at=current_user.created_at,
    )


@router.post(
    "/me/deactivate",
    responses=REQUIRES_TOKEN,
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Deactivate the account",
)
async def deactivate_account(
    request: Request,
    response: Response,
    current_user: CurrentUser,
    payload: DeactivateRequest,
    deactivate: FromDishka[DeactivateAccount],
    settings: FromDishka[Settings],
) -> None:
    """Reversible for a grace period, then a job deletes the row. Every session ends now."""
    await deactivate.execute(
        UserId(current_user.id), payload.password, presented_access_token(request)
    )
    clear_refresh_cookie(response, settings.cookies)


# Declared after /me so the literal routes win; a handle could never be "me" anyway,
# since it is reserved.
@router.get("/{username}", responses=MAY_BE_MISSING, summary="A user's public profile")
async def read_public_profile(
    username: str, get_profile: FromDishka[GetPublicProfile]
) -> PublicProfileResponse:
    """The shareable page behind /u/<username>, which the frontend routes to this."""
    profile = await get_profile.execute(username)
    return PublicProfileResponse(username=profile.username, joined_at=profile.joined_at)
