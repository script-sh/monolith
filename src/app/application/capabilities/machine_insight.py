"""What an operator can read about a machine's health, changes and inspections
(`MACHINE_INSIGHT_PLAN` 8).

Names a machine reports are untrusted free text that ends up in a model's context, so every
capability here passes them through `safe` before they leave, for every caller, and a service log
is never returned: only how many lines each priority had.
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Annotated, Any, ClassVar, Final, Literal

from pydantic import Field

from src.app.application.capabilities.base import Capability, CapabilityModel
from src.app.application.common.policies.access_policy import ScopedMachine, assert_operator_can
from src.app.domain.machine_jobs.job import JobKind
from src.app.domain.operators.errors import OperatorRefusedError
from src.app.domain.operators.operator import RiskClass

if TYPE_CHECKING:
    from src.app.application.common.policies.access_policy import OperatorPrincipal
    from src.app.application.common.ports.blob_store import BlobStore
    from src.app.application.fleet.health import HealthReader
    from src.app.domain.fleet.changes import ChangeStore
    from src.app.domain.fleet.machine import MachineRepository
    from src.app.domain.machine_jobs.job import JobRepository

_UNSAFE: Final = re.compile(r"[^A-Za-z0-9 ._:/@+~=,-]")
MAX_NAME: Final = 120
MAX_CHANGES: Final = 100


def safe(text: object, limit: int = MAX_NAME) -> str:
    return _UNSAFE.sub("?", str(text))[:limit]


def _not_found(what: str) -> OperatorRefusedError:
    return OperatorRefusedError("not_found", f"No {what} has that id.")


async def _scoped_machine(
    machines: MachineRepository, caller: OperatorPrincipal, machine_id: uuid.UUID
) -> Any:
    found = await machines.get(machine_id)
    if found is None or found.machine.revoked_at is not None:
        raise _not_found("live machine")
    machine = found.machine
    assert_operator_can(
        caller,
        workspace_id=machine.workspace_id,
        machines=[ScopedMachine(machine.workspace_id, machine.labels)],
    )
    return machine


class MachineInput(CapabilityModel):
    machine_id: uuid.UUID


class DeductionOut(CapabilityModel):
    check: str
    category: str
    points: int
    evidence: str


class HealthOut(CapabilityModel):
    machine_id: uuid.UUID
    score: int | None
    grade: str
    categories: dict[str, int]
    deductions: list[DeductionOut]
    coverage: float


class GetMachineHealth(Capability[MachineInput, HealthOut]):
    name: ClassVar[str] = "get_machine_health"
    summary: ClassVar[str] = (
        "A machine's health score (0-100, null when too little is known), its grade, the score "
        "per category and what lowered it, with the evidence for each deduction."
    )
    risk: ClassVar[RiskClass] = RiskClass.READ
    input_model: ClassVar[type[CapabilityModel]] = MachineInput
    output_model: ClassVar[type[CapabilityModel]] = HealthOut
    machine_paths: ClassVar[tuple[tuple[str, ...], ...]] = (("machine_id",),)

    def __init__(self, machines: MachineRepository, reader: HealthReader) -> None:
        self._machines = machines
        self._reader = reader

    async def __call__(self, caller: OperatorPrincipal, request: MachineInput) -> HealthOut:
        machine = await _scoped_machine(self._machines, caller, request.machine_id)
        view = await self._reader.of(
            machine, await self._reader.last_check(request.machine_id), datetime.now(UTC)
        )
        health = view.health
        return HealthOut(
            machine_id=request.machine_id,
            score=health.score,
            grade=health.grade,
            categories=health.categories,
            deductions=[
                DeductionOut(
                    check=item.check,
                    category=item.category,
                    points=item.points,
                    evidence=safe(item.evidence, 300),
                )
                for item in health.deductions
            ],
            coverage=health.coverage,
        )


class ChangesInput(CapabilityModel):
    machine_id: uuid.UUID
    kinds: Annotated[list[str], Field(max_length=10)] = Field(default_factory=list)
    attribution: Literal["managed", "managed_indirect", "unmanaged"] | None = None
    since: datetime | None = None
    limit: Annotated[int, Field(ge=1, le=MAX_CHANGES)] = 50


class ChangeOut(CapabilityModel):
    at: datetime
    kind: str
    subject: str
    before: dict[str, str] | None
    after: dict[str, str] | None
    attribution: str
    severity: str
    job_id: uuid.UUID | None
    version_id: uuid.UUID | None


class ChangesOut(CapabilityModel):
    changes: list[ChangeOut]


def _texts(value: dict[str, Any] | None) -> dict[str, str] | None:
    if value is None:
        return None
    return {
        safe(key, 40): safe(item, 200)
        for key, item in list(value.items())[:20]
        if isinstance(item, str | int | float | bool)
    }


class ListMachineChanges(Capability[ChangesInput, ChangesOut]):
    name: ClassVar[str] = "list_machine_changes"
    summary: ClassVar[str] = (
        "What changed on a machine, newest first: packages, services, kernels, with whether a "
        "script.sh job explains it (managed) or not (unmanaged)."
    )
    risk: ClassVar[RiskClass] = RiskClass.READ
    input_model: ClassVar[type[CapabilityModel]] = ChangesInput
    output_model: ClassVar[type[CapabilityModel]] = ChangesOut
    machine_paths: ClassVar[tuple[tuple[str, ...], ...]] = ()

    def __init__(self, machines: MachineRepository, store: ChangeStore) -> None:
        self._machines = machines
        self._store = store

    async def __call__(self, caller: OperatorPrincipal, request: ChangesInput) -> ChangesOut:
        await _scoped_machine(self._machines, caller, request.machine_id)
        found = await self._store.of_machine(
            request.machine_id,
            since=request.since,
            kinds=request.kinds,
            attribution=request.attribution,
            before_id=None,
            limit=request.limit,
        )
        return ChangesOut(
            changes=[
                ChangeOut(
                    at=item.at,
                    kind=safe(item.kind, 40),
                    subject=safe(item.subject),
                    before=_texts(item.before),
                    after=_texts(item.after),
                    attribution=item.attribution,
                    severity=item.severity,
                    job_id=item.job_id,
                    version_id=item.version_id,
                )
                for item in found
            ]
        )


class InspectionInput(CapabilityModel):
    job_id: uuid.UUID


class InspectionOut(CapabilityModel):
    job_id: uuid.UUID
    machine_id: uuid.UUID
    inspection: str
    state: str
    outcome: str | None
    result: dict[str, Any] | None


def _processes(result: dict[str, Any]) -> dict[str, Any]:
    return {
        "sort": safe(result.get("sort", ""), 10),
        "processes": [
            {
                "pid": row.get("pid"),
                "command": safe(row.get("comm", ""), 40),
                "user": safe(row.get("user", ""), 32),
                "cpu_percent": row.get("cpu_percent"),
                "rss_mb": row.get("rss_mb"),
            }
            for row in result.get("processes", [])[:30]
            if isinstance(row, dict)
        ],
    }


def _tree(result: dict[str, Any]) -> dict[str, Any]:
    return {
        "nodes": [
            {
                "pid": node.get("pid"),
                "ppid": node.get("ppid"),
                "command": safe(node.get("comm", ""), 40),
                "total_rss_kb": node.get("total_rss_kb"),
            }
            for node in result.get("nodes", [])[:60]
            if isinstance(node, dict)
        ],
        "truncated": bool(result.get("truncated")),
    }


def _log_counts(result: dict[str, Any]) -> dict[str, Any]:
    counts: dict[str, int] = {}
    for line in result.get("lines", []):
        if isinstance(line, dict):
            key = str(line.get("priority", "?"))[:2]
            counts[key] = counts.get(key, 0) + 1
    return {"unit": safe(result.get("unit", ""), 80), "lines_by_priority": counts}


def _disk(result: dict[str, Any]) -> dict[str, Any]:
    return {
        "path": safe(result.get("path", ""), 200),
        "entries": [
            {"path": safe(entry.get("path", ""), 200), "bytes": entry.get("bytes")}
            for entry in result.get("entries", [])[:40]
            if isinstance(entry, dict)
        ],
        "complete": bool(result.get("complete")),
    }


_SHAPES: Final = {
    "top_processes": _processes,
    "process_tree": _tree,
    "service_log": _log_counts,
    "disk_usage": _disk,
}


class GetInspection(Capability[InspectionInput, InspectionOut]):
    name: ClassVar[str] = "get_inspection"
    summary: ClassVar[str] = (
        "The state of an inspection of a machine and, once the agent has answered, its result: "
        "top processes, the process tree, disk usage by directory. A service log comes back as "
        "line counts per priority only; the person can read the lines in the interface."
    )
    risk: ClassVar[RiskClass] = RiskClass.READ
    input_model: ClassVar[type[CapabilityModel]] = InspectionInput
    output_model: ClassVar[type[CapabilityModel]] = InspectionOut
    machine_paths: ClassVar[tuple[tuple[str, ...], ...]] = (("machine_id",),)

    def __init__(self, machines: MachineRepository, jobs: JobRepository, blobs: BlobStore) -> None:
        self._machines = machines
        self._jobs = jobs
        self._blobs = blobs

    async def __call__(self, caller: OperatorPrincipal, request: InspectionInput) -> InspectionOut:
        job = await self._jobs.get(request.job_id)
        if job is None or job.kind is not JobKind.INSPECT:
            raise _not_found("inspection")
        await _scoped_machine(self._machines, caller, job.machine_id)
        inspection = str(json.loads(job.params).get("inspection", ""))
        result: dict[str, Any] | None = None
        if job.result_hash is not None:
            data = await self._blobs.get(job.result_hash)
            shape = _SHAPES.get(inspection)
            if data is not None and shape is not None:
                loaded = json.loads(data)
                result = shape(loaded) if isinstance(loaded, dict) else None
        return InspectionOut(
            job_id=job.id,
            machine_id=job.machine_id,
            inspection=safe(inspection, 30),
            state=job.state.value,
            outcome=job.outcome.value if job.outcome is not None else None,
            result=result,
        )
