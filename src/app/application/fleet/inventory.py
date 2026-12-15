"""Machine inventories (`MACHINE_INSIGHT_PLAN` 4.2): taken from the agent whole, validated off the
event loop, stored as a blob, and flattened into search rows by a task, not by the request."""

from __future__ import annotations

import asyncio
import json
import uuid
import zlib
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, ClassVar, Final

from src.app.application.common.policies.access_policy import Permission, assert_can
from src.app.application.common.ports.task_queue import PermanentTaskError, Task
from src.app.application.common.tasks import Registration, TaskPolicy
from src.app.application.fleet.changes import ChangesTask
from src.app.application.fleet.recommendations import RecommendTask
from src.app.application.fleet.use_cases import live_machine
from src.app.domain.fleet.consistency import ConsistencyData, ConsistencyRow, rows_of
from src.app.domain.fleet.errors import MachineNotFoundError
from src.app.domain.fleet.inventory import (
    MAX_PACKED_BYTES,
    MAX_RAW_BYTES,
    SEARCH_PAGE,
    SECTIONS,
    InvalidInventoryError,
    InventoryNotFoundError,
    InventoryRecord,
    InventoryTooLargeError,
    SearchGroup,
    counts_of,
    items_of,
    parse_inventory,
    parse_stored,
)

if TYPE_CHECKING:
    from src.app.application.common.policies.access_policy import Principal
    from src.app.application.common.ports.blob_store import BlobStore
    from src.app.application.common.ports.task_queue import TaskQueue
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.application.playbooks.services.pull_throttle import PullThrottle
    from src.app.domain.fleet.inventory import InventoryStore
    from src.app.domain.fleet.machine import MachineRepository
    from src.app.domain.workspaces.machine_tokens import MachineTokenRepository
    from src.app.domain.workspaces.value_objects import WorkspaceId

_CHUNK: Final = 64 * 1024


def gunzip_capped(packed: bytes, limit: int) -> bytes:
    unpacker = zlib.decompressobj(wbits=31)
    out = bytearray()
    pending = packed
    try:
        while pending and not unpacker.eof:
            piece = unpacker.decompress(pending, min(_CHUNK, limit + 1 - len(out)))
            out += piece
            if len(out) > limit:
                raise InventoryTooLargeError
            pending = unpacker.unconsumed_tail
            if not piece and not pending:
                break
        if not unpacker.eof:
            raise InvalidInventoryError("gzip")
    except zlib.error as error:
        raise InvalidInventoryError("gzip") from error
    return bytes(out)


def unpack(body: bytes, *, gzipped: bool) -> bytes:
    if len(body) > MAX_PACKED_BYTES:
        raise InventoryTooLargeError
    if not gzipped:
        if len(body) > MAX_RAW_BYTES:
            raise InventoryTooLargeError
        return body
    return gunzip_capped(body, MAX_RAW_BYTES)


class InventoryStoredTask(Task):
    kind: ClassVar[str] = "fleet.inventory_stored"

    machine_id: uuid.UUID


