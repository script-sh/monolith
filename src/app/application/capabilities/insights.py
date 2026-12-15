from __future__ import annotations

from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Annotated, Any, ClassVar, Literal
from uuid import UUID

from pydantic import AfterValidator, Field, TypeAdapter

from src.app.application.capabilities.base import Capability, CapabilityModel
from src.app.application.common.policies.access_policy import (
    ScopedMachine,
    assert_operator_can,
)
from src.app.application.playbooks.mappers.playbook_dto_mapper import variables_of
from src.app.application.playbooks.use_cases.machines import vulnerabilities_of
from src.app.application.playbooks.use_cases.playbook_stats import (
    UnknownTimeZoneError,
    stats_of,
    time_zone,
)
from src.app.domain.machine_jobs.job import Job, JobKind, JobQuery
from src.app.domain.operators.errors import OperatorRefusedError
from src.app.domain.operators.operator import RiskClass
from src.app.domain.playbooks.repositories.machine_activity_repository import AUDIT_RETENTION
from src.app.domain.playbooks.value_objects.identifiers import PlaybookId, VersionId
from src.app.domain.steps.catalog import CATALOG

if TYPE_CHECKING:
    from collections.abc import Iterable

    from src.app.application.common.policies.access_policy import OperatorPrincipal
    from src.app.application.playbooks.services.version_holds import VersionHolds
    from src.app.domain.machine_jobs.job import Candidate, JobRepository
    from src.app.domain.packages.advisories import PackageScanRepository
    from src.app.domain.playbooks.entities.playbook import Playbook
    from src.app.domain.playbooks.repositories.analysis_repository import AnalysisRepository
    from src.app.domain.playbooks.repositories.approval_repository import ApprovalRepository
    from src.app.domain.playbooks.repositories.machine_activity_repository import (
        MachineActivityRepository,
    )
    from src.app.domain.playbooks.repositories.playbook_repository import PlaybookRepository
    from src.app.domain.playbooks.repositories.playbook_stats_repository import (
        PlaybookStatsRepository,
    )
    from src.app.domain.playbooks.repositories.version_repository import VersionRepository
    from src.app.domain.steps.repositories.step_repository import StepRepository

_HOST = "host:"


def _not_found(what: str) -> OperatorRefusedError:
    return OperatorRefusedError("not_found", f"No {what} has that id.")


async def _scoped_playbook(
    playbooks: PlaybookRepository, caller: OperatorPrincipal, playbook_id: UUID
) -> Playbook:
    playbook = await playbooks.get(PlaybookId(playbook_id))
    if playbook is None:
        raise _not_found("playbook")
    assert_operator_can(caller, workspace_id=playbook.workspace_id, playbook_id=playbook_id)
    return playbook


async def _hosts(
    jobs: JobRepository, caller: OperatorPrincipal, machine_ids: Iterable[UUID]
) -> dict[UUID, Candidate]:
    wanted = frozenset(machine_ids)
    if not wanted:
        return {}
    found = await jobs.candidates(caller.workspace_id, selector=None, machine_ids=wanted)
    return {
        candidate.machine_id: candidate
        for candidate in found
        if not candidate.revoked and caller.covers_labels(candidate.labels)
    }


def _host_id(key: str) -> UUID | None:
    if not key.startswith(_HOST):
        return None
    try:
        return UUID(key.removeprefix(_HOST))
    except ValueError:
        return None


class VersionInput(CapabilityModel):
    version_id: UUID


class VersionStepOut(CapabilityModel):
    index: int
    payload: dict[str, Any]
    context: dict[str, Any]


class VersionOut(CapabilityModel):
    id: UUID
    number: int
    playbook_id: UUID
    playbook_title: str
    current: bool
    targets: list[str]
    context: dict[str, Any]
    steps: list[VersionStepOut]
    required_variables: list[str]
    restored_from_version_id: UUID | None
    revoked: bool
    approval: Literal["none", "pending", "approved", "rejected"]
    held: Literal["policy", "analysis"] | None
    created_at: datetime


