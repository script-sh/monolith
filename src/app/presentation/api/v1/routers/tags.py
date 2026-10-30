from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter

from src.app.application.playbooks.use_cases.read_playbooks import ListTags
from src.app.domain.users.value_objects.user_id import UserId
from src.app.presentation.api.v1.dependencies.auth import CurrentUser
from src.app.presentation.api.v1.responses import COMMON_ERRORS, REQUIRES_TOKEN
from src.app.presentation.api.v1.schemas.playbook_schemas import (
    TagCountResponse,
    TagListResponse,
)

# Its own prefix rather than `/playbooks/tags`, which `/playbooks/{playbook_id}` would claim.
router = APIRouter(
    prefix="/tags", tags=["playbooks"], route_class=DishkaRoute, responses=COMMON_ERRORS
)


@router.get("", responses=REQUIRES_TOKEN, summary="The caller's tags, with how many use each")
async def list_tags(current_user: CurrentUser, tags: FromDishka[ListTags]) -> TagListResponse:
    """Alphabetical, counting playbooks that are not deleted. For filter chips: pass one back as
    `GET /playbooks?tag=`."""
    rows = await tags.execute(UserId(current_user.id))
    return TagListResponse(items=[TagCountResponse(tag=row.tag, count=row.count) for row in rows])
