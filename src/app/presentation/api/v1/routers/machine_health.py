"""Machine and fleet health (`MACHINE_INSIGHT_PLAN` 7.2)."""

from datetime import date, datetime
from typing import Annotated
from uuid import UUID

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, Query
from pydantic import BaseModel

from src.app.application.fleet.health import FleetHealth, MachineHealth
from src.app.domain.workspaces.value_objects import WorkspaceId
from src.app.presentation.api.v1.dependencies.auth import CurrentPrincipal
from src.app.presentation.api.v1.responses import COMMON_ERRORS, FORBIDDEN, MAY_BE_MISSING

router = APIRouter(tags=["health"], route_class=DishkaRoute, responses=COMMON_ERRORS)

Days = Annotated[int, Query(ge=1, le=90)]


class DeductionResponse(BaseModel):
    check: str
    category: str
    points: int
    evidence: str


class MachineHealthResponse(BaseModel):
    score: int | None
    grade: str
    categories: dict[str, int]
    deductions: list[DeductionResponse]
    coverage: float
    computed_at: datetime


class DayResponse(BaseModel):
    day: date
    score: int
    categories: dict[str, int]


class MachineHealthHistoryResponse(BaseModel):
    days: list[DayResponse]


class WorstResponse(BaseModel):
    machine_id: UUID
    name: str
    score: int


class FleetHealthResponse(BaseModel):
    machines: int
    scored: int
    average: int | None
    grades: dict[str, int]
    categories: dict[str, int]
    worst: list[WorstResponse]
    trend: list[DayResponse]


@router.get(
    "/machines/{machine_id}/health",
    responses=FORBIDDEN | MAY_BE_MISSING,
    summary="The health score of a machine and what lowers it",
)
async def machine_health(
    machine_id: UUID, actor: CurrentPrincipal, health: FromDishka[MachineHealth]
) -> MachineHealthResponse:
    """Read from the inputs held now. A silent machine has `score: null` and grade `unknown`;
    a check whose input is missing deducts nothing and lowers `coverage`."""
    view = await health.current(actor, machine_id)
    return MachineHealthResponse(
        score=view.health.score,
        grade=view.health.grade,
        categories=view.health.categories,
        deductions=[
            DeductionResponse(
                check=item.check,
                category=item.category,
                points=item.points,
                evidence=item.evidence,
            )
            for item in view.health.deductions
        ],
        coverage=view.health.coverage,
        computed_at=view.computed_at,
    )


@router.get(
    "/machines/{machine_id}/health/history",
    responses=FORBIDDEN | MAY_BE_MISSING,
    summary="One score per day",
)
async def machine_health_history(
    machine_id: UUID,
    actor: CurrentPrincipal,
    health: FromDishka[MachineHealth],
    days: Days = 30,
) -> MachineHealthHistoryResponse:
    found = await health.history(actor, machine_id, days)
    return MachineHealthHistoryResponse(
        days=[DayResponse(day=d.day, score=d.score, categories=d.categories) for d in found]
    )


@router.get(
    "/workspaces/{workspace_id}/health",
    responses=FORBIDDEN,
    summary="Health across the fleet",
)
async def fleet_health(
    workspace_id: UUID,
    actor: CurrentPrincipal,
    health: FromDishka[FleetHealth],
    days: Days = 30,
) -> FleetHealthResponse:
    """Every machine weighs the same; at most 200 machines are read. `worst` holds the five
    lowest scores, `trend` the average per day."""
    view = await health.of(actor, WorkspaceId(workspace_id), days)
    return FleetHealthResponse(
        machines=view.machines,
        scored=view.scored,
        average=view.average,
        grades=view.grades,
        categories=view.categories,
        worst=[WorstResponse(machine_id=i, name=n, score=s) for i, n, s in view.worst],
        trend=[DayResponse(day=d.day, score=d.score, categories=d.categories) for d in view.trend],
    )
