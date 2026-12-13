from __future__ import annotations

from typing import TYPE_CHECKING, Final, NewType
from urllib.parse import urlsplit

from dishka import Provider, Scope, provide
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.app.application.ai.assignments import (
    ListAssignments,
    ListRoutes,
    RemoveAssignment,
    SetAssignment,
)
from src.app.application.ai.budget import (
    GetBudget,
    GetUsage,
    MaintainAiUsage,
    PersonLimit,
    SetBudget,
)
from src.app.application.ai.catalog import (
    BrowseCatalog,
    RefreshCatalog,
    RefreshCatalogHandler,
    RefreshStaleCatalogs,
    RequestCatalogRefresh,
)
from src.app.application.ai.chat_models import (
    AddChatModel,
    ChangeChatModel,
    ChatModelChoices,
    ListChatModels,
    RemoveChatModel,
    SetDefaultChatModel,
)
from src.app.application.ai.org_providers import (
    AddOrganizationProvider,
    BrowseOrganizationCatalog,
    ChangeOrganizationProvider,
    ListOrganizationProviders,
    RemoveOrganizationProvider,
    RequestOrganizationCatalogRefresh,
    TestOrganizationProvider,
)
from src.app.application.ai.providers import (
    AddProvider,
    ChangeProvider,
    ListProviders,
    RemoveProvider,
    TestProvider,
)
from src.app.application.ai.resolve import PlatformModel, PlatformTranscription, ResolveModel
from src.app.application.capabilities.assistant import AssistantModelGate
from src.app.application.common.ports.agent_model import AgentModel
from src.app.application.common.ports.ai_allowance import AiAllowance
from src.app.application.common.ports.ai_ledger import AiLedger
from src.app.application.common.ports.ai_models import (
    AiAdapters,
    AiRouting,
    ModelCatalogSource,
    ProviderProbe,
)
from src.app.application.common.ports.assistant_sessions import AssistantSessions
from src.app.application.common.ports.cache import Cache
from src.app.application.common.ports.outbound_addresses import OutboundAddresses
from src.app.application.common.ports.rate_limiter import RateLimiter
from src.app.application.common.ports.secret_box import NoSecretBox, SecretBox
from src.app.application.common.ports.task_queue import TaskQueue
from src.app.application.common.ports.transcriber import TranscriptionProbe
from src.app.application.common.ports.unit_of_work import UnitOfWork
from src.app.core.config.settings import (
    AiSettings,
    AssistantSettings,
    GenerationSettings,
    Settings,
)
from src.app.domain.ai.assignments import AssignmentRepository
from src.app.domain.ai.budget import BudgetRepository, UsageRepository
from src.app.domain.ai.catalog import ModelCatalogRepository
from src.app.domain.ai.chat_models import ChatModelRepository
from src.app.domain.ai.providers import ProviderKind, ProviderRepository
from src.app.domain.operators.operator import OperatorRepository
from src.app.domain.workspaces.activity import ActivityLog
from src.app.domain.workspaces.organizations import OrganizationActivityLog, OrganizationRepository
from src.app.domain.workspaces.repositories import WorkspaceRepository
from src.app.infrastructure.ai.adapters import ModelAdapters
from src.app.infrastructure.ai.addresses import ResolvingAddresses
from src.app.infrastructure.ai.agent_model import LangChainAgentModel
from src.app.infrastructure.ai.balance import OpenRouterBalance
from src.app.infrastructure.ai.catalog_source import HttpModelCatalogSource
from src.app.infrastructure.ai.clients import Transport
from src.app.infrastructure.ai.model_clients import ModelClients, PlatformEndpoint
from src.app.infrastructure.ai.probe import LangChainProviderProbe
from src.app.infrastructure.ai.transcription_probe import OpenAiTranscriptionProbe
from src.app.infrastructure.cache.redis_ai_allowance import RedisAiAllowance
from src.app.infrastructure.persistence.sqlalchemy.repositories.ai_assignment_repository import (
    SqlAlchemyAiRouting,
    SqlAlchemyAssignmentRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.ai_budget_repository import (
    SqlAlchemyBudgetRepository,
    SqlAlchemyUsageRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.ai_catalog_repository import (
    SqlAlchemyModelCatalogRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.ai_chat_model_repository import (
    SqlAlchemyChatModelRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.ai_ledger import (
    SqlAlchemyAiLedger,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.ai_provider_repository import (
    SqlAlchemyProviderRepository,
)
from src.app.infrastructure.security.aes_secret_box import AesSecretBox

if TYPE_CHECKING:
    import uuid

    from src.app.domain.ai.providers import Provider as AiProvider
    from src.app.domain.workspaces.value_objects import WorkspaceId

ProviderKeyBox = NewType("ProviderKeyBox", SecretBox)


OPENROUTER_HOST: Final = "openrouter.ai"


def on_openrouter(generation: GenerationSettings) -> bool:
    host = urlsplit(generation.base_url or "").hostname or ""
    return (
        generation.provider == "openai"
        and generation.api_key is not None
        and (host == OPENROUTER_HOST or host.endswith(f".{OPENROUTER_HOST}"))
    )


def platform_kind(generation: GenerationSettings) -> ProviderKind:
    return ProviderKind.OPENROUTER if on_openrouter(generation) else ProviderKind.OPENAI


def platform_transcription(
    ai: AiSettings, assistant: AssistantSettings, generation: GenerationSettings
) -> PlatformTranscription | None:
    if not (assistant.dictation and ai.platform_fallback_agent):
        return None
    if ai.platform_transcribe_provider == "fake":
        return PlatformTranscription(None, "fake", None)
    if ai.platform_transcribe_provider == "openrouter" and on_openrouter(generation):
        return PlatformTranscription(
            ProviderKind.OPENROUTER,
            ai.platform_transcribe_model,
            ai.platform_transcribe_usd_per_minute,
        )
    return None


class AiProviderModule(Provider):
    scope = Scope.REQUEST

    @provide(scope=Scope.APP)
    def provider_key_box(self, settings: Settings) -> ProviderKeyBox:
        key = settings.ai.provider_key
        box: SecretBox = (
            NoSecretBox() if key is None else AesSecretBox.from_hex(key.get_secret_value())
        )
        return ProviderKeyBox(box)

    @provide(scope=Scope.APP)
    def outbound_addresses(self, settings: Settings) -> OutboundAddresses:
        return ResolvingAddresses(allow_private=settings.platform.webhook_allow_private)

    @provide(scope=Scope.APP)
    def transport(self, settings: Settings) -> Transport:
        return Transport(allow_private=settings.platform.webhook_allow_private)

    @provide(scope=Scope.APP)
    def provider_probe(self, transport: Transport, settings: Settings) -> ProviderProbe:
        return LangChainProviderProbe(
            transport, timeout_seconds=settings.generation.timeout_seconds
        )

    @provide(scope=Scope.APP)
    def transcription_probe(self, transport: Transport, settings: Settings) -> TranscriptionProbe:
        return OpenAiTranscriptionProbe(
            transport, timeout_seconds=settings.generation.timeout_seconds
        )

    @provide(scope=Scope.APP)
    def catalog_source(self, transport: Transport) -> ModelCatalogSource:
        return HttpModelCatalogSource(transport)

    @provide
    def model_catalog(self, session: AsyncSession) -> ModelCatalogRepository:
        return SqlAlchemyModelCatalogRepository(session)

    @provide
    def refresh_catalog(
        self,
        providers: ProviderRepository,
        catalog: ModelCatalogRepository,
        source: ModelCatalogSource,
        box: ProviderKeyBox,
        unit_of_work: UnitOfWork,
    ) -> RefreshCatalog:
        return RefreshCatalog(providers, catalog, source, box, unit_of_work)

    @provide
    def refresh_catalog_handler(self, refresh: RefreshCatalog) -> RefreshCatalogHandler:
        return RefreshCatalogHandler(refresh)

    @provide
    def request_catalog_refresh(
        self,
        providers: ProviderRepository,
        queue: TaskQueue,
        limiter: RateLimiter,
        activity: ActivityLog,
        unit_of_work: UnitOfWork,
    ) -> RequestCatalogRefresh:
        return RequestCatalogRefresh(providers, queue, limiter, activity, unit_of_work)

    @provide
    def browse_catalog(
        self, providers: ProviderRepository, catalog: ModelCatalogRepository
    ) -> BrowseCatalog:
        return BrowseCatalog(providers, catalog)

    @provide
    def refresh_stale_catalogs(
        self,
        catalog: ModelCatalogRepository,
        queue: TaskQueue,
        unit_of_work: UnitOfWork,
    ) -> RefreshStaleCatalogs:
        return RefreshStaleCatalogs(catalog, queue, unit_of_work)

    @provide
    def chat_models(self, session: AsyncSession) -> ChatModelRepository:
        return SqlAlchemyChatModelRepository(session)

    @provide
    def chat_model_choices(
        self, models: ChatModelRepository, budgets: BudgetRepository, resolve: ResolveModel
    ) -> ChatModelChoices:
        return ChatModelChoices(models, budgets, resolve)

    @provide
    def list_chat_models(
        self, models: ChatModelRepository, budgets: BudgetRepository, resolve: ResolveModel
    ) -> ListChatModels:
        return ListChatModels(models, budgets, resolve)

    @provide
    def add_chat_model(
        self,
        models: ChatModelRepository,
        providers: ProviderRepository,
        catalog: ModelCatalogRepository,
        budgets: BudgetRepository,
        workspaces: WorkspaceRepository,
        resolve: ResolveModel,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
        box: ProviderKeyBox,
        probe: ProviderProbe,
        limiter: RateLimiter,
        ledger: AiLedger,
    ) -> AddChatModel:
        return AddChatModel(
            models,
            providers,
            catalog,
            budgets,
            workspaces,
            resolve,
            unit_of_work,
            activity,
            box,
            probe,
            limiter,
            ledger,
        )

    @provide
    def change_chat_model(
        self,
        models: ChatModelRepository,
        providers: ProviderRepository,
        budgets: BudgetRepository,
        workspaces: WorkspaceRepository,
        resolve: ResolveModel,
        catalog: ModelCatalogRepository,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
    ) -> ChangeChatModel:
        return ChangeChatModel(
            models, providers, budgets, workspaces, resolve, catalog, unit_of_work, activity
        )

    @provide
    def set_default_chat_model(
        self,
        models: ChatModelRepository,
        budgets: BudgetRepository,
        workspaces: WorkspaceRepository,
        resolve: ResolveModel,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
    ) -> SetDefaultChatModel:
        return SetDefaultChatModel(models, budgets, workspaces, resolve, unit_of_work, activity)

    @provide
    def remove_chat_model(
        self,
        models: ChatModelRepository,
        workspaces: WorkspaceRepository,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
    ) -> RemoveChatModel:
        return RemoveChatModel(models, workspaces, unit_of_work, activity)

    @provide
    def ai_routing(self, session: AsyncSession) -> AiRouting:
        return SqlAlchemyAiRouting(session)

    @provide
    def resolve_model(self, routing: AiRouting, settings: Settings) -> ResolveModel:
        generation = settings.generation
        platform: PlatformModel | None = None
        if generation.provider == "openai":
            platform = PlatformModel(
                platform_kind(generation),
                generation.model,
                settings.ai.platform_input_usd_per_mtok,
                settings.ai.platform_output_usd_per_mtok,
                effort=settings.ai.platform_agent_effort,
            )
        elif generation.provider == "fake":
            platform = PlatformModel(
                None, generation.model, effort=settings.ai.platform_agent_effort
            )
        return ResolveModel(
            routing,
            platform=platform,
            fallback=settings.ai.platform_fallback,
            providers_enabled=settings.ai.provider_key is not None,
            agent_fallback=settings.ai.platform_fallback_agent
            and settings.assistant.daily_limit_usd > 0,
            transcribe_platform=platform_transcription(
                settings.ai, settings.assistant, settings.generation
            ),
        )

    @provide(scope=Scope.APP)
    def ai_allowance(self, client: Redis, settings: Settings) -> AiAllowance:
        return RedisAiAllowance(client, settings.assistant.daily_limit_usd)

    @provide(scope=Scope.APP)
    def ai_ledger(
        self, session_factory: async_sessionmaker[AsyncSession], settings: Settings
    ) -> AiLedger:
        return SqlAlchemyAiLedger(
            session_factory,
            timeout_seconds=settings.generation.timeout_seconds,
            min_reserve_usd=settings.ai.min_reserve_usd,
        )

    @provide(scope=Scope.APP)
    def openrouter_balance(self, cache: Cache, transport: Transport) -> OpenRouterBalance:
        return OpenRouterBalance(cache, transport)

    @provide(scope=Scope.APP)
    def model_clients(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        box: ProviderKeyBox,
        transport: Transport,
        ledger: AiLedger,
        balance: OpenRouterBalance,
        allowance: AiAllowance,
        settings: Settings,
    ) -> ModelClients:
        generation = settings.generation
        platform = (
            PlatformEndpoint(generation.base_url, generation.api_key.get_secret_value())
            if generation.provider == "openai" and generation.api_key is not None
            else None
        )

        async def lookup(workspace_id: WorkspaceId, provider_id: uuid.UUID) -> AiProvider | None:
            async with session_factory() as session:
                return await SqlAlchemyProviderRepository(session).get(workspace_id, provider_id)

        return ModelClients(
            lookup,
            box,
            transport,
            platform,
            ledger,
            balance,
            timeout_seconds=generation.timeout_seconds,
            allowance=allowance,
        )

    @provide(scope=Scope.APP)
    def agent_model(self, clients: ModelClients) -> AgentModel:
        return LangChainAgentModel(clients)

    @provide
    def assistant_model_gate(
        self,
        operators: OperatorRepository,
        workspaces: WorkspaceRepository,
        sessions: AssistantSessions,
        resolve: ResolveModel,
        models: AgentModel,
        limiter: RateLimiter,
        unit_of_work: UnitOfWork,
        settings: Settings,
    ) -> AssistantModelGate:
        return AssistantModelGate(
            operators,
            workspaces,
            sessions,
            resolve,
            models,
            limiter,
            unit_of_work,
            per_minute=settings.mcp.requests_per_minute,
        )

    @provide(scope=Scope.APP)
    def ai_adapters(self, clients: ModelClients) -> AiAdapters:
        return ModelAdapters(clients)

    @provide
    def assignments(self, session: AsyncSession) -> AssignmentRepository:
        return SqlAlchemyAssignmentRepository(session)

    @provide
    def list_assignments(self, assignments: AssignmentRepository) -> ListAssignments:
        return ListAssignments(assignments)

    @provide
    def set_assignment(
        self,
        providers: ProviderRepository,
        assignments: AssignmentRepository,
        budgets: BudgetRepository,
        workspaces: WorkspaceRepository,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
        box: ProviderKeyBox,
        probe: ProviderProbe,
        transcription_probe: TranscriptionProbe,
        limiter: RateLimiter,
        ledger: AiLedger,
    ) -> SetAssignment:
        return SetAssignment(
            providers,
            assignments,
            budgets,
            workspaces,
            unit_of_work,
            activity,
            box,
            probe,
            transcription_probe,
            limiter,
            ledger,
        )

    @provide
    def remove_assignment(
        self, assignments: AssignmentRepository, unit_of_work: UnitOfWork, activity: ActivityLog
    ) -> RemoveAssignment:
        return RemoveAssignment(assignments, unit_of_work, activity)

    @provide
    def list_routes(self, routing: AiRouting, resolve: ResolveModel) -> ListRoutes:
        return ListRoutes(routing, resolve)

    @provide
    def providers(self, session: AsyncSession) -> ProviderRepository:
        return SqlAlchemyProviderRepository(session)

    @provide
    def list_providers(self, providers: ProviderRepository) -> ListProviders:
        return ListProviders(providers)

    @provide
    def add_provider(
        self,
        providers: ProviderRepository,
        workspaces: WorkspaceRepository,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
        box: ProviderKeyBox,
        addresses: OutboundAddresses,
        queue: TaskQueue,
        settings: Settings,
    ) -> AddProvider:
        return AddProvider(
            providers,
            workspaces,
            unit_of_work,
            activity,
            box,
            addresses,
            queue,
            allow_private=settings.platform.webhook_allow_private,
        )

    @provide
    def change_provider(
        self,
        providers: ProviderRepository,
        workspaces: WorkspaceRepository,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
        box: ProviderKeyBox,
        addresses: OutboundAddresses,
        queue: TaskQueue,
        settings: Settings,
    ) -> ChangeProvider:
        return ChangeProvider(
            providers,
            workspaces,
            unit_of_work,
            activity,
            box,
            addresses,
            queue,
            allow_private=settings.platform.webhook_allow_private,
        )

    @provide
    def remove_provider(
        self,
        providers: ProviderRepository,
        workspaces: WorkspaceRepository,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
    ) -> RemoveProvider:
        return RemoveProvider(providers, workspaces, unit_of_work, activity)

    @provide
    def list_organization_providers(
        self, providers: ProviderRepository
    ) -> ListOrganizationProviders:
        return ListOrganizationProviders(providers)

    @provide
    def add_organization_provider(
        self,
        providers: ProviderRepository,
        organizations: OrganizationRepository,
        unit_of_work: UnitOfWork,
        activity: OrganizationActivityLog,
        box: ProviderKeyBox,
        addresses: OutboundAddresses,
        queue: TaskQueue,
        settings: Settings,
    ) -> AddOrganizationProvider:
        return AddOrganizationProvider(
            providers,
            organizations,
            unit_of_work,
            activity,
            box,
            addresses,
            queue,
            allow_private=settings.platform.webhook_allow_private,
        )

    @provide
    def change_organization_provider(
        self,
        providers: ProviderRepository,
        organizations: OrganizationRepository,
        unit_of_work: UnitOfWork,
        activity: OrganizationActivityLog,
        box: ProviderKeyBox,
        addresses: OutboundAddresses,
        queue: TaskQueue,
        settings: Settings,
    ) -> ChangeOrganizationProvider:
        return ChangeOrganizationProvider(
            providers,
            organizations,
            unit_of_work,
            activity,
            box,
            addresses,
            queue,
            allow_private=settings.platform.webhook_allow_private,
        )

    @provide
    def remove_organization_provider(
        self,
        providers: ProviderRepository,
        organizations: OrganizationRepository,
        unit_of_work: UnitOfWork,
        activity: OrganizationActivityLog,
    ) -> RemoveOrganizationProvider:
        return RemoveOrganizationProvider(providers, organizations, unit_of_work, activity)

    @provide
    def test_organization_provider(
        self,
        providers: ProviderRepository,
        organizations: OrganizationRepository,
        unit_of_work: UnitOfWork,
        activity: OrganizationActivityLog,
        box: ProviderKeyBox,
        probe: ProviderProbe,
        limiter: RateLimiter,
        ledger: AiLedger,
    ) -> TestOrganizationProvider:
        return TestOrganizationProvider(
            providers, organizations, unit_of_work, activity, box, probe, limiter, ledger
        )

    @provide
    def request_organization_catalog_refresh(
        self,
        providers: ProviderRepository,
        queue: TaskQueue,
        limiter: RateLimiter,
        unit_of_work: UnitOfWork,
    ) -> RequestOrganizationCatalogRefresh:
        return RequestOrganizationCatalogRefresh(providers, queue, limiter, unit_of_work)

    @provide
    def browse_organization_catalog(
        self, providers: ProviderRepository, catalog: ModelCatalogRepository
    ) -> BrowseOrganizationCatalog:
        return BrowseOrganizationCatalog(providers, catalog)

    @provide
    def test_provider(
        self,
        providers: ProviderRepository,
        workspaces: WorkspaceRepository,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
        box: ProviderKeyBox,
        probe: ProviderProbe,
        limiter: RateLimiter,
        ledger: AiLedger,
    ) -> TestProvider:
        return TestProvider(
            providers, workspaces, unit_of_work, activity, box, probe, limiter, ledger
        )

    @provide
    def budgets(self, session: AsyncSession) -> BudgetRepository:
        return SqlAlchemyBudgetRepository(session)

    @provide
    def usage(self, session: AsyncSession) -> UsageRepository:
        return SqlAlchemyUsageRepository(session)

    @provide
    def get_budget(self, budgets: BudgetRepository) -> GetBudget:
        return GetBudget(budgets)

    @provide
    def set_budget(
        self,
        budgets: BudgetRepository,
        workspaces: WorkspaceRepository,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
    ) -> SetBudget:
        return SetBudget(budgets, workspaces, unit_of_work, activity)

    @provide
    def get_usage(self, usage: UsageRepository) -> GetUsage:
        return GetUsage(usage)

    @provide
    def person_limit(
        self,
        budgets: BudgetRepository,
        workspaces: WorkspaceRepository,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
    ) -> PersonLimit:
        return PersonLimit(budgets, workspaces, unit_of_work, activity)

    @provide
    def maintain_ai_usage(
        self, usage: UsageRepository, unit_of_work: UnitOfWork
    ) -> MaintainAiUsage:
        return MaintainAiUsage(usage, unit_of_work)
