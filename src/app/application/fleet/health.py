"""Machine health (`MACHINE_INSIGHT_PLAN` 7.2): read from the inputs the platform already holds,
never stored as a number that could go stale; the task keeps one snapshot per machine per day for
the trend."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Any, ClassVar, Final

from src.app.application.common.policies.access_policy import Permission, assert_can
from src.app.application.common.ports.task_queue import PermanentTaskError, Task
from src.app.application.common.tasks import Registration, TaskPolicy
from src.app.domain.fleet.errors import MachineNotFoundError
from src.app.domain.fleet.health import (
    DailyHealth,
    Finding,
    Health,
    HealthInputs,
    HealthStore,
    assess,
)
from src.app.domain.fleet.machine import Machine, MachineQuery
from src.app.domain.fleet.metrics import RANGES

if TYPE_CHECKING:
    from src.app.application.common.policies.access_policy import Principal
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.domain.fleet.inventory import InventoryStore
    from src.app.domain.fleet.machine import MachineRepository
    from src.app.domain.fleet.metrics import MetricsStore
    from src.app.domain.fleet.recommendations import RecommendationStore
    from src.app.domain.workspaces.value_objects import WorkspaceId

MACHINES_PER_FLEET: Final = 200
WORST: Final = 5
MAX_HISTORY_DAYS: Final = 90


class HealthTask(Task):
    kind: ClassVar[str] = "fleet.health"

    machine_id: uuid.UUID


@dataclass(frozen=True, slots=True)
class MachineHealthView:
    machine_id: uuid.UUID
    health: Health
    computed_at: datetime


@dataclass(frozen=True, slots=True)
class FleetHealthView:
    machines: int
    scored: int
    average: int | None
    grades: dict[str, int]
    categories: dict[str, int]
    worst: list[tuple[uuid.UUID, str, int]]
    trend: list[DailyHealth]


def _failed_units(facts: dict[str, Any] | None) -> int | None:
    services = (facts or {}).get("services") or []
    states = [item.get("failed") for item in services if item.get("failed") is not None]
    return sum(1 for failed in states if failed) if states else None


def _disk_used(facts: dict[str, Any] | None) -> float | None:
    used = [
        (1 - disk["free_mb"] / disk["size_mb"]) * 100
        for disk in (facts or {}).get("disks") or []
        if disk.get("size_mb")
    ]
    return max(used) if used else None


class HealthReader:
    def __init__(
        self,
        machines: MachineRepository,
        inventories: InventoryStore,
        recommendations: RecommendationStore,
        metrics: MetricsStore,
        store: HealthStore,
    ) -> None:
        self._machines = machines
        self._inventories = inventories
        self._recommendations = recommendations
        self._metrics = metrics
        self._store = store

    async def of(
        self, machine: Machine, last_check: str | None, now: datetime
    ) -> MachineHealthView:
        assert machine.id is not None
        facts = await self._machines.facts_of(machine)
        findings: tuple[Finding, ...] | None = None
        if await self._inventories.get(machine.id) is not None:
            found = await self._recommendations.of_machine(
                machine.id, None, include_dismissed=False
            )
            findings = tuple(Finding(item.rule, item.group) for item in found)
        summary = await self._metrics.summary(machine.id, RANGES["24h"], now)
        cpu, memory = summary.get("cpu"), summary.get("memory")
        inputs = HealthInputs(
            online=machine.online(now),
            findings=findings,
            failed_units=_failed_units(facts),
            disk_used_percent=_disk_used(facts),
            memory_p95=memory.p95 if memory else None,
            cpu_p95=cpu.p95 if cpu else None,
            last_check=last_check,
        )
        return MachineHealthView(machine.id, assess(inputs), now)

    async def last_check(self, machine_id: uuid.UUID) -> str | None:
        return (await self._store.last_checks([machine_id])).get(machine_id)


class HealthHandler:
    def __init__(
        self,
        machines: MachineRepository,
        reader: HealthReader,
        store: HealthStore,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._machines = machines
        self._reader = reader
        self._store = store
        self._unit_of_work = unit_of_work

    async def handle(self, task: Task) -> None:
        if not isinstance(task, HealthTask):
            raise PermanentTaskError(task.kind)
        found = await self._machines.get(task.machine_id)
        if found is None or found.machine.revoked_at is not None:
            await self._unit_of_work.rollback()
            return
        now = datetime.now(UTC)
        view = await self._reader.of(
            found.machine, await self._reader.last_check(task.machine_id), now
        )
        if view.health.score is not None:
            await self._store.record_day(
                task.machine_id, found.machine.workspace_id.value, now.date(), view.health
            )
        await self._unit_of_work.commit()


HEALTH = Registration(HealthTask, HealthHandler, TaskPolicy())


class MachineHealth:
    def __init__(self, machines: MachineRepository, reader: HealthReader, store: HealthStore):
        self._machines = machines
        self._reader = reader
        self._store = store

    async def current(self, actor: Principal, machine_id: uuid.UUID) -> MachineHealthView:
        found = await self._machines.get(machine_id)
        if found is None:
            raise MachineNotFoundError
        assert_can(actor, found.machine.workspace_id, Permission.VIEW)
        return await self._reader.of(
            found.machine, await self._reader.last_check(machine_id), datetime.now(UTC)
        )

    async def history(
        self, actor: Principal, machine_id: uuid.UUID, days: int
    ) -> list[DailyHealth]:
        found = await self._machines.get(machine_id)
        if found is None:
            raise MachineNotFoundError
        assert_can(actor, found.machine.workspace_id, Permission.VIEW)
        return await self._store.history(machine_id, min(days, MAX_HISTORY_DAYS), _today())


def _today() -> date:
    return datetime.now(UTC).date()


class FleetHealth:
    def __init__(
        self, machines: MachineRepository, reader: HealthReader, store: HealthStore
    ) -> None:
        self._machines = machines
        self._reader = reader
        self._store = store

    async def of(self, actor: Principal, workspace_id: WorkspaceId, days: int) -> FleetHealthView:
        assert_can(actor, workspace_id, Permission.VIEW)
        return await self.summary(workspace_id, days)

    async def machines(self, workspace_id: WorkspaceId) -> list[tuple[Machine, MachineHealthView]]:
        views, _ = await self._views(workspace_id, datetime.now(UTC))
        return views

    async def _views(
        self, workspace_id: WorkspaceId, now: datetime
    ) -> tuple[list[tuple[Machine, MachineHealthView]], int]:
        listing, total = await self._machines.browse(
            workspace_id, MachineQuery(limit=MACHINES_PER_FLEET), now
        )
        live = [item.machine for item in listing if item.machine.id is not None]
        checks = await self._store.last_checks([m.id for m in live if m.id is not None])
        views: list[tuple[Machine, MachineHealthView]] = []
        for machine in live:
            assert machine.id is not None
            views.append((machine, await self._reader.of(machine, checks.get(machine.id), now)))
        return views, total

    async def summary(self, workspace_id: WorkspaceId, days: int) -> FleetHealthView:
        now = datetime.now(UTC)
        views, total = await self._views(workspace_id, now)
        scored = [(m, v) for m, v in views if v.health.score is not None]
        grades: dict[str, int] = {}
        for _, view in views:
            grades[view.health.grade] = grades.get(view.health.grade, 0) + 1
        categories = {
            name: round(sum(v.health.categories[name] for _, v in scored) / len(scored))
            for name in (scored[0][1].health.categories if scored else {})
        }
        ranked = sorted(scored, key=lambda pair: pair[1].health.score or 0)[:WORST]
        average = (
            round(sum(v.health.score or 0 for _, v in scored) / len(scored)) if scored else None
        )
        return FleetHealthView(
            machines=total,
            scored=len(scored),
            average=average,
            grades=grades,
            categories=categories,
            worst=[(m.id, m.name, v.health.score or 0) for m, v in ranked if m.id is not None],
            trend=await self._store.fleet_history(
                workspace_id.value, min(days, MAX_HISTORY_DAYS), now.date()
            ),
        )
