from uuid import UUID

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter

from src.app.application.playbooks.use_cases.read_playbooks import GetVersion
from src.app.domain.playbooks.value_objects.identifiers import VersionId
from src.app.domain.users.value_objects.user_id import UserId
from src.app.presentation.api.v1.dependencies.auth import CurrentUser
from src.app.presentation.api.v1.responses import (
    COMMON_ERRORS,
    FORBIDDEN,
    MAY_BE_MISSING,
    REQUIRES_TOKEN,
)
from src.app.presentation.api.v1.routers.playbooks import version_response
from src.app.presentation.api.v1.schemas.playbook_schemas import VersionResponse

router = APIRouter(
    prefix="/versions", tags=["playbooks"], route_class=DishkaRoute, responses=COMMON_ERRORS
)


@router.get(
    "/{version_id}",
    responses=REQUIRES_TOKEN | FORBIDDEN | MAY_BE_MISSING,
    summary="One version, addressed by its own id",
)
async def read_version(
    version_id: UUID,
    current_user: CurrentUser,
    version: FromDishka[GetVersion],
) -> VersionResponse:
    """Flat rather than nested under the playbook, so there is no "what if the pair does not
    match" branch to get wrong - and symmetric with how the pull URL will address it.

    It shares an id with that future endpoint and nothing else: this one is owner-only, that
    one will be an unauthenticated capability link. They must not be unified later.
    """
    return version_response(await version.execute(UserId(current_user.id), VersionId(version_id)))
