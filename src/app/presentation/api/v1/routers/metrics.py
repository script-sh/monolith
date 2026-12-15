"""Machine metrics (`MACHINE_INSIGHT_PLAN` 3.2): series with gaps, a summary, sparklines."""

from datetime import date, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, Query
from pydantic import BaseModel

from src.app.application.fleet.metrics import MetricsView
from src.app.domain.fleet.availability import MAX_DAYS
from src.app.domain.fleet.metrics import MAX_SPARKLINE_MACHINES, Metric, Range
from src.app.presentation.api.v1.dependencies.auth import CurrentPrincipal
from src.app.presentation.api.v1.responses import COMMON_ERRORS, FORBIDDEN, MAY_BE_MISSING

router = APIRouter(tags=["metrics"], route_class=DishkaRoute, responses=COMMON_ERRORS)

_GROUPS = ("cpu", "memory", "disk_io", "net", "load", "disks")
_DEFAULT_FIELDS = "cpu,memory,disk_io,net,load,disks"


class MetricsPointResponse(BaseModel):
    at: datetime
    values: dict[str, float | None] | None


class DiskSeriesResponse(BaseModel):
    mount: str
    points: list[MetricsPointResponse]


class MetricsSeriesResponse(BaseModel):
    range: Range
    step_seconds: int
    points: list[MetricsPointResponse]
    disks: list[DiskSeriesResponse]


class MetricSummaryResponse(BaseModel):
    avg: float | None
    p95: float | None
    max: float | None


class MetricsSummaryResponse(BaseModel):
    range: Range
    metrics: dict[str, MetricSummaryResponse]


class SparklinesResponse(BaseModel):
    metric: Metric
    step_seconds: int
    series: dict[UUID, list[float | None]]


class DayAvailabilityResponse(BaseModel):
    day: date
    up_percent: float | None


class DiskForecastResponse(BaseModel):
    mount: str
    outlook: Literal["filling", "steady", "unclear", "not_enough_data"]
    used_percent: float | None
    slope_per_day: float | None
    r_squared: float | None
    days_until_full: float | None
    full_at: datetime | None


class ForecastResponse(BaseModel):
    disks: list[DiskForecastResponse]


class AvailabilityResponse(BaseModel):
    days: list[DayAvailabilityResponse]
    overall_percent: float | None


def _points(points: list[Any]) -> list[MetricsPointResponse]:
    return [MetricsPointResponse(at=point.at, values=point.values) for point in points]


@router.get(
    "/machines/{machine_id}/metrics",
    responses={**FORBIDDEN, **MAY_BE_MISSING},
    summary="A machine's load over time, gaps as null points",
)
async def machine_metrics(
    machine_id: UUID,
    actor: CurrentPrincipal,
    view: FromDishka[MetricsView],
    range_: Annotated[Range, Query(alias="range")] = "24h",
    fields: Annotated[str, Query(max_length=100)] = _DEFAULT_FIELDS,
) -> MetricsSeriesResponse:
    """`fields` is a comma-separated subset of cpu, memory, disk_io, net, load, disks; unknown
    names are ignored. A point whose `values` is null is a gap: no heartbeat covered it."""
    groups = frozenset(part for part in fields.split(",") if part in _GROUPS)
    series = await view.series(actor, machine_id, range_, groups)
    return MetricsSeriesResponse(
        range=range_,
        step_seconds=series.step_seconds,
        points=_points(series.points),
        disks=[
            DiskSeriesResponse(mount=disk.mount, points=_points(disk.points))
            for disk in series.disks
        ],
    )


@router.get(
    "/machines/{machine_id}/metrics/summary",
    responses={**FORBIDDEN, **MAY_BE_MISSING},
    summary="Average, 95th percentile and peak of a machine's load",
)
async def machine_metrics_summary(
    machine_id: UUID,
    actor: CurrentPrincipal,
    view: FromDishka[MetricsView],
    range_: Annotated[Range, Query(alias="range")] = "24h",
) -> MetricsSummaryResponse:
    found = await view.summary(actor, machine_id, range_)
    return MetricsSummaryResponse(
        range=range_,
        metrics={
            name: MetricSummaryResponse(avg=item.avg, p95=item.p95, max=item.max)
            for name, item in found.items()
        },
    )


@router.get(
    "/fleet/metrics/sparklines",
    responses=FORBIDDEN,
    summary="Forty-eight half-hour points over a day, for up to 100 machines",
)
async def fleet_sparklines(
    actor: CurrentPrincipal,
    view: FromDishka[MetricsView],
    workspace_id: UUID,
    machine_ids: Annotated[list[UUID], Query(max_length=MAX_SPARKLINE_MACHINES)],
    metric: Literal["cpu", "memory", "net", "disk_io"] = "cpu",
) -> SparklinesResponse:
    """Machines outside the workspace are left out of the answer, never reported as missing."""
    found = await view.sparklines(actor, workspace_id, machine_ids, metric)
    return SparklinesResponse(metric=metric, step_seconds=1800, series=found)


@router.get(
    "/machines/{machine_id}/availability",
    responses={**FORBIDDEN, **MAY_BE_MISSING},
    summary="The share of each day a machine was reporting",
)
async def machine_availability(
    machine_id: UUID,
    actor: CurrentPrincipal,
    view: FromDishka[MetricsView],
    days: Annotated[int, Query(ge=1, le=MAX_DAYS)] = MAX_DAYS,
) -> AvailabilityResponse:
    """A five-minute bucket with a sample counts as up. A day before the machine enrolled, or a day
    not started, is `null`, never 0. UTC days; the oldest first."""
    found = await view.availability(actor, machine_id, days)
    return AvailabilityResponse(
        days=[
            DayAvailabilityResponse(day=item.day, up_percent=item.up_percent) for item in found.days
        ],
        overall_percent=found.overall_percent,
    )


@router.get(
    "/machines/{machine_id}/forecast",
    responses={**FORBIDDEN, **MAY_BE_MISSING},
    summary="When each disk of a machine will be full",
)
async def machine_forecast(
    machine_id: UUID, actor: CurrentPrincipal, view: FromDishka[MetricsView]
) -> ForecastResponse:
    """A least-squares line through the hourly maximum of the last week. `filling` carries the days
    left and the date; `steady` is flat or more than a year away; `unclear` rises but the line does
    not explain the data (R² under 0.8) and so gets no date; `not_enough_data` is under 48 hours."""
    found = await view.forecasts(actor, machine_id)
    return ForecastResponse(
        disks=[
            DiskForecastResponse(
                mount=mount,
                outlook=item.outlook,
                used_percent=item.used_percent,
                slope_per_day=item.slope_per_day,
                r_squared=item.r_squared,
                days_until_full=item.days_until_full,
                full_at=item.full_at,
            )
            for mount, item in found.items()
        ]
    )