class GetVersion(Capability[VersionInput, VersionOut]):
    name: ClassVar[str] = "get_version"
    summary: ClassVar[str] = (
        "One version of a playbook this operator may use: its steps, targets, context, the "
        "variables it needs, and whether it is revoked, awaiting approval or held."
    )
    risk: ClassVar[RiskClass] = RiskClass.READ
    input_model: ClassVar[type[CapabilityModel]] = VersionInput
    output_model: ClassVar[type[CapabilityModel]] = VersionOut

    def __init__(
        self,
        versions: VersionRepository,
        steps: StepRepository,
        approvals: ApprovalRepository,
        holds: VersionHolds,
    ) -> None:
        self._versions = versions
        self._steps = steps
        self._approvals = approvals
        self._holds = holds

    async def __call__(self, caller: OperatorPrincipal, request: VersionInput) -> VersionOut:
        found = await self._versions.get_with_playbook(VersionId(request.version_id))
        if found is None:
            raise _not_found("version")
        version, playbook = found
        if playbook.deleted_at is not None:
            raise _not_found("version")
        assert_operator_can(
            caller, workspace_id=playbook.workspace_id, playbook_id=playbook.id.value
        )
        stored = await self._steps.get_many([step.step_hash for step in version.steps])
        payloads = {key: value.payload for key, value in stored.items()}
        approval = await self._approvals.get(version.id)
        hold = await self._holds.hold_for(version.id, playbook.workspace_id)
        return VersionOut(
            id=version.id.value,
            number=version.version_number,
            playbook_id=playbook.id.value,
            playbook_title=playbook.title.value,
            current=playbook.current_version_id == version.id,
            targets=[target.value for target in version.targets.values],
            context=version.context.model_dump(mode="json", exclude_none=True),
            steps=[
                VersionStepOut(
                    index=step.index,
                    payload=dict(payloads[step.step_hash]),
                    context=step.context.model_dump(mode="json", exclude_none=True),
                )
                for step in sorted(version.steps, key=lambda each: each.index)
            ],
            required_variables=list(variables_of(version, payloads)),
            restored_from_version_id=None
            if version.restored_from is None
            else version.restored_from.value,
            revoked=version.revoked_at is not None,
            approval="none" if approval is None else approval.state.value,
            held=None if hold is None else "analysis" if hold.reason == "analysis" else "policy",
            created_at=version.created_at,
        )


class ListVersionsInput(CapabilityModel):
    playbook_id: UUID
    limit: Annotated[int, Field(ge=1, le=50)] = 20


class VersionRow(CapabilityModel):
    id: UUID
    number: int
    created_at: datetime
    restored_from_version_id: UUID | None
    revoked: bool


class ListVersionsOutput(CapabilityModel):
    versions: list[VersionRow]


class ListVersions(Capability[ListVersionsInput, ListVersionsOutput]):
    name: ClassVar[str] = "list_versions"
    summary: ClassVar[str] = "A playbook's versions, newest first."
    risk: ClassVar[RiskClass] = RiskClass.READ
    input_model: ClassVar[type[CapabilityModel]] = ListVersionsInput
    output_model: ClassVar[type[CapabilityModel]] = ListVersionsOutput

    def __init__(self, playbooks: PlaybookRepository, versions: VersionRepository) -> None:
        self._playbooks = playbooks
        self._versions = versions

    async def __call__(
        self, caller: OperatorPrincipal, request: ListVersionsInput
    ) -> ListVersionsOutput:
        playbook = await _scoped_playbook(self._playbooks, caller, request.playbook_id)
        listed, _ = await self._versions.list_for_playbook(playbook.id, request.limit, 0)
        return ListVersionsOutput(
            versions=[
                VersionRow(
                    id=item.id,
                    number=item.version_number,
                    created_at=item.created_at,
                    restored_from_version_id=item.restored_from_version_id,
                    revoked=item.revoked_at is not None,
                )
                for item in listed
            ]
        )


