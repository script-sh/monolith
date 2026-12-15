from dishka import Provider, Scope, provide
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.application.common.ports.blob_store import BlobStore
from src.app.application.common.ports.event_bus import EventBus
from src.app.application.common.ports.rate_limiter import RateLimiter
from src.app.application.common.ports.script_signer import ScriptSigner
from src.app.application.common.ports.unit_of_work import UnitOfWork
from src.app.application.common.signals import CommitSignals
from src.app.application.machine_jobs.inspections import (
    InspectionThrottle,
    ReadInspection,
    RequestInspection,
)
from src.app.application.machine_jobs.machine_tasks import DispatchMachineTask
from src.app.application.machine_jobs.use_cases import (
    CancelJob,
    DispatchJobs,
    FinishJob,
    JobPollThrottle,
    NextJob,
    PruneJobs,
    ReadJobs,
    ReapJobs,
    ReportProgress,
)
from src.app.domain.fleet.machine import MachineRepository
from src.app.domain.machine_jobs.job import POLL_EVERY_SECONDS, JobRepository
from src.app.domain.playbooks.repositories.approval_repository import ApprovalRepository
from src.app.domain.playbooks.repositories.compiled_script_repository import (
    CompiledScriptRepository,
)
from src.app.domain.playbooks.repositories.playbook_repository import PlaybookRepository
from src.app.domain.playbooks.repositories.version_repository import VersionRepository
from src.app.domain.workspaces.activity import ActivityLog
from src.app.domain.workspaces.machine_tokens import MachineTokenRepository
from src.app.domain.workspaces.policy import WorkspacePolicyRepository
from src.app.infrastructure.persistence.sqlalchemy.repositories.job_repository import (
    SqlAlchemyJobRepository,
)


class JobProvider(Provider):
    scope = Scope.REQUEST

    @provide
    def jobs(self, session: AsyncSession) -> JobRepository:
        return SqlAlchemyJobRepository(session)

    @provide
    def poll_throttle(self, limiter: RateLimiter) -> JobPollThrottle:
        return JobPollThrottle(limiter, limit=1, window_seconds=POLL_EVERY_SECONDS)

    @provide
    def dispatch(
        self,
        versions: VersionRepository,
        compiled: CompiledScriptRepository,
        approvals: ApprovalRepository,
        policies: WorkspacePolicyRepository,
        tokens: MachineTokenRepository,
        jobs: JobRepository,
        activity: ActivityLog,
        unit_of_work: UnitOfWork,
        signals: CommitSignals,
        signer: ScriptSigner,
    ) -> DispatchJobs:
        return DispatchJobs(
            versions,
            compiled,
            approvals,
            policies,
            tokens,
            jobs,
            activity,
            unit_of_work,
            signals,
            signer,
        )

    @provide
    def dispatch_machine_task(
        self,
        tokens: MachineTokenRepository,
        jobs: JobRepository,
        activity: ActivityLog,
        unit_of_work: UnitOfWork,
        signals: CommitSignals,
        signer: ScriptSigner,
    ) -> DispatchMachineTask:
        return DispatchMachineTask(tokens, jobs, activity, unit_of_work, signals, signer)

    @provide
    def inspection_throttle(self, limiter: RateLimiter) -> InspectionThrottle:
        return InspectionThrottle(limiter, limit=6, window_seconds=60)

    @provide
    def request_inspection(
        self,
        machines: MachineRepository,
        dispatch: DispatchMachineTask,
        throttle: InspectionThrottle,
    ) -> RequestInspection:
        return RequestInspection(machines, dispatch, throttle)

    @provide
    def read_inspection(self, jobs: JobRepository, blobs: BlobStore) -> ReadInspection:
        return ReadInspection(jobs, blobs)

    @provide
    def next_job(
        self,
        machines: MachineRepository,
        tokens: MachineTokenRepository,
        jobs: JobRepository,
        throttle: JobPollThrottle,
        bus: EventBus,
        unit_of_work: UnitOfWork,
    ) -> NextJob:
        return NextJob(machines, tokens, jobs, throttle, bus, unit_of_work)

    @provide
    def progress(
        self,
        machines: MachineRepository,
        tokens: MachineTokenRepository,
        jobs: JobRepository,
        unit_of_work: UnitOfWork,
    ) -> ReportProgress:
        return ReportProgress(machines, tokens, jobs, unit_of_work)

    @provide
    def finish(
        self,
        machines: MachineRepository,
        tokens: MachineTokenRepository,
        jobs: JobRepository,
        unit_of_work: UnitOfWork,
        blobs: BlobStore,
    ) -> FinishJob:
        return FinishJob(machines, tokens, jobs, unit_of_work, blobs)

    @provide
    def read(
        self,
        jobs: JobRepository,
        playbooks: PlaybookRepository,
        machines: MachineRepository,
        blobs: BlobStore,
    ) -> ReadJobs:
        return ReadJobs(jobs, playbooks, machines, blobs)

    @provide
    def cancel(
        self, jobs: JobRepository, activity: ActivityLog, unit_of_work: UnitOfWork
    ) -> CancelJob:
        return CancelJob(jobs, activity, unit_of_work)

    @provide
    def reap(
        self, jobs: JobRepository, unit_of_work: UnitOfWork, signals: CommitSignals
    ) -> ReapJobs:
        return ReapJobs(jobs, unit_of_work, signals)

    @provide
    def prune(self, jobs: JobRepository, unit_of_work: UnitOfWork) -> PruneJobs:
        return PruneJobs(jobs, unit_of_work)
