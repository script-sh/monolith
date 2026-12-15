from dishka import AsyncContainer, Provider, Scope, provide
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.application.ai.agent_route import AgentRoute, DictationRoute
from src.app.application.ai.chat_models import ChatModelChoices
from src.app.application.ai.resolve import ResolveModel
from src.app.application.capabilities.ai import ExplainVersionCapability, GenerateStepsCapability
from src.app.application.capabilities.fleet_reads import (
    GetFleetConsistency,
    GetFleetHealth,
    SearchInventory,
)
from src.app.application.capabilities.gate import CapabilityGate
from src.app.application.capabilities.insights import (
    GetAnalysis,
    GetJob,
    GetPlaybookStats,
    GetVersion,
    ListJobs,
    ListModules,
    ListPlaybookMachines,
    ListVersions,
    ListVulnerabilities,
)
from src.app.application.capabilities.machine_insight import (
    GetChangeImpact,
    GetInspection,
    GetMachineHealth,
    GetMachineMetrics,
    ListMachineChanges,
    ListRecommendations,
)
from src.app.application.capabilities.pipeline import InvokeCapability
from src.app.application.capabilities.proposals import (
    GetChangeRequest,
    ListChangeRequests,
    OpenChangeRequest,
    ProposePlaybook,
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
from src.app.application.capabilities.web import SearchWeb
from src.app.application.change_requests.check_signing import (
    SignChecksHandler,
    SignOperatorChecks,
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
from src.app.application.common.ports.ai_allowance import AiAllowance
from src.app.application.common.ports.assistant_sessions import AssistantSessions
from src.app.application.common.ports.blob_store import BlobStore
from src.app.application.common.ports.capability_resolver import CapabilityResolver
from src.app.application.common.ports.rate_limiter import RateLimiter
from src.app.application.common.ports.script_signer import ScriptSigner
from src.app.application.common.ports.task_queue import TaskQueue
from src.app.application.common.ports.unit_of_work import UnitOfWork
from src.app.application.common.ports.web_search import WebSearch
from src.app.application.common.signals import CommitSignals
from src.app.application.fleet.health import FleetHealth, HealthReader
from src.app.application.fleet.inventory import FleetConsistency, FleetSearch
from src.app.application.machine_jobs.use_cases import DispatchJobs
from src.app.application.operators.use_cases import ManageAssistant, ManageOperators
from src.app.application.playbooks.services.version_holds import VersionHolds
from src.app.application.playbooks.use_cases.create_playbook import CreatePlaybook
from src.app.application.playbooks.use_cases.explain_version import ExplainVersion
from src.app.application.playbooks.use_cases.generate_steps import GenerateSteps
from src.app.application.playbooks.use_cases.mint_version import MintVersion
from src.app.application.playbooks.use_cases.read_playbooks import GetVersion as ReadVersion
from src.app.application.playbooks.use_cases.validate_steps import ValidateSteps
from src.app.application.workspaces.notifications import Notifier
from src.app.core.config.settings import Settings
from src.app.domain.change_requests.request import ChangeRequestRepository
from src.app.domain.fleet.changes import ChangeStore
from src.app.domain.fleet.machine import MachinePlaybooks, MachineRepository
from src.app.domain.fleet.metrics import MetricsStore
from src.app.domain.fleet.recommendations import RecommendationStore
from src.app.domain.machine_jobs.job import JobRepository
from src.app.domain.operators.operator import OperatorEventLog, OperatorRepository
from src.app.domain.packages.advisories import PackageScanRepository
from src.app.domain.playbooks.repositories.analysis_repository import AnalysisRepository
from src.app.domain.playbooks.repositories.approval_repository import ApprovalRepository
from src.app.domain.playbooks.repositories.machine_activity_repository import (
    MachineActivityRepository,
)
from src.app.domain.playbooks.repositories.playbook_repository import PlaybookRepository
from src.app.domain.playbooks.repositories.playbook_stats_repository import (
    PlaybookStatsRepository,
)
from src.app.domain.playbooks.repositories.signature_repository import (
    VersionSignatureRepository,
)
from src.app.domain.playbooks.repositories.version_repository import VersionRepository
from src.app.domain.steps.repositories.step_repository import StepRepository
from src.app.domain.workspaces.activity import ActivityLog
from src.app.domain.workspaces.policy import WorkspacePolicyRepository
from src.app.domain.workspaces.repositories import WorkspaceRepository
from src.app.infrastructure.persistence.sqlalchemy.repositories.assistant_sessions import (
    SqlAlchemyAssistantSessions,
)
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
    def assistant_sessions(self, session: AsyncSession) -> AssistantSessions:
        return SqlAlchemyAssistantSessions(session)

    @provide
    def agent_route(self, resolve: ResolveModel, settings: Settings) -> AgentRoute:
        return AgentRoute(resolve, settings.ai.platform_fallback_agent)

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
        sessions: AssistantSessions,
    ) -> ManageOperators:
        return ManageOperators(
            operators, events, playbooks, requests, jobs, activity, unit_of_work, sessions
        )

    @provide
    def dictation_route(
        self, resolve: ResolveModel, allowance: AiAllowance, settings: Settings
    ) -> DictationRoute:
        return DictationRoute(resolve, allowance, settings.assistant.dictation)

    @provide
    def manage_assistant(
        self,
        operators: OperatorRepository,
        manage: ManageOperators,
        agent: AgentRoute,
        allowance: AiAllowance,
        dictation: DictationRoute,
        choices: ChatModelChoices,
    ) -> ManageAssistant:
        return ManageAssistant(operators, manage, agent, allowance, dictation, choices)

    @provide
    def invoke(
        self,
        operators: OperatorRepository,
        events: OperatorEventLog,
        workspaces: WorkspaceRepository,
        resolver: CapabilityResolver,
        limiter: RateLimiter,
        unit_of_work: UnitOfWork,
        sessions: AssistantSessions,
        agent: AgentRoute,
    ) -> InvokeCapability:
        return InvokeCapability(
            operators, events, workspaces, resolver, limiter, unit_of_work, sessions, agent
        )

    @provide
    def gate(
        self,
        operators: OperatorRepository,
        workspaces: WorkspaceRepository,
        limiter: RateLimiter,
        unit_of_work: UnitOfWork,
        sessions: AssistantSessions,
    ) -> CapabilityGate:
        return CapabilityGate(operators, workspaces, limiter, unit_of_work, sessions)

    @provide
    def list_machines(
        self, machines: MachineRepository, playbooks: MachinePlaybooks
    ) -> ListMachines:
        return ListMachines(machines, playbooks)

    @provide
    def get_machine(self, machines: MachineRepository, playbooks: MachinePlaybooks) -> GetMachine:
        return GetMachine(machines, playbooks)

    @provide
    def get_version(
        self,
        versions: VersionRepository,
        steps: StepRepository,
        approvals: ApprovalRepository,
        holds: VersionHolds,
    ) -> GetVersion:
        return GetVersion(versions, steps, approvals, holds)

    @provide
    def generate_steps_capability(self, generate: GenerateSteps) -> GenerateStepsCapability:
        return GenerateStepsCapability(generate)

    @provide
    def explain_version_capability(
        self, versions: VersionRepository, reader: ReadVersion, explain: ExplainVersion
    ) -> ExplainVersionCapability:
        return ExplainVersionCapability(versions, reader, explain)

    @provide
    def list_versions(
        self, playbooks: PlaybookRepository, versions: VersionRepository
    ) -> ListVersions:
        return ListVersions(playbooks, versions)

    @provide
    def playbook_stats(
        self, playbooks: PlaybookRepository, stats: PlaybookStatsRepository
    ) -> GetPlaybookStats:
        return GetPlaybookStats(playbooks, stats)

    @provide
    def playbook_machines(
        self,
        playbooks: PlaybookRepository,
        activity: MachineActivityRepository,
        jobs: JobRepository,
    ) -> ListPlaybookMachines:
        return ListPlaybookMachines(playbooks, activity, jobs)

    @provide
    def list_jobs(self, playbooks: PlaybookRepository, jobs: JobRepository) -> ListJobs:
        return ListJobs(playbooks, jobs)

    @provide
    def machine_health(self, machines: MachineRepository, reader: HealthReader) -> GetMachineHealth:
        return GetMachineHealth(machines, reader)

    @provide
    def machine_changes(
        self, machines: MachineRepository, store: ChangeStore
    ) -> ListMachineChanges:
        return ListMachineChanges(machines, store)

    @provide
    def change_impact(
        self,
        machines: MachineRepository,
        changes: ChangeStore,
        metrics: MetricsStore,
        versions: VersionRepository,
        steps: StepRepository,
    ) -> GetChangeImpact:
        return GetChangeImpact(machines, changes, metrics, versions, steps)

    @provide
    def machine_metrics(
        self, machines: MachineRepository, metrics: MetricsStore
    ) -> GetMachineMetrics:
        return GetMachineMetrics(machines, metrics)

    @provide
    def recommendations(
        self, machines: MachineRepository, store: RecommendationStore
    ) -> ListRecommendations:
        return ListRecommendations(machines, store)

    @provide
    def get_inspection(
        self, machines: MachineRepository, jobs: JobRepository, blobs: BlobStore
    ) -> GetInspection:
        return GetInspection(machines, jobs, blobs)

    @provide
    def get_job(self, playbooks: PlaybookRepository, jobs: JobRepository) -> GetJob:
        return GetJob(playbooks, jobs)

    @provide
    def fleet_health(self, health: FleetHealth) -> GetFleetHealth:
        return GetFleetHealth(health)

    @provide
    def search_inventory(self, search: FleetSearch) -> SearchInventory:
        return SearchInventory(search)

    @provide
    def fleet_consistency(self, compare: FleetConsistency) -> GetFleetConsistency:
        return GetFleetConsistency(compare)

    @provide
    def search_web(self, search: WebSearch) -> SearchWeb:
        return SearchWeb(search)

    @provide
    def vulnerabilities(
        self,
        playbooks: PlaybookRepository,
        scans: PackageScanRepository,
        jobs: JobRepository,
    ) -> ListVulnerabilities:
        return ListVulnerabilities(playbooks, scans, jobs)

    @provide
    def analysis(self, versions: VersionRepository, analyses: AnalysisRepository) -> GetAnalysis:
        return GetAnalysis(versions, analyses)

    @provide
    def modules(self) -> ListModules:
        return ListModules()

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
        sessions: AssistantSessions,
        events: OperatorEventLog,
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
            sessions,
            events,
        )

    @provide
    def drift_checks(
        self,
        versions: VersionRepository,
        operators: OperatorRepository,
        jobs: JobRepository,
        dispatch: DispatchJobs,
        sessions: AssistantSessions,
        tasks: TaskQueue,
        signatures: VersionSignatureRepository,
    ) -> DriftChecks:
        return DriftChecks(versions, operators, jobs, dispatch, sessions, tasks, signatures)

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
        create: CreatePlaybook,
        tasks: TaskQueue,
        activity: ActivityLog,
        notifier: Notifier,
        unit_of_work: UnitOfWork,
    ) -> DecideChangeRequest:
        return DecideChangeRequest(
            requests, playbooks, mint, create, tasks, activity, notifier, unit_of_work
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
    def sign_operator_checks(
        self,
        jobs: JobRepository,
        operators: OperatorRepository,
        sessions: AssistantSessions,
        checks: DriftChecks,
        dispatch: DispatchJobs,
        signer: ScriptSigner,
        activity: ActivityLog,
        signals: CommitSignals,
        unit_of_work: UnitOfWork,
    ) -> SignOperatorChecks:
        return SignOperatorChecks(
            jobs, operators, sessions, checks, dispatch, signer, activity, signals, unit_of_work
        )

    @provide
    def sign_checks_handler(self, sign: SignOperatorChecks) -> SignChecksHandler:
        return SignChecksHandler(sign)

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
    def playbook_capability(self, propose: ProposeChanges) -> ProposePlaybook:
        return ProposePlaybook(propose)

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
