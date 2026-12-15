"""Machine metrics (`MACHINE_INSIGHT_PLAN` 3.2): stored on the heartbeat, rolled up by the worker,
read as series with explicit gaps."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from src.app.application.common.policies.access_policy import Permission, assert_can
from src.app.core.logging.logger import get_logger
from src.app.domain.fleet.availability import Availability, availability
from src.app.domain.fleet.errors import MachineNotFoundError
from src.app.domain.fleet.forecast import DiskForecast, forecast
from src.app.domain.fleet.metrics import (
    GROUP_FIELDS,
    MAX_SPARKLINE_MACHINES,
    RANGES,
    DiskSeries,
    MetricsSample,
    MetricSummary,
    Series,
    SeriesPoint,
)

if TYPE_CHECKING:
    import uuid

    from src.app.application.common.policies.access_policy import Principal
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.domain.fleet.machine import Machine, MachineRepository
    from src.app.domain.fleet.metrics import MetricsStore

logger = get_logger(__name__)

RAW_GAP_AFTER_BEATS = 3


def parse_sample(raw: dict[str, Any] | None, machine_id: uuid.UUID) -> MetricsSample | None:
    if raw is None:
        return None
    try:
        return MetricsSample.model_validate(raw)
    except ValidationError:
        logger.warning("an invalid metrics sample of machine %s was dropped", machine_id)
        return None


async def record_metrics(
    store: MetricsStore, machine: Machine, raw: dict[str, Any] | None, at: datetime
) -> None:
    sample = parse_sample(raw, machine.id)
    if sample is not None:
        await store.record(machine.id, machine.workspace_id.value, sample, at)


class RollupMetrics:
    def __init__(self, store: MetricsStore, unit_of_work: UnitOfWork) -> None:
        self._store = store
        self._unit_of_work = unit_of_work

    async def execute(self, now: datetime | None = None) -> int:
        rolled = await self._store.rollup(now or datetime.now(UTC))
        await self._unit_of_work.commit()
        return rolled


class MaintainMetrics:
    def __init__(self, store: MetricsStore, unit_of_work: UnitOfWork, rollup_days: int) -> None:
        self._store = store
        self._unit_of_work = unit_of_work
        self._rollup_days = rollup_days

    async def execute(self) -> None:
        await self._store.maintain(self._rollup_days)
        await self._unit_of_work.commit()


@dataclass(frozen=True, slots=True)
class MetricsView:
    machines: MachineRepository
    store: MetricsStore

    async def _machine(self, actor: Principal, machine_id: uuid.UUID) -> Machine:
        found = await self.machines.get(machine_id)
        if found is None:
            raise MachineNotFoundError
        assert_can(actor, found.machine.workspace_id, Permission.VIEW)
        return found.machine

    async def series(
        self,
        actor: Principal,
        machine_id: uuid.UUID,
        range_: str,
        groups: frozenset[str],
        now: datetime | None = None,
    ) -> Series:
        await self._machine(actor, machine_id)
        at = now or datetime.now(UTC)
        spec = RANGES[range_]
        rows, disks = await self.store.series(machine_id, spec, groups, at)
        wanted = [name for group in groups if group in GROUP_FIELDS for name in GROUP_FIELDS[group]]
        if spec.raw:
            points = _raw_points(rows, spec.step_seconds)
        else:
            points = _binned_points(rows, spec.step_seconds, at - spec.span, at, wanted)
        return Series(
            range=range_,
            step_seconds=spec.step_seconds,
            points=points,
            disks=[
                DiskSeries(
                    mount,
                    _binned_points(
                        [(when, {"used_percent": value}) for when, value in found],
                        spec.step_seconds,
                        at - spec.span,
                        at,
                        ["used_percent"],
                    ),
                )
                for mount, found in sorted(disks.items())
            ],
        )

    async def summary(
        self, actor: Principal, machine_id: uuid.UUID, range_: str
    ) -> dict[str, MetricSummary]:
        await self._machine(actor, machine_id)
        return await self.store.summary(machine_id, RANGES[range_], datetime.now(UTC))

    async def forecasts(
        self, actor: Principal, machine_id: uuid.UUID, now: datetime | None = None
    ) -> dict[str, DiskForecast]:
        await self._machine(actor, machine_id)
        at = now or datetime.now(UTC)
        found = await self.store.disk_hourly(machine_id, at - timedelta(days=7))
        return {mount: forecast(hourly, at) for mount, hourly in sorted(found.items())}

    async def availability(
        self, actor: Principal, machine_id: uuid.UUID, days: int, now: datetime | None = None
    ) -> Availability:
        machine = await self._machine(actor, machine_id)
        at = now or datetime.now(UTC)
        first = datetime.combine((at - timedelta(days=days - 1)).date(), time.min, UTC)
        counts = await self.store.buckets_per_day(machine_id, first)
        return availability(counts, machine.enrolled_at, at, days)

    async def sparklines(
        self, actor: Principal, workspace_id: uuid.UUID, machine_ids: list[uuid.UUID], metric: str
    ) -> dict[uuid.UUID, list[float | None]]:
        from src.app.domain.workspaces.value_objects import WorkspaceId

        assert_can(actor, WorkspaceId(workspace_id), Permission.VIEW)
        owned: list[uuid.UUID] = []
        for machine_id in dict.fromkeys(machine_ids[:MAX_SPARKLINE_MACHINES]):
            found = await self.machines.get(machine_id)
            if found is not None and found.machine.workspace_id.value == workspace_id:
                owned.append(machine_id)
        if not owned:
            return {}
        return await self.store.sparklines(owned, metric, datetime.now(UTC))


def _raw_points(
    rows: list[tuple[datetime, dict[str, Any]]], step_seconds: int
) -> list[SeriesPoint]:
    points: list[SeriesPoint] = []
    gap = timedelta(seconds=step_seconds * RAW_GAP_AFTER_BEATS)
    previous: datetime | None = None
    for when, values in rows:
        if previous is not None and when - previous > gap:
            points.append(SeriesPoint(previous + timedelta(seconds=step_seconds), None))
        points.append(SeriesPoint(when, values))
        previous = when
    return points


def _binned_points(
    rows: list[tuple[datetime, dict[str, Any]]],
    step_seconds: int,
    start: datetime,
    end: datetime,
    names: list[str],
) -> list[SeriesPoint]:
    present = {int(when.timestamp()): values for when, values in rows}
    first = (math.floor(start.timestamp() / step_seconds) + 1) * step_seconds
    last = math.floor(end.timestamp() / step_seconds) * step_seconds
    points: list[SeriesPoint] = []
    for slot in range(first, last + 1, step_seconds):
        values = present.get(slot)
        if values is None and slot == last:
            continue
        when = datetime.fromtimestamp(slot, UTC)
        if values is None:
            points.append(SeriesPoint(when, None))
        else:
            points.append(SeriesPoint(when, {name: values.get(name) for name in names}))
    return points
