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
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Annotated, Any, ClassVar, Final, Literal

from pydantic import Field

from src.app.application.capabilities.base import Capability, CapabilityModel
from src.app.application.common.policies.access_policy import ScopedMachine, assert_operator_can
from src.app.domain.fleet.impact import Judgement, WindowStats, judge
from src.app.domain.fleet.metrics import RANGES
from src.app.domain.machine_jobs.job import JobKind
from src.app.domain.operators.errors import OperatorRefusedError
from src.app.domain.operators.operator import RiskClass
from src.app.domain.playbooks.value_objects.identifiers import VersionId

if TYPE_CHECKING:
    from src.app.application.common.policies.access_policy import OperatorPrincipal
    from src.app.application.common.ports.blob_store import BlobStore
    from src.app.application.fleet.health import HealthReader
    from src.app.domain.fleet.changes import ChangeStore
    from src.app.domain.fleet.machine import MachineRepository
    from src.app.domain.fleet.metrics import MetricsStore, MetricSummary
    from src.app.domain.fleet.recommendations import RecommendationStore
    from src.app.domain.machine_jobs.job import JobRepository
    from src.app.domain.playbooks.repositories.version_repository import VersionRepository
    from src.app.domain.steps.repositories.step_repository import StepRepository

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


IMPACT_METRICS: Final = ("cpu", "memory", "load1", "net_rx", "net_tx")
MAX_CONFOUNDERS: Final = 20


class ImpactInput(CapabilityModel):
    machine_id: uuid.UUID
    change_id: int | None = None
    at: datetime | None = None
    window_hours: Annotated[int, Field(ge=1, le=24)] = 6


class SummaryOut(CapabilityModel):
    avg: float | None
    p95: float | None
    max: float | None


class WindowOut(CapabilityModel):
    start: datetime
    end: datetime
    buckets: int
    metrics: dict[str, SummaryOut]


class ConfounderOut(CapabilityModel):
    at: datetime
    kind: str
    subject: str
    attribution: str


class OriginOut(CapabilityModel):
    version_id: uuid.UUID
    playbook_id: uuid.UUID
    playbook_title: str
    step_indexes: list[int]


MAX_POINTS: Final = 48


class PointOut(CapabilityModel):
    at: datetime
    cpu_percent: float | None
    memory_percent: float | None


class ImpactOut(CapabilityModel):
    machine_id: uuid.UUID
    subject: str | None
    kind: str | None
    attribution: str | None
    before: WindowOut
    after: WindowOut
    changed_at: datetime
    points: list[PointOut]
    verdict: Literal["regressed", "no_clear_change", "insufficient_data"]
    regressed_metrics: list[str]
    confounders: list[ConfounderOut]
    origin: OriginOut | None


def _summaries(found: dict[str, MetricSummary]) -> dict[str, SummaryOut]:
    return {
        name: SummaryOut(avg=found[name].avg, p95=found[name].p95, max=found[name].max)
        for name in IMPACT_METRICS
        if name in found
    }


def _mentions(value: object, subject: str) -> bool:
    if isinstance(value, str):
        return value == subject
    if isinstance(value, dict):
        return any(_mentions(item, subject) for item in value.values())
    if isinstance(value, list | tuple):
        return any(_mentions(item, subject) for item in value)
    return False


