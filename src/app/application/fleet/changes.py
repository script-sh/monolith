"""The change feed (`MACHINE_INSIGHT_PLAN` 9): a task diffs the inventory the moment it moved, the
views list the result."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, ClassVar, Final

from src.app.application.common.policies.access_policy import Permission, assert_can
from src.app.application.common.ports.task_queue import PermanentTaskError, Task
from src.app.application.common.tasks import Registration, TaskPolicy
from src.app.domain.fleet.changes import (
    INDIRECT_WINDOW,
    RETENTION,
    ChangeStore,
    DayCount,
    StoredChange,
    attribute,
    diff,
)
from src.app.domain.fleet.errors import MachineNotFoundError
from src.app.domain.fleet.inventory import parse_stored

if TYPE_CHECKING:
    from src.app.application.common.policies.access_policy import Principal
    from src.app.application.common.ports.blob_store import BlobStore
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.domain.fleet.inventory import InventoryStore
    from src.app.domain.fleet.machine import MachineRepository
    from src.app.domain.workspaces.value_objects import WorkspaceId

PAGE: Final = 50
MAX_CALENDAR_DAYS: Final = 365


class ChangesTask(Task):
    kind: ClassVar[str] = "fleet.changes"

    machine_id: uuid.UUID


class ChangesHandler:
    def __init__(
        self,
        inventories: InventoryStore,
        blobs: BlobStore,
        store: ChangeStore,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._inventories = inventories
        self._blobs = blobs
        self._store = store
        self._unit_of_work = unit_of_work

    async def handle(self, task: Task) -> None:
        if not isinstance(task, ChangesTask):
            raise PermanentTaskError(task.kind)
        record = await self._inventories.get(task.machine_id)
        if record is None or record.previous_hash is None:
            await self._unit_of_work.rollback()
            return
        current_raw = await self._blobs.get(record.inventory_hash)
        previous_raw = await self._blobs.get(record.previous_hash)
        if current_raw is None:
            raise PermanentTaskError("inventory blob is gone")
        if previous_raw is None:
            await self._unit_of_work.rollback()
            return
        previous = await asyncio.to_thread(parse_stored, previous_raw)
        current = await asyncio.to_thread(parse_stored, current_raw)
        changes = await asyncio.to_thread(diff, previous, current)
        at = record.scanned_at
        since = record.previous_scanned_at
        if changes:
            windows = await self._store.job_windows(
                task.machine_id, since if since is not None else at - INDIRECT_WINDOW, at
            )
            await self._store.record(
                task.machine_id,
                record.workspace_id.value,
                record.inventory_hash,
                at,
                since,
                attribute(changes, at, since, windows),
            )
        await self._store.prune(task.machine_id, datetime.now(UTC) - RETENTION)
        await self._unit_of_work.commit()


CHANGES = Registration(ChangesTask, ChangesHandler, TaskPolicy())


@dataclass(frozen=True, slots=True)
class ChangePage:
    items: list[StoredChange]
    next_cursor: int | None


def _page(found: list[StoredChange], limit: int) -> ChangePage:
    more = len(found) > limit
    items = found[:limit]
    return ChangePage(items, items[-1].id if more and items else None)


class MachineChanges:
    def __init__(self, machines: MachineRepository, store: ChangeStore) -> None:
        self._machines = machines
        self._store = store

    async def of(
        self,
        actor: Principal,
        machine_id: uuid.UUID,
        *,
        since: datetime | None,
        kinds: list[str],
        attribution: str | None,
        cursor: int | None,
    ) -> ChangePage:
        found = await self._machines.get(machine_id)
        if found is None:
            raise MachineNotFoundError
        assert_can(actor, found.machine.workspace_id, Permission.VIEW)
        return _page(
            await self._store.of_machine(
                machine_id,
                since=since,
                kinds=kinds,
                attribution=attribution,
                before_id=cursor,
                limit=PAGE + 1,
            ),
            PAGE,
        )


class FleetChanges:
    def __init__(self, store: ChangeStore) -> None:
        self._store = store

    async def of(
        self,
        actor: Principal,
        workspace_id: WorkspaceId,
        *,
        since: datetime | None,
        kinds: list[str],
        attribution: str | None,
        cursor: int | None,
    ) -> ChangePage:
        assert_can(actor, workspace_id, Permission.VIEW)
        return _page(
            await self._store.of_workspace(
                workspace_id.value,
                since=since,
                kinds=kinds,
                attribution=attribution,
                before_id=cursor,
                limit=PAGE + 1,
            ),
            PAGE,
        )

    async def calendar(
        self, actor: Principal, workspace_id: WorkspaceId, days: int
    ) -> list[DayCount]:
        assert_can(actor, workspace_id, Permission.VIEW)
        today = datetime.now(UTC).date()
        return await self._store.calendar(
            workspace_id.value, min(days, MAX_CALENDAR_DAYS) - 1, today
        )