def _known_zone(zone: str) -> str:
    try:
        time_zone(zone)
    except UnknownTimeZoneError as unknown:
        raise ValueError(unknown.message) from unknown
    return zone


class StatsInput(CapabilityModel):
    playbook_id: UUID
    days: Annotated[int, Field(ge=1, le=90)] = 30
    tz: Annotated[str, Field(min_length=1, max_length=64), AfterValidator(_known_zone)] = "UTC"


class StatsDay(CapabilityModel):
    day: date
    fetches: int
    identities: int
    runs: dict[str, int]


class StatsTotals(CapabilityModel):
    fetches: int
    identities: int
    runs: int
    finished: int


class StatsOutput(CapabilityModel):
    days: list[StatsDay]
    current: StatsTotals
    previous: StatsTotals


class GetPlaybookStats(Capability[StatsInput, StatsOutput]):
    name: ClassVar[str] = "get_playbook_stats"
    summary: ClassVar[str] = (
        "Per day fetches, runs and distinct fetchers (addresses, tokens and machines alike) "
        "of a playbook, with this period's totals and the previous period's for comparison."
    )
    risk: ClassVar[RiskClass] = RiskClass.READ
    input_model: ClassVar[type[CapabilityModel]] = StatsInput
    output_model: ClassVar[type[CapabilityModel]] = StatsOutput

    def __init__(self, playbooks: PlaybookRepository, stats: PlaybookStatsRepository) -> None:
        self._playbooks = playbooks
        self._stats = stats

    async def __call__(self, caller: OperatorPrincipal, request: StatsInput) -> StatsOutput:
        local = time_zone(request.tz)
        playbook = await _scoped_playbook(self._playbooks, caller, request.playbook_id)
        found = await stats_of(self._stats, playbook.id, request.days, request.tz, local)

        def totals(period: Any) -> StatsTotals:
            return StatsTotals(
                fetches=period.fetches,
                identities=period.identities,
                runs=period.runs,
                finished=period.finished,
            )

        return StatsOutput(
            days=[
                StatsDay(
                    day=entry.day,
                    fetches=entry.fetches,
                    identities=entry.identities,
                    runs=dict(entry.runs),
                )
                for entry in found.days
            ],
            current=totals(found.current),
            previous=totals(found.previous),
        )


class PlaybookInput(CapabilityModel):
    playbook_id: UUID


class LastPullOut(CapabilityModel):
    version_number: int
    at: datetime


class LastRunOut(CapabilityModel):
    status: str
    version_number: int
    at: datetime


class PlaybookMachine(CapabilityModel):
    machine_id: UUID
    name: str
    pulls: int
    last_pull: LastPullOut | None
    last_run: LastRunOut | None


class PlaybookMachinesOutput(CapabilityModel):
    machines: list[PlaybookMachine]


