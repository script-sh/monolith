from dishka import AsyncContainer, Provider, Scope, provide
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.application.capabilities.gate import CapabilityGate
from src.app.application.capabilities.pipeline import InvokeCapability
from src.app.application.capabilities.reads import (
    GetMachine,
    GetPlaybook,
    ListMachines,
    ListPlaybooks,
)
from src.app.application.common.ports.capability_resolver import CapabilityResolver
from src.app.application.common.ports.rate_limiter import RateLimiter
from src.app.application.common.ports.unit_of_work import UnitOfWork
from src.app.application.operators.use_cases import ManageOperators
from src.app.domain.fleet.machine import MachineRepository
from src.app.domain.operators.operator import OperatorEventLog, OperatorRepository
from src.app.domain.playbooks.repositories.playbook_repository import PlaybookRepository
from src.app.domain.playbooks.repositories.version_repository import VersionRepository
from src.app.domain.steps.repositories.step_repository import StepRepository
from src.app.domain.workspaces.activity import ActivityLog
from src.app.domain.workspaces.repositories import WorkspaceRepository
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
        activity: ActivityLog,
        unit_of_work: UnitOfWork,
    ) -> ManageOperators:
        return ManageOperators(operators, events, playbooks, activity, unit_of_work)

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