class GetChangeImpact(Capability[ImpactInput, ImpactOut]):
    name: ClassVar[str] = "get_change_impact"
    summary: ClassVar[str] = (
        "Whether a machine got worse after a change: CPU, memory, load and network in equal "
        "windows before and after it, a verdict computed from them (regressed, no_clear_change or "
        "insufficient_data), the other changes in those windows, and for a change made by a "
        "playbook the version and steps that made it. Correlation, not proof: say which other "
        "changes could explain it, and never name a cause unless the verdict is regressed."
    )
    risk: ClassVar[RiskClass] = RiskClass.READ
    input_model: ClassVar[type[CapabilityModel]] = ImpactInput
    output_model: ClassVar[type[CapabilityModel]] = ImpactOut
    machine_paths: ClassVar[tuple[tuple[str, ...], ...]] = (("machine_id",),)

    def __init__(
        self,
        machines: MachineRepository,
        changes: ChangeStore,
        metrics: MetricsStore,
        versions: VersionRepository,
        steps: StepRepository,
    ) -> None:
        self._machines = machines
        self._changes = changes
        self._metrics = metrics
        self._versions = versions
        self._steps = steps

    async def __call__(self, caller: OperatorPrincipal, request: ImpactInput) -> ImpactOut:
        machine = await _scoped_machine(self._machines, caller, request.machine_id)
        if (request.change_id is None) == (request.at is None):
            raise OperatorRefusedError("invalid_input", "Give exactly one of change_id and at.")
        subject = None
        if request.change_id is not None:
            found = await self._changes.of_machine(
                request.machine_id,
                since=None,
                kinds=[],
                attribution=None,
                before_id=request.change_id + 1,
                limit=1,
            )
            if not found or found[0].id != request.change_id:
                raise _not_found("change on this machine")
            subject = found[0]
            after_start = subject.at
            before_end = subject.since or subject.at
        else:
            assert request.at is not None
            after_start = before_end = request.at
        span = timedelta(hours=request.window_hours)
        now = datetime.now(UTC)
        before = await self._window(request.machine_id, before_end - span, before_end)
        after = await self._window(request.machine_id, after_start, min(after_start + span, now))
        judgement: Judgement = judge(before[1], after[1])
        confounders = await self._confounders(
            request.machine_id, before_end - span, after_start + span, subject
        )
        trend = await self._metrics.trend(
            request.machine_id, before_end - span, min(after_start + span, now)
        )
        stride = max(1, -(-len(trend) // MAX_POINTS))
        return ImpactOut(
            changed_at=after_start,
            points=[
                PointOut(at=at, cpu_percent=_round(cpu), memory_percent=_round(memory))
                for at, cpu, memory in trend[::stride]
            ][:MAX_POINTS],
            machine_id=machine.id if machine.id is not None else request.machine_id,
            subject=None if subject is None else safe(subject.subject),
            kind=None if subject is None else safe(subject.kind, 40),
            attribution=None if subject is None else subject.attribution,
            before=before[0],
            after=after[0],
            verdict=judgement.verdict,
            regressed_metrics=list(judgement.regressed),
            confounders=confounders,
            origin=None if subject is None else await self._origin(caller, subject),
        )

    async def _window(
        self, machine_id: uuid.UUID, start: datetime, end: datetime
    ) -> tuple[WindowOut, WindowStats]:
        buckets, found = await self._metrics.window(machine_id, start, end)
        return (
            WindowOut(start=start, end=end, buckets=buckets, metrics=_summaries(found)),
            WindowStats(buckets, found),
        )

    async def _confounders(
        self, machine_id: uuid.UUID, start: datetime, end: datetime, subject: Any
    ) -> list[ConfounderOut]:
        nearby = await self._changes.of_machine(
            machine_id, since=start, kinds=[], attribution=None, before_id=None, limit=200
        )
        return [
            ConfounderOut(
                at=item.at,
                kind=safe(item.kind, 40),
                subject=safe(item.subject),
                attribution=item.attribution,
            )
            for item in nearby
            if item.at <= end and (subject is None or item.id != subject.id)
        ][:MAX_CONFOUNDERS]

    async def _origin(self, caller: OperatorPrincipal, subject: Any) -> OriginOut | None:
        if subject.version_id is None:
            return None
        found = await self._versions.get_with_playbook(VersionId(subject.version_id))
        if found is None:
            return None
        version, playbook = found
        try:
            assert_operator_can(
                caller, workspace_id=playbook.workspace_id, playbook_id=playbook.id.value
            )
        except OperatorRefusedError:
            return None
        stored = await self._steps.get_many([step.step_hash for step in version.steps])
        indexes = [
            step.index
            for step in sorted(version.steps, key=lambda each: each.index)
            if step.step_hash in stored
            and _mentions(dict(stored[step.step_hash].payload), subject.subject)
        ]
        return OriginOut(
            version_id=version.id.value,
            playbook_id=playbook.id.value,
            playbook_title=safe(playbook.title.value),
            step_indexes=indexes,
        )


class MetricsInput(CapabilityModel):
    machine_id: uuid.UUID
    range: Literal["6h", "24h", "7d", "30d"] = "24h"


class MetricsOut(CapabilityModel):
    machine_id: uuid.UUID
    range: str
    summary: dict[str, SummaryOut]
    points: list[PointOut]


def _percent(used: object, total: object) -> float | None:
    if isinstance(used, int | float) and isinstance(total, int | float) and total:
        return round(float(used) / float(total) * 100, 1)
    return None


class GetMachineMetrics(Capability[MetricsInput, MetricsOut]):
    name: ClassVar[str] = "get_machine_metrics"
    summary: ClassVar[str] = (
        "A machine's CPU, memory, load and network over 6 hours, a day, a week or a month: "
        "average, p95 and maximum, and at most 48 points of CPU and memory use to see the shape."
    )
    risk: ClassVar[RiskClass] = RiskClass.READ
    input_model: ClassVar[type[CapabilityModel]] = MetricsInput
    output_model: ClassVar[type[CapabilityModel]] = MetricsOut
    machine_paths: ClassVar[tuple[tuple[str, ...], ...]] = (("machine_id",),)

    def __init__(self, machines: MachineRepository, metrics: MetricsStore) -> None:
        self._machines = machines
        self._metrics = metrics

    async def __call__(self, caller: OperatorPrincipal, request: MetricsInput) -> MetricsOut:
        await _scoped_machine(self._machines, caller, request.machine_id)
        spec = RANGES[request.range]
        now = datetime.now(UTC)
        found = await self._metrics.summary(request.machine_id, spec, now)
        rows, _ = await self._metrics.series(
            request.machine_id, spec, frozenset({"cpu", "memory"}), now
        )
        stride = max(1, -(-len(rows) // MAX_POINTS))
        return MetricsOut(
            machine_id=request.machine_id,
            range=request.range,
            summary=_summaries(found),
            points=[
                PointOut(
                    at=at,
                    cpu_percent=_round(values.get("cpu_avg")),
                    memory_percent=_percent(values.get("mem_used_mb"), values.get("mem_total_mb")),
                )
                for at, values in rows[::stride]
            ][:MAX_POINTS],
        )


def _round(value: object) -> float | None:
    return round(float(value), 1) if isinstance(value, int | float) else None


class RecommendationsInput(CapabilityModel):
    machine_id: uuid.UUID
    group: Literal["security", "updates", "cleanup", "maybe_unused", "exposure"] | None = None


class RecommendationOut(CapabilityModel):
    rule: str
    subject: str
    group: str
    confidence: str
    evidence: dict[str, str]
    suggested_step: dict[str, Any] | None
    saves_mb: int | None


class RecommendationsOut(CapabilityModel):
    recommendations: list[RecommendationOut]


class ListRecommendations(Capability[RecommendationsInput, RecommendationsOut]):
    name: ClassVar[str] = "list_recommendations"
    summary: ClassVar[str] = (
        "What could be improved on a machine, from its inventory: pending security updates, "
        "unused packages, old kernels, with the evidence for each and the playbook step that "
        "would fix it. Dismissed findings are left out."
    )
    risk: ClassVar[RiskClass] = RiskClass.READ
    input_model: ClassVar[type[CapabilityModel]] = RecommendationsInput
    output_model: ClassVar[type[CapabilityModel]] = RecommendationsOut
    machine_paths: ClassVar[tuple[tuple[str, ...], ...]] = (("recommendations", "machine_id"),)

    def __init__(self, machines: MachineRepository, store: RecommendationStore) -> None:
        self._machines = machines
        self._store = store

    async def __call__(
        self, caller: OperatorPrincipal, request: RecommendationsInput
    ) -> RecommendationsOut:
        await _scoped_machine(self._machines, caller, request.machine_id)
        found = await self._store.of_machine(
            request.machine_id, request.group, include_dismissed=False
        )
        return RecommendationsOut(
            recommendations=[
                RecommendationOut(
                    rule=safe(item.rule, 60),
                    subject=safe(item.subject),
                    group=safe(item.group, 20),
                    confidence=safe(item.confidence, 20),
                    evidence={
                        safe(key, 40): safe(value, 200)
                        for key, value in list(item.evidence.items())[:12]
                        if isinstance(value, str | int | float | bool)
                    },
                    suggested_step=item.step,
                    saves_mb=item.saves_mb,
                )
                for item in found[:100]
            ]
        )
