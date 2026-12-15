"""Hygiene recommendations (`MACHINE_INSIGHT_PLAN` 6.3): recomputed by a task after an inventory
is stored, listed, dismissed for as long as the evidence stays the same, and drafted into steps
that go through the whole gate like any other draft."""

from __future__ import annotations

import asyncio
import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, ClassVar, Final

from pydantic import TypeAdapter

from src.app.application.common.policies.access_policy import Permission, assert_can
from src.app.application.common.ports.task_queue import PermanentTaskError, Task
from src.app.application.common.tasks import Registration, TaskPolicy
from src.app.application.fleet.health import HealthTask
from src.app.application.playbooks.dto.commands import NewStepCommand
from src.app.domain.fleet.errors import MachineNotFoundError
from src.app.domain.fleet.hygiene import HygieneInputs, Listening, recommend
from src.app.domain.fleet.inventory import parse_stored
from src.app.domain.fleet.machine import MachineQuery, Selector
from src.app.domain.fleet.recommendations import (
    RecommendationNotFoundError,
    RecommendationWithoutStepError,
    RuleTotal,
    StoredRecommendation,
)
from src.app.domain.steps.payloads.modules import StepPayload

if TYPE_CHECKING:
    from src.app.application.common.policies.access_policy import Principal
    from src.app.application.common.ports.blob_store import BlobStore
    from src.app.application.common.ports.task_queue import TaskQueue
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.application.playbooks.use_cases.validate_steps import ValidateSteps
    from src.app.core.errors.base import FieldError
    from src.app.domain.fleet.inventory import InventoryStore
    from src.app.domain.fleet.machine import MachineRepository
    from src.app.domain.fleet.recommendations import ManagedPackages, RecommendationStore
    from src.app.domain.workspaces.value_objects import WorkspaceId

_PAYLOADS: Final[TypeAdapter[StepPayload]] = TypeAdapter(StepPayload)
MANAGED_WINDOW: Final = timedelta(days=30)
_FAMILY_TARGETS: Final = {"ubuntu": ["ubuntu"], "debian": ["debian"], "alpine": ["alpine"]}
_FALLBACK_TARGETS: Final = ["ubuntu", "debian"]
MAX_DRAFT_ITEMS: Final = 50
MACHINES_PER_DRAFT: Final = 200


class RecommendTask(Task):
    kind: ClassVar[str] = "fleet.recommend"

    machine_id: uuid.UUID