class ListPlaybookMachines(Capability[PlaybookInput, PlaybookMachinesOutput]):
    name: ClassVar[str] = "list_playbook_machines"
    summary: ClassVar[str] = (
        "The enrolled machines that fetched a playbook in the last 90 days, with their last "
        "fetch and last run."
    )
    risk: ClassVar[RiskClass] = RiskClass.READ
    input_model: ClassVar[type[CapabilityModel]] = PlaybookInput
    output_model: ClassVar[type[CapabilityModel]] = PlaybookMachinesOutput
    machine_paths: ClassVar[tuple[tuple[str, ...], ...]] = (("machines", "machine_id"),)

    def __init__(
        self,
        playbooks: PlaybookRepository,
        activity: MachineActivityRepository,
        jobs: JobRepository,
    ) -> None:
        self._playbooks = playbooks
        self._activity = activity
        self._jobs = jobs

    async def __call__(
        self, caller: OperatorPrincipal, request: PlaybookInput
    ) -> PlaybookMachinesOutput:
        playbook = await _scoped_playbook(self._playbooks, caller, request.playbook_id)
        rows = await self._activity.machines(
            playbook.id, datetime.now(UTC) - AUDIT_RETENTION, hosts_only=True
        )
        hosts = {row.key: host for row in rows if (host := _host_id(row.key)) is not None}
        known = await _hosts(self._jobs, caller, hosts.values())
        return PlaybookMachinesOutput(
            machines=[
                PlaybookMachine(
                    machine_id=machine_id,
                    name=known[machine_id].name,
                    pulls=row.pulls,
                    last_pull=None
                    if row.last_pull is None
                    else LastPullOut(
                        version_number=row.last_pull.version_number, at=row.last_pull.at
                    ),
                    last_run=None
                    if row.last_run is None
                    else LastRunOut(
                        status=str(row.last_run.status),
                        version_number=row.last_run.version_number,
                        at=row.last_run.at,
                    ),
                )
                for row in rows
                if (machine_id := hosts.get(row.key)) is not None and machine_id in known
            ]
        )


class JobStepOut(CapabilityModel):
    index: int
    status: str
    seconds: int


class JobOut(CapabilityModel):
    id: UUID
    kind: Literal["apply", "check"]
    state: str
    outcome: str | None
    error: str | None
    playbook_id: UUID
    version_id: UUID
    version_number: int
    machine_id: UUID
    machine_name: str
    requested_by: str | None
    created_at: datetime
    finished_at: datetime | None
    steps: list[JobStepOut] | None = None


def _job(job: Job, *, steps: bool) -> JobOut:
    assert job.playbook_id is not None
    assert job.version_id is not None
    assert job.version_number is not None
    return JobOut(
        id=job.id,
        kind="check" if job.kind is JobKind.CHECK else "apply",
        state=job.state.value,
        outcome=None if job.outcome is None else job.outcome.value,
        error=job.error,
        playbook_id=job.playbook_id,
        version_id=job.version_id,
        version_number=job.version_number,
        machine_id=job.machine_id,
        machine_name=job.machine_name,
        requested_by="person"
        if job.requested_by_user_id is not None
        else job.requested_by_operator_name,
        created_at=job.created_at,
        finished_at=job.finished_at,
        steps=None
        if not steps or job.steps is None
        else [
            JobStepOut(index=step.index, status=step.status.value, seconds=step.seconds)
            for step in job.steps
        ],
    )


class ListJobsInput(CapabilityModel):
    playbook_id: UUID | None = None
    machine_id: UUID | None = None
    kind: Literal["apply", "check"] | None = None
    limit: Annotated[int, Field(ge=1, le=50)] = 20


class ListJobsOutput(CapabilityModel):
    jobs: list[JobOut]


class ListJobs(Capability[ListJobsInput, ListJobsOutput]):
    name: ClassVar[str] = "list_jobs"
    summary: ClassVar[str] = (
        "Jobs on this operator's machines and playbooks, newest first: apply or check, state "
        "and outcome. A check whose outcome is drift means the machine differs from the version."
    )
    risk: ClassVar[RiskClass] = RiskClass.READ
    input_model: ClassVar[type[CapabilityModel]] = ListJobsInput
    output_model: ClassVar[type[CapabilityModel]] = ListJobsOutput
    machine_paths: ClassVar[tuple[tuple[str, ...], ...]] = (("jobs", "machine_id"),)

    def __init__(self, playbooks: PlaybookRepository, jobs: JobRepository) -> None:
        self._playbooks = playbooks
        self._jobs = jobs

    async def __call__(self, caller: OperatorPrincipal, request: ListJobsInput) -> ListJobsOutput:
        if request.playbook_id is not None:
            await _scoped_playbook(self._playbooks, caller, request.playbook_id)
        listed, _ = await self._jobs.page(
            JobQuery(
                workspace_id=caller.workspace_id,
                playbook_id=request.playbook_id,
                machine_id=request.machine_id,
                kind=None if request.kind is None else JobKind(request.kind),
                within_labels=caller.selector,
                playbook_ids=caller.playbook_ids,
                versioned_only=True,
                limit=request.limit,
            )
        )
        return ListJobsOutput(jobs=[_job(job, steps=False) for job in listed])


