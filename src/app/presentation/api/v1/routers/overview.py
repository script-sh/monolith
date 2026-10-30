from datetime import datetime
from uuid import UUID

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter
from pydantic import BaseModel

from src.app.application.playbooks.use_cases.get_overview import GetOverview
from src.app.presentation.api.v1.dependencies.auth import CurrentPrincipal
from src.app.presentation.api.v1.dependencies.scope import WorkspaceFilter, workspace_scope
from src.app.presentation.api.v1.responses import COMMON_ERRORS, FORBIDDEN, REQUIRES_TOKEN
from src.app.presentation.api.v1.schemas.playbook_schemas import PullsResponse

router = APIRouter(
    prefix="/overview", tags=["playbooks"], route_class=DishkaRoute, responses=COMMON_ERRORS
)


class PlaybookPullsResponse(BaseModel):
    id: UUID
    title: str
    count: int


class RecentPlaybookResponse(BaseModel):
    id: UUID
    title: str
    updated_at: datetime


class OverviewResponse(BaseModel):
    playbooks: int
    private: int
    versions: int
    tags: int
    pulls: PullsResponse
    # Only playbooks pulled at least once, most first; at most five.
    most_pulled: list[PlaybookPullsResponse]
    recently_updated: list[RecentPlaybookResponse]


@router.get("", responses=REQUIRES_TOKEN | FORBIDDEN, summary="A workspace at a glance")
async def read_overview(
    actor: CurrentPrincipal, overview: FromDishka[GetOverview], workspace: WorkspaceFilter = None
) -> OverviewResponse:
    """Counts over playbooks that are not deleted. Pull counts include revoked versions, as on
    every playbook shape."""
    found = await overview.execute(actor, workspace_scope(workspace))
    return OverviewResponse(
        playbooks=found.playbooks,
        private=found.private,
        versions=found.versions,
        tags=found.tags,
        pulls=PullsResponse(count=found.pulls.count, last_pulled_at=found.pulls.last_pulled_at),
        most_pulled=[
            PlaybookPullsResponse(id=row.id, title=row.title, count=row.count)
            for row in found.most_pulled
        ],
        recently_updated=[
            RecentPlaybookResponse(id=row.id, title=row.title, updated_at=row.updated_at)
            for row in found.recently_updated
        ],
    )
