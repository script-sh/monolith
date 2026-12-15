"""What changed on a machine, and on the fleet (`MACHINE_INSIGHT_PLAN` 9.4)."""

from dataclasses import asdict
from datetime import date, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, Query
from pydantic import BaseModel

from src.app.application.fleet.changes import ChangePage, FleetChanges, MachineChanges
from src.app.domain.workspaces.value_objects import WorkspaceId
from src.app.presentation.api.v1.dependencies.auth import CurrentPrincipal
from src.app.presentation.api.v1.responses import COMMON_ERRORS, FORBIDDEN, MAY_BE_MISSING

router = APIRouter(tags=["changes"], route_class=DishkaRoute, responses=COMMON_ERRORS)

Attribution = Literal["managed", "managed_indirect", "unmanaged"]
Kinds = Annotated[list[str] | None, Query(max_length=20)]
Cursor = Annotated[int | None, Query(ge=1)]
Since = Annotated[datetime | None, Query()]


class ChangeResponse(BaseModel):
    id: int
    machine_id: UUID
    at: datetime
    since: datetime | None
    kind: str
    subject: str
    before: dict[str, Any] | None
    after: dict[str, Any] | None
    attribution: str
    job_id: UUID | None
    version_id: UUID | None
    approved_by: int | None
    severity: str


class ChangesResponse(BaseModel):
    items: list[ChangeResponse]
    next_cursor: int | None


class CalendarDayResponse(BaseModel):
    day: date
    managed: int
    unmanaged: int


class CalendarResponse(BaseModel):
    days: list[CalendarDayResponse]


def _response(page: ChangePage) -> ChangesResponse:
    return ChangesResponse(
        items=[ChangeResponse(**asdict(item)) for item in page.items],
        next_cursor=page.next_cursor,
    )


@router.get(
    "/machines/{machine_id}/changes",
    responses=FORBIDDEN | MAY_BE_MISSING,
    summary="What changed on a machine between scans",
)
async def machine_changes(
    machine_id: UUID,
    actor: CurrentPrincipal,
    changes: FromDishka[MachineChanges],
    since: Since = None,
    kinds: Kinds = None,
    attribution: Attribution | None = None,
    cursor: Cursor = None,
) -> ChangesResponse:
    """Newest first, 50 a page; pass `next_cursor` as `cursor` for the next. `at` is when the scan
    that saw the change ran and `since` the scan before it: the change happened somewhere between.
    `managed` is named by a playbook run in that interval, `managed_indirect` follows a run that
    ended within 15 minutes of the scan without naming it, everything else is `unmanaged`."""
    return _response(
        await changes.of(
            actor,
            machine_id,
            since=since,
            kinds=kinds or [],
            attribution=attribution,
            cursor=cursor,
        )
    )


@router.get(
    "/workspaces/{workspace_id}/changes",
    responses=FORBIDDEN,
    summary="The change feed of the whole fleet",
)
async def fleet_changes(
    workspace_id: UUID,
    actor: CurrentPrincipal,
    changes: FromDishka[FleetChanges],
    since: Since = None,
    kinds: Kinds = None,
    attribution: Attribution | None = None,
    cursor: Cursor = None,
) -> ChangesResponse:
    return _response(
        await changes.of(
            actor,
            WorkspaceId(workspace_id),
            since=since,
            kinds=kinds or [],
            attribution=attribution,
            cursor=cursor,
        )
    )


@router.get(
    "/workspaces/{workspace_id}/changes/calendar",
    responses=FORBIDDEN,
    summary="Changes per day, managed and not",
)
async def changes_calendar(
    workspace_id: UUID,
    actor: CurrentPrincipal,
    changes: FromDishka[FleetChanges],
    days: Annotated[int, Query(ge=1, le=365)] = 365,
) -> CalendarResponse:
    """Only days with changes appear; `managed` counts `managed` and `managed_indirect`."""
    found = await changes.calendar(actor, WorkspaceId(workspace_id), days)
    return CalendarResponse(
        days=[
            CalendarDayResponse(day=d.day, managed=d.managed, unmanaged=d.unmanaged) for d in found
        ]
    )