class JobInput(CapabilityModel):
    job_id: UUID


class GetJob(Capability[JobInput, JobOut]):
    name: ClassVar[str] = "get_job"
    summary: ClassVar[str] = (
        "One job with its result per step (ok, changed, ran, drift, unchecked, failed). The "
        "run's log is never available here."
    )
    risk: ClassVar[RiskClass] = RiskClass.READ
    input_model: ClassVar[type[CapabilityModel]] = JobInput
    output_model: ClassVar[type[CapabilityModel]] = JobOut
    machine_paths: ClassVar[tuple[tuple[str, ...], ...]] = (("machine_id",),)

    def __init__(self, playbooks: PlaybookRepository, jobs: JobRepository) -> None:
        self._playbooks = playbooks
        self._jobs = jobs

    async def __call__(self, caller: OperatorPrincipal, request: JobInput) -> JobOut:
        job = await self._jobs.get(request.job_id)
        if (
            job is None
            or job.playbook_id is None
            or job.version_id is None
            or job.version_number is None
            or await self._playbooks.get(PlaybookId(job.playbook_id)) is None
        ):
            raise _not_found("job")
        hosts = await self._jobs.candidates(
            job.workspace_id, selector=None, machine_ids=frozenset({job.machine_id})
        )
        assert_operator_can(
            caller,
            workspace_id=job.workspace_id,
            playbook_id=job.playbook_id,
            machines=[ScopedMachine(job.workspace_id, host.labels) for host in hosts],
        )
        return _job(job, steps=True)


class FixOut(CapabilityModel):
    advisory: str
    cve: str | None
    summary: str
    fixed: str


class PackageOut(CapabilityModel):
    name: str
    version: str
    scanned: bool
    fixable: list[FixOut]
    unfixed: int


class MachineVulnerabilitiesOut(CapabilityModel):
    machine_id: UUID
    name: str
    os: str | None
    reported_at: datetime
    packages: list[PackageOut]


class VulnerabilitiesOutput(CapabilityModel):
    machines: list[MachineVulnerabilitiesOut]


class ListVulnerabilities(Capability[PlaybookInput, VulnerabilitiesOutput]):
    name: ClassVar[str] = "list_vulnerabilities"
    summary: ClassVar[str] = (
        "Known vulnerabilities in the packages a playbook installs, per enrolled machine that "
        "reported them, with the version that fixes each where one exists."
    )
    risk: ClassVar[RiskClass] = RiskClass.READ
    input_model: ClassVar[type[CapabilityModel]] = PlaybookInput
    output_model: ClassVar[type[CapabilityModel]] = VulnerabilitiesOutput
    machine_paths: ClassVar[tuple[tuple[str, ...], ...]] = (("machines", "machine_id"),)

    def __init__(
        self,
        playbooks: PlaybookRepository,
        scans: PackageScanRepository,
        jobs: JobRepository,
    ) -> None:
        self._playbooks = playbooks
        self._scans = scans
        self._jobs = jobs

    async def __call__(
        self, caller: OperatorPrincipal, request: PlaybookInput
    ) -> VulnerabilitiesOutput:
        playbook = await _scoped_playbook(self._playbooks, caller, request.playbook_id)
        found = await vulnerabilities_of(self._scans, playbook.id)
        hosts = {
            item.reported.key: host
            for item in found
            if (host := _host_id(item.reported.key)) is not None
        }
        known = await _hosts(self._jobs, caller, hosts.values())
        return VulnerabilitiesOutput(
            machines=[
                MachineVulnerabilitiesOut(
                    machine_id=machine_id,
                    name=known[machine_id].name,
                    os=item.reported.os,
                    reported_at=item.reported.reported_at,
                    packages=[
                        PackageOut(
                            name=package.name,
                            version=package.version,
                            scanned=scan is not None,
                            fixable=[]
                            if scan is None
                            else [
                                FixOut(
                                    advisory=fix.advisory,
                                    cve=fix.cve,
                                    summary=fix.summary,
                                    fixed=fix.fixed,
                                )
                                for fix in scan.assessment.fixable
                            ],
                            unfixed=0 if scan is None else scan.assessment.unfixed,
                        )
                        for package, scan in item.scans
                    ],
                )
                for item in found
                if (machine_id := hosts.get(item.reported.key)) is not None and machine_id in known
            ]
        )


