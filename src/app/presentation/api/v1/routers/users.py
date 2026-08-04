from dishka.integrations.fastapi import DishkaRoute
from fastapi import APIRouter

from src.app.presentation.api.v1.dependencies.auth import CurrentUser
from src.app.presentation.api.v1.schemas.user_schemas import UserResponse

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