class StoreInventory:
    def __init__(
        self,
        machines: MachineRepository,
        tokens: MachineTokenRepository,
        throttle: PullThrottle,
        store: InventoryStore,
        blobs: BlobStore,
        queue: TaskQueue,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._machines = machines
        self._tokens = tokens
        self._throttle = throttle
        self._store = store
        self._blobs = blobs
        self._queue = queue
        self._unit_of_work = unit_of_work

    async def execute(self, bearer: str | None, body: bytes, *, gzipped: bool) -> None:
        machine = await live_machine(self._machines, self._tokens, bearer)
        await self._throttle.check(client_ip=str(machine.id))
        raw = await asyncio.to_thread(unpack, body, gzipped=gzipped)
        document = await asyncio.to_thread(parse_inventory, raw)
        stable = document.stable_bytes()
        counts = counts_of(document)
        digest = await self._blobs.put(stable)
        current = await self._store.get(machine.id)
        previous = None
        previous_at = None
        if current is not None and current.inventory_hash != digest:
            previous = current.inventory_hash
            previous_at = current.scanned_at
        elif current is not None:
            previous = current.previous_hash
            previous_at = current.previous_scanned_at
        await self._store.save(
            InventoryRecord(
                machine_id=machine.id,
                workspace_id=machine.workspace_id,
                inventory_hash=digest,
                previous_hash=previous,
                scanned_at=document.scanned_at,
                duration_ms=document.duration_ms,
                counts=counts,
                errors=document.errors,
                previous_scanned_at=previous_at,
            )
        )
        machine.inventory_requested_at = None
        await self._machines.save(machine)
        await self._queue.enqueue(
            InventoryStoredTask(machine_id=machine.id),
            dedupe_key=f"inventory:{machine.id}",
            workspace_id=machine.workspace_id,
        )
        await self._unit_of_work.commit()


class InventoryStoredHandler:
    def __init__(
        self,
        store: InventoryStore,
        blobs: BlobStore,
        queue: TaskQueue,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._store = store
        self._blobs = blobs
        self._queue = queue
        self._unit_of_work = unit_of_work

    async def handle(self, task: Task) -> None:
        if not isinstance(task, InventoryStoredTask):
            raise PermanentTaskError(task.kind)
        record = await self._store.get(task.machine_id)
        if record is None:
            await self._unit_of_work.rollback()
            return
        raw = await self._blobs.get(record.inventory_hash)
        if raw is None:
            raise PermanentTaskError("inventory blob is gone")
        document = await asyncio.to_thread(parse_stored, raw)
        items = await asyncio.to_thread(items_of, document)
        await self._store.replace_items(record.machine_id, record.workspace_id, items)
        await self._queue.enqueue(
            ChangesTask(machine_id=record.machine_id),
            dedupe_key=f"changes:{record.machine_id}",
            workspace_id=record.workspace_id,
        )
        await self._queue.enqueue(
            RecommendTask(machine_id=record.machine_id),
            dedupe_key=f"recommend:{record.machine_id}",
            workspace_id=record.workspace_id,
        )
        await self._unit_of_work.commit()


INVENTORY_STORED = Registration(InventoryStoredTask, InventoryStoredHandler, TaskPolicy())


class MachineInventory:
    def __init__(
        self, machines: MachineRepository, store: InventoryStore, blobs: BlobStore
    ) -> None:
        self._machines = machines
        self._store = store
        self._blobs = blobs

    async def get(
        self, actor: Principal, machine_id: uuid.UUID, section: str | None
    ) -> tuple[InventoryRecord, dict[str, Any]]:
        found = await self._machines.get(machine_id)
        if found is None:
            raise MachineNotFoundError
        assert_can(actor, found.machine.workspace_id, Permission.VIEW)
        record = await self._store.get(machine_id)
        if record is None:
            raise InventoryNotFoundError
        raw = await self._blobs.get(record.inventory_hash)
        if raw is None:
            raise InventoryNotFoundError
        sections: dict[str, Any] = json.loads(raw)["sections"]
        wanted = (section,) if section else SECTIONS
        return record, {name: sections[name] for name in wanted if sections.get(name) is not None}


class RequestScan:
    def __init__(self, machines: MachineRepository, unit_of_work: UnitOfWork) -> None:
        self._machines = machines
        self._unit_of_work = unit_of_work

    async def execute(self, actor: Principal, machine_id: uuid.UUID) -> None:
        found = await self._machines.get(machine_id)
        if found is None:
            raise MachineNotFoundError
        assert_can(actor, found.machine.workspace_id, Permission.EDIT)
        found.machine.inventory_requested_at = datetime.now(UTC)
        await self._machines.save(found.machine)
        await self._unit_of_work.commit()


class FleetConsistency:
    def __init__(self, store: InventoryStore) -> None:
        self._store = store

    async def compare(
        self, actor: Principal, workspace_id: WorkspaceId, label: str, value: str | None
    ) -> tuple[ConsistencyData, list[ConsistencyRow]]:
        assert_can(actor, workspace_id, Permission.VIEW)
        return await self.compare_in(workspace_id, label, value)

    async def compare_in(
        self, workspace_id: WorkspaceId, label: str, value: str | None
    ) -> tuple[ConsistencyData, list[ConsistencyRow]]:
        data = await self._store.consistency(workspace_id, label, value)
        return data, rows_of(data.members, data.cells)


class FleetSearch:
    def __init__(self, store: InventoryStore) -> None:
        self._store = store

    async def search(
        self,
        actor: Principal,
        workspace_id: WorkspaceId,
        query: str,
        kind: str | None,
        version: tuple[str, str] | None,
        page: int,
    ) -> tuple[list[SearchGroup], int]:
        assert_can(actor, workspace_id, Permission.VIEW)
        return await self.find(workspace_id, query, kind, version, page)

    async def find(
        self,
        workspace_id: WorkspaceId,
        query: str,
        kind: str | None,
        version: tuple[str, str] | None,
        page: int,
    ) -> tuple[list[SearchGroup], int]:
        return await self._store.search(
            workspace_id, query, kind, version, SEARCH_PAGE, (page - 1) * SEARCH_PAGE
        )