class FindingOut(CapabilityModel):
    step_index: int | None
    severity: str
    category: str
    message: str


class AnalysisOut(CapabilityModel):
    status: str
    verdict: str | None
    risk_score: int | None
    summary: str | None
    findings: list[FindingOut]


class GetAnalysis(Capability[VersionInput, AnalysisOut]):
    name: ClassVar[str] = "get_analysis"
    summary: ClassVar[str] = (
        "The advisory safety review of a version: verdict, risk score, summary and findings "
        "per step. Status none when it was never reviewed."
    )
    risk: ClassVar[RiskClass] = RiskClass.READ
    input_model: ClassVar[type[CapabilityModel]] = VersionInput
    output_model: ClassVar[type[CapabilityModel]] = AnalysisOut

    def __init__(self, versions: VersionRepository, analyses: AnalysisRepository) -> None:
        self._versions = versions
        self._analyses = analyses

    async def __call__(self, caller: OperatorPrincipal, request: VersionInput) -> AnalysisOut:
        found = await self._versions.get_with_playbook(VersionId(request.version_id))
        if found is None or found[1].deleted_at is not None:
            raise _not_found("version")
        assert_operator_can(
            caller, workspace_id=found[1].workspace_id, playbook_id=found[1].id.value
        )
        analysis = await self._analyses.get(found[0].id)
        if analysis is None:
            return AnalysisOut(
                status="none", verdict=None, risk_score=None, summary=None, findings=[]
            )
        return AnalysisOut(
            status=analysis.status.value,
            verdict=None if analysis.verdict is None else analysis.verdict.value,
            risk_score=analysis.risk_score,
            summary=analysis.summary,
            findings=[
                FindingOut(
                    step_index=finding.step_index,
                    severity=finding.severity.value,
                    category=finding.category.value,
                    message=finding.message,
                )
                for finding in analysis.findings
            ],
        )


class NoInput(CapabilityModel):
    pass


class ModuleOut(CapabilityModel):
    name: str
    summary: str
    json_schema: dict[str, Any]


class ModulesOutput(CapabilityModel):
    modules: list[ModuleOut]


_MODULES = [
    ModuleOut(
        name=info.name.value,
        summary=info.summary,
        json_schema=TypeAdapter(info.model).json_schema(),
    )
    for info in CATALOG
]


class ListModules(Capability[NoInput, ModulesOutput]):
    name: ClassVar[str] = "list_modules"
    summary: ClassVar[str] = (
        "Every step module a playbook may use, with its JSON schema - the vocabulary for "
        "validate_steps and open_change_request."
    )
    risk: ClassVar[RiskClass] = RiskClass.READ
    input_model: ClassVar[type[CapabilityModel]] = NoInput
    output_model: ClassVar[type[CapabilityModel]] = ModulesOutput

    async def __call__(self, caller: OperatorPrincipal, request: NoInput) -> ModulesOutput:
        return ModulesOutput(modules=_MODULES)
