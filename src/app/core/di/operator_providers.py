from dishka import AsyncContainer, Provider, Scope, provide
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.application.capabilities.gate import CapabilityGate
from src.app.application.capabilities.pipeline import InvokeCapability
from src.app.application.capabilities.proposals import (
    GetChangeRequest,
    ListChangeRequests,
    OpenChangeRequest,
    ProposeRollback,
    RequestDriftCheck,
    ValidateStepsCapability,
    WithdrawChangeRequest,
)
from src.app.application.capabilities.reads import (
    GetMachine,
    GetPlaybook,
    ListMachines,
    ListPlaybooks,
)
from src.app.application.change_requests.use_cases import (
    DecideChangeRequest,
    DriftChecks,
    ProposeChanges,
    ReadChangeRequests,
    RolloutHandler,
    RunRollout,
    SweepRollouts,
)
from src.app.application.common.ports.capability_resolver import CapabilityResolver
from src.app.application.common.ports.rate_limiter import RateLimiter
from src.app.application.common.ports.task_queue import TaskQueue
from src.app.application.common.ports.unit_of_work import UnitOfWork
from src.app.application.machine_jobs.use_cases import DispatchJobs
from src.app.application.operators.use_cases import ManageOperators
from src.app.application.playbooks.use_cases.mint_version import MintVersion
from src.app.application.playbooks.use_cases.validate_steps import ValidateSteps
from src.app.application.workspaces.notifications import Notifier
from src.app.domain.change_requests.request import ChangeRequestRepository
from src.app.domain.fleet.machine import MachineRepository
from src.app.domain.machine_jobs.job import JobRepository
from src.app.domain.operators.operator import OperatorEventLog, OperatorRepository
from src.app.domain.playbooks.repositories.approval_repository import ApprovalRepository
from src.app.domain.playbooks.repositories.playbook_repository import PlaybookRepository
from src.app.domain.playbooks.repositories.version_repository import VersionRepository
from src.app.domain.steps.repositories.step_repository import StepRepository
from src.app.domain.workspaces.activity import ActivityLog
from src.app.domain.workspaces.policy import WorkspacePolicyRepository
from src.app.domain.workspaces.repositories import WorkspaceRepository
from src.app.infrastructure.persistence.sqlalchemy.repositories.change_request_repository import (
    SqlAlchemyChangeRequestRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.operator_repository import (
    SqlAlchemyOperatorEventLog,
    SqlAlchemyOperatorRepository,
)


class ContainerCapabilityResolver(CapabilityResolver):
    def __init__(self, container: AsyncContainer) -> None:
        self._container = container

    async def resolve[C](self, cls: type[C]) -> C:
        return await self._container.get(cls)


class OperatorProvider(Provider):
    scope = Scope.REQUEST

    @provide
    def operators(self, session: AsyncSession) -> OperatorRepository:
        return SqlAlchemyOperatorRepository(session)

    @provide
    def operator_events(self, session: AsyncSession) -> OperatorEventLog:
        return SqlAlchemyOperatorEventLog(session)

    @provide
    def resolver(self, container: AsyncContainer) -> CapabilityResolver:
        return ContainerCapabilityResolver(container)

    @provide
    def manage(
        self,
        operators: OperatorRepository,
        events: OperatorEventLog,
        playbooks: PlaybookRepository,
        requests: ChangeRequestRepository,
        jobs: JobRepository,
        activity: ActivityLog,
        unit_of_work: UnitOfWork,
    ) -> ManageOperators:
        return ManageOperators(operators, events, playbooks, requests, jobs, activity, unit_of_work)

    @provide
    def invoke(
        self,
        operators: OperatorRepository,
        events: OperatorEventLog,
        workspaces: WorkspaceRepository,
        resolver: CapabilityResolver,
        limiter: RateLimiter,
        unit_of_work: UnitOfWork,
    ) -> InvokeCapability:
        return InvokeCapability(operators, events, workspaces, resolver, limiter, unit_of_work)

    @provide
    def gate(
        self,
        operators: OperatorRepository,
        workspaces: WorkspaceRepository,
        limiter: RateLimiter,
        unit_of_work: UnitOfWork,
    ) -> CapabilityGate:
        return CapabilityGate(operators, workspaces, limiter, unit_of_work)

    @provide
    def list_machines(self, machines: MachineRepository) -> ListMachines:
        return ListMachines(machines)

    @provide
    def get_machine(self, machines: MachineRepository) -> GetMachine:
        return GetMachine(machines)

    @provide
    def list_playbooks(self, playbooks: PlaybookRepository) -> ListPlaybooks:
        return ListPlaybooks(playbooks)

    @provide
    def get_playbook(
        self, playbooks: PlaybookRepository, versions: VersionRepository, steps: StepRepository
    ) -> GetPlaybook:
        return GetPlaybook(playbooks, versions, steps)

    @provide
    def change_requests(self, session: AsyncSession) -> ChangeRequestRepository:
        return SqlAlchemyChangeRequestRepository(session)

    @provide
    def propose(
        self,
        playbooks: PlaybookRepository,
        versions: VersionRepository,
        steps: StepRepository,
        policies: WorkspacePolicyRepository,
        validate: ValidateSteps,
        operators: OperatorRepository,
        requests: ChangeRequestRepository,
        jobs: JobRepository,
        notifier: Notifier,
        unit_of_work: UnitOfWork,
    ) -> ProposeChanges:
        return ProposeChanges(
            playbooks,
            versions,
            steps,
            policies,
            validate,
            operators,
            requests,
            jobs,
            notifier,
            unit_of_work,
        )

    @provide
    def drift_checks(
        self,
        versions: VersionRepository,
        operators: OperatorRepository,
        jobs: JobRepository,
        dispatch: DispatchJobs,
    ) -> DriftChecks:
        return DriftChecks(versions, operators, jobs, dispatch)

    @provide
    def read_change_requests(
        self, requests: ChangeRequestRepository, versions: VersionRepository, steps: StepRepository
    ) -> ReadChangeRequests:
        return ReadChangeRequests(requests, versions, steps)

    @provide
    def decide_change_request(
        self,
        requests: ChangeRequestRepository,
        playbooks: PlaybookRepository,
        mint: MintVersion,
        tasks: TaskQueue,
        activity: ActivityLog,
        notifier: Notifier,
        unit_of_work: UnitOfWork,
    ) -> DecideChangeRequest:
        return DecideChangeRequest(
            requests, playbooks, mint, tasks, activity, notifier, unit_of_work
        )

    @provide
    def run_rollout(
        self,
        requests: ChangeRequestRepository,
        versions: VersionRepository,
        approvals: ApprovalRepository,
        policies: WorkspacePolicyRepository,
        operators: OperatorRepository,
        dispatch: DispatchJobs,
        unit_of_work: UnitOfWork,
    ) -> RunRollout:
        return RunRollout(
            requests, versions, approvals, policies, operators, dispatch, unit_of_work
        )

    @provide
    def rollout_handler(self, run: RunRollout) -> RolloutHandler:
        return RolloutHandler(run)

    @provide
    def sweep_rollouts(
        self, requests: ChangeRequestRepository, tasks: TaskQueue, unit_of_work: UnitOfWork
    ) -> SweepRollouts:
        return SweepRollouts(requests, tasks, unit_of_work)

    @provide
    def validate_capability(
        self, validate: ValidateSteps, unit_of_work: UnitOfWork
    ) -> ValidateStepsCapability:
        return ValidateStepsCapability(validate, unit_of_work)

    @provide
    def open_capability(self, propose: ProposeChanges) -> OpenChangeRequest:
        return OpenChangeRequest(propose)

    @provide
    def rollback_capability(self, propose: ProposeChanges) -> ProposeRollback:
        return ProposeRollback(propose)

    @provide
    def withdraw_capability(self, propose: ProposeChanges) -> WithdrawChangeRequest:
        return WithdrawChangeRequest(propose)

    @provide
    def get_request_capability(self, read: ReadChangeRequests) -> GetChangeRequest:
        return GetChangeRequest(read)

    @provide
    def list_requests_capability(self, read: ReadChangeRequests) -> ListChangeRequests:
        return ListChangeRequests(read)

    @provide
    def drift_capability(self, checks: DriftChecks) -> RequestDriftCheck:
        return RequestDriftCheck(checks)
