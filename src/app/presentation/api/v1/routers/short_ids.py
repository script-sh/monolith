from typing import Annotated
from uuid import UUID

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, Path
from pydantic import BaseModel

from src.app.application.playbooks.use_cases.resolve_short_id import ResolveShortId
from src.app.domain.playbooks.value_objects.short_id import ShortId
from src.app.presentation.api.v1.dependencies.auth import CurrentPrincipal
from src.app.presentation.api.v1.responses import COMMON_ERRORS, MAY_BE_MISSING, REQUIRES_TOKEN

router = APIRouter(
    prefix="/short-ids", tags=["playbooks"], route_class=DishkaRoute, responses=COMMON_ERRORS
)


class ShortIdResponse(BaseModel):
    short_id: str
    playbook_id: UUID
    # Set when the short id is a version's (a pinned link); null when it is the playbook's,
    # whose current version the caller then reads from `GET /playbooks/{playbook_id}`.
    version_id: UUID | None


@router.get(
    "/{short_id}",
    responses=REQUIRES_TOKEN | MAY_BE_MISSING,
    summary="Which playbook or version a short id names",
)
async def resolve_short_id(
    short_id: Annotated[str, Path(pattern=r"^[0-9A-Za-z]{8}$")],
    actor: CurrentPrincipal,
    resolve: FromDishka[ResolveShortId],
) -> ShortIdResponse:
    """For a member of the playbook's workspace; anybody else, and a deleted playbook, gets
    `404 short_id_not_found`, the same as an id nothing has."""
    target = await resolve.execute(actor, ShortId(short_id))
    return ShortIdResponse(
        short_id=target.short_id, playbook_id=target.playbook_id, version_id=target.version_id
    )
