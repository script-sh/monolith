from __future__ import annotations

from typing import NewType

from dishka import Provider, Scope, provide
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.application.ai.providers import (
    AddProvider,
    ChangeProvider,
    ListProviders,
    RemoveProvider,
    TestProvider,
)
from src.app.application.common.ports.ai_models import ProviderProbe
from src.app.application.common.ports.outbound_addresses import OutboundAddresses
from src.app.application.common.ports.rate_limiter import RateLimiter
from src.app.application.common.ports.secret_box import NoSecretBox, SecretBox
from src.app.application.common.ports.unit_of_work import UnitOfWork
from src.app.core.config.settings import Settings
from src.app.domain.ai.providers import ProviderRepository
from src.app.domain.workspaces.activity import ActivityLog
from src.app.domain.workspaces.repositories import WorkspaceRepository
from src.app.infrastructure.ai.addresses import ResolvingAddresses
from src.app.infrastructure.ai.clients import Transport
from src.app.infrastructure.ai.probe import LangChainProviderProbe
from src.app.infrastructure.persistence.sqlalchemy.repositories.ai_provider_repository import (
    SqlAlchemyProviderRepository,
)
from src.app.infrastructure.security.aes_secret_box import AesSecretBox

ProviderKeyBox = NewType("ProviderKeyBox", SecretBox)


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
        settings: Settings,
    ) -> AddProvider:
        return AddProvider(
            providers,
            workspaces,
            unit_of_work,
            activity,
            box,
            addresses,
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
        settings: Settings,
    ) -> ChangeProvider:
        return ChangeProvider(
            providers,
            workspaces,
            unit_of_work,
            activity,
            box,
            addresses,
            allow_private=settings.platform.webhook_allow_private,
        )

    @provide
    def remove_provider(
        self, providers: ProviderRepository, unit_of_work: UnitOfWork, activity: ActivityLog
    ) -> RemoveProvider:
        return RemoveProvider(providers, unit_of_work, activity)

    @provide
    def test_provider(
        self,
        providers: ProviderRepository,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
        box: ProviderKeyBox,
        probe: ProviderProbe,
        limiter: RateLimiter,
    ) -> TestProvider:
        return TestProvider(providers, unit_of_work, activity, box, probe, limiter)