class RecommendHandler:
    def __init__(
        self,
        machines: MachineRepository,
        inventories: InventoryStore,
        blobs: BlobStore,
        managed: ManagedPackages,
        store: RecommendationStore,
        queue: TaskQueue,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._queue = queue
        self._machines = machines
        self._inventories = inventories
        self._blobs = blobs
        self._managed = managed
        self._store = store
        self._unit_of_work = unit_of_work

    async def handle(self, task: Task) -> None:
        if not isinstance(task, RecommendTask):
            raise PermanentTaskError(task.kind)
        found = await self._machines.get(task.machine_id)
        record = await self._inventories.get(task.machine_id)
        if found is None or record is None or found.machine.revoked_at is not None:
            await self._unit_of_work.rollback()
            return
        raw = await self._blobs.get(record.inventory_hash)
        if raw is None:
            raise PermanentTaskError("inventory blob is gone")
        document = await asyncio.to_thread(parse_stored, raw)
        facts = await self._machines.facts_of(found.machine)
        now = datetime.now(UTC)
        inputs = HygieneInputs(
            document=document,
            now=now,
            listening=tuple(
                Listening(
                    proto=str(socket.get("proto", "")),
                    port=int(socket.get("port", 0)),
                    public=bool(socket.get("public", False)),
                    process=str(socket.get("process", "")),
                )
                for socket in (facts or {}).get("listening") or []
            ),
            managed_packages=await self._managed.of(task.machine_id, now - MANAGED_WINDOW),
        )
        recommendations = await asyncio.to_thread(recommend, inputs)
        await self._store.replace(task.machine_id, record.workspace_id, recommendations, now)
        await self._queue.enqueue(
            HealthTask(machine_id=task.machine_id),
            dedupe_key=f"health:{task.machine_id}",
            workspace_id=record.workspace_id,
        )
        await self._unit_of_work.commit()


RECOMMEND = Registration(RecommendTask, RecommendHandler, TaskPolicy())


class MachineRecommendations:
    def __init__(self, machines: MachineRepository, store: RecommendationStore) -> None:
        self._machines = machines
        self._store = store

    async def list(
        self,
        actor: Principal,
        machine_id: uuid.UUID,
        group: str | None,
        *,
        include_dismissed: bool,
    ) -> list[StoredRecommendation]:
        found = await self._machines.get(machine_id)
        if found is None:
            raise MachineNotFoundError
        assert_can(actor, found.machine.workspace_id, Permission.VIEW)
        return await self._store.of_machine(machine_id, group, include_dismissed=include_dismissed)


class DismissRecommendation:
    def __init__(
        self, machines: MachineRepository, store: RecommendationStore, unit_of_work: UnitOfWork
    ) -> None:
        self._machines = machines
        self._store = store
        self._unit_of_work = unit_of_work

    async def execute(
        self,
        actor: Principal,
        machine_id: uuid.UUID,
        rule: str,
        subject: str,
        reason: str | None,
    ) -> None:
        found = await self._machines.get(machine_id)
        if found is None:
            raise MachineNotFoundError
        assert_can(actor, found.machine.workspace_id, Permission.EDIT)
        current = await self._store.get(machine_id, rule, subject)
        if current is None:
            raise RecommendationNotFoundError
        await self._store.dismiss(
            machine_id, current, actor.user_id.value, reason, datetime.now(UTC)
        )
        await self._unit_of_work.commit()


class RecommendationSummary:
    def __init__(self, store: RecommendationStore) -> None:
        self._store = store

    async def of(self, actor: Principal, workspace_id: WorkspaceId) -> list[RuleTotal]:
        assert_can(actor, workspace_id, Permission.VIEW)
        return await self._store.totals(workspace_id)


@dataclass(frozen=True, slots=True)
class RecommendationDraft:
    ok: bool
    title: str
    targets: list[str]
    steps: list[NewStepCommand]
    notes: list[str]
    findings: tuple[FieldError, ...]
    required_variables: tuple[str, ...]


def _targets_of(os_ids: set[str]) -> list[str]:
    targets: list[str] = []
    for os_id in sorted(os_ids):
        targets.extend(_FAMILY_TARGETS.get(os_id, _FALLBACK_TARGETS))
    return sorted(set(targets), key=["ubuntu", "debian", "alpine"].index)


class RecommendationDrafts:
    def __init__(
        self,
        machines: MachineRepository,
        store: RecommendationStore,
        validate: ValidateSteps,
    ) -> None:
        self._machines = machines
        self._store = store
        self._validate = validate

    async def for_machine(
        self, actor: Principal, machine_id: uuid.UUID, items: list[tuple[str, str]]
    ) -> RecommendationDraft:
        found = await self._machines.get(machine_id)
        if found is None:
            raise MachineNotFoundError
        assert_can(actor, found.machine.workspace_id, Permission.EDIT)
        chosen: list[StoredRecommendation] = []
        for rule, subject in dict.fromkeys(items):
            current = await self._store.get(machine_id, rule, subject)
            if current is None:
                raise RecommendationNotFoundError
            chosen.append(current)
        return await self._draft(
            chosen, {found.machine.facts_os_id or ""}, f"Tidy up {found.machine.name}"
        )

    async def for_workspace(
        self,
        actor: Principal,
        workspace_id: WorkspaceId,
        rule: str,
        subjects: list[str],
        selector: str | None,
    ) -> RecommendationDraft:
        assert_can(actor, workspace_id, Permission.EDIT)
        listing, _ = await self._machines.browse(
            workspace_id,
            MachineQuery(selector=Selector.parse(selector), limit=MACHINES_PER_DRAFT),
            datetime.now(UTC),
        )
        machines = [item.machine for item in listing if item.machine.id is not None]
        chosen = await self._store.in_workspace(
            workspace_id, rule, list(dict.fromkeys(subjects)), [m.id for m in machines]
        )
        if not chosen:
            raise RecommendationNotFoundError
        os_ids = {m.facts_os_id or "" for m in machines if m.id in {c.machine_id for c in chosen}}
        return await self._draft(chosen, os_ids, f"Apply {rule.replace('_', ' ')} across machines")

    async def _draft(
        self, chosen: list[StoredRecommendation], os_ids: set[str], title: str
    ) -> RecommendationDraft:
        steps: list[NewStepCommand] = []
        seen: set[str] = set()
        notes: list[str] = []
        for item in chosen:
            if item.step is None:
                raise RecommendationWithoutStepError(item.rule)
            key = json.dumps(item.step, sort_keys=True)
            if key in seen:
                continue
            seen.add(key)
            steps.append(NewStepCommand(payload=_PAYLOADS.validate_python(item.step)))
            notes.append(f"{item.rule}: {item.subject}")
        if len(steps) > MAX_DRAFT_ITEMS:
            steps, notes = steps[:MAX_DRAFT_ITEMS], notes[:MAX_DRAFT_ITEMS]
            notes.append(f"Only the first {MAX_DRAFT_ITEMS} findings are in this draft.")
        targets = _targets_of(os_ids) or _FALLBACK_TARGETS
        result = await self._validate.run(targets=targets, context=None, steps=steps)
        return RecommendationDraft(
            ok=result.ok,
            title=title,
            targets=targets,
            steps=steps,
            notes=notes,
            findings=result.findings,
            required_variables=result.required_variables,
        )
