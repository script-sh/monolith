from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter

from src.app.application.users.use_cases.get_public_profile import GetPublicProfile
from src.app.presentation.api.v1.dependencies.auth import CurrentUser
from src.app.presentation.api.v1.schemas.user_schemas import (
    PublicProfileResponse,
    UserResponse,
)

router = APIRouter(prefix="/users", tags=["users"], route_class=DishkaRoute)


@router.get("/me", summary="The authenticated user")
async def read_current_user(current_user: CurrentUser) -> UserResponse:
    return UserResponse(
        id=current_user.id,
        email=current_user.email,
        username=current_user.username,
        email_verified_at=current_user.email_verified_at,
        created_at=current_user.created_at,
    )


# Declared after /me so the literal route wins; a handle could never be "me" anyway,
# since it is reserved.
@router.get("/{username}", summary="A user's public profile")
async def read_public_profile(
    username: str, get_profile: FromDishka[GetPublicProfile]
) -> PublicProfileResponse:
    """The shareable page behind /u/<username>, which the frontend routes to this."""
    profile = await get_profile.execute(username)
    return PublicProfileResponse(username=profile.username, joined_at=profile.joined_at)
