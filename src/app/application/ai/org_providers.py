"""One wallet: an organisation's model providers (`ORGANIZATIONS_SPEC.md` D11, D12, D15).

Only an organisation owner writes or tests them; admins list, browse a catalogue and ask for it
to be read again. Every write takes the organisation row first and the provider row after it.
The teams inside read the set through the scoped joins and write nothing: their own provider
routes answer `409 organization_managed`.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from src.app.application.ai.budget import record_test_usage
from src.app.application.ai.catalog import CatalogDTO, CatalogRefreshLimitError, catalog_dto
from src.app.application.ai.catalog_task import enqueue_refresh
from src.app.application.ai.providers import (
    TEST_OUTPUT_TOKENS,
    BaseUrls,
    InvalidModelError,
    ProviderDTO,
    ProviderLimitError,
    ProviderNameTakenError,
    ProviderNotFoundError,
    TestResultDTO,
    changed_fields,
    new_provider,
    open_key,
    prepared_change,
    provider_dto,
    seal_key,
    spend_test,
    status_after_test,
    validated_new,
)
from src.app.application.common.policies.access_policy import (
    OrgPermission,
    assert_can_in_organization,
)
from src.app.application.common.ports.ai_models import ProbeOutcome, ProbeTarget
from src.app.application.common.ports.rate_limiter import RateLimiterUnavailableError
from src.app.application.workspaces.organizations import lock_organization
from src.app.domain.ai.providers import (
    MAX_MODEL,
    MAX_PROVIDERS,
    ProviderChange,
    ProviderScope,
)
from src.app.domain.workspaces.organizations import OrgAction

if TYPE_CHECKING:
    from src.app.application.common.policies.access_policy import Principal
    from src.app.application.common.ports.ai_ledger import AiLedger
    from src.app.application.common.ports.ai_models import ProviderProbe
    from src.app.application.common.ports.outbound_addresses import OutboundAddresses
    from src.app.application.common.ports.rate_limiter import RateLimiter
    from src.app.application.common.ports.secret_box import SecretBox
    from src.app.application.common.ports.task_queue import TaskQueue
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.domain.ai.catalog import ModelCatalogRepository
    from src.app.domain.ai.providers import ProviderRepository
    from src.app.domain.workspaces.organizations import (
        OrganizationActivityLog,
        OrganizationId,
        OrganizationRepository,
    )

REFRESHES_PER_MINUTE = 1


class ListOrganizationProviders:
    def __init__(self, providers: ProviderRepository) -> None:
        self._providers = providers

    async def execute(self, actor: Principal, organization_id: OrganizationId) -> list[ProviderDTO]:
        assert_can_in_organization(actor, organization_id, OrgPermission.MANAGE)
        listing = await self._providers.listing_of(ProviderScope.of_organization(organization_id))
        return [provider_dto(found.provider, found.created_by) for found in listing]


class AddOrganizationProvider:
    def __init__(
        self,
        providers: ProviderRepository,
        organizations: OrganizationRepository,
        unit_of_work: UnitOfWork,
        activity: OrganizationActivityLog,
        box: SecretBox,
        addresses: OutboundAddresses,
        queue: TaskQueue,
        *,
        allow_private: bool,
    ) -> None:
        self._providers = providers
        self._organizations = organizations
        self._unit_of_work = unit_of_work
        self._activity = activity
        self._box = box
        self._queue = queue
        self._base_urls = BaseUrls(addresses, allow_private=allow_private)

    async def execute(
        self,
        actor: Principal,
        organization_id: OrganizationId,
        *,
        kind: str,
        name: str,
        api_key: str,
        base_url: str | None,
    ) -> ProviderDTO:
        assert_can_in_organization(actor, organization_id, OrgPermission.OWN)
        provider_kind, checked_name, key, url = await validated_new(
            self._base_urls, kind, name, api_key, base_url
        )
        provider_id = uuid.uuid7()
        sealed = seal_key(self._box, key, provider_id, provider_kind, url)
        await lock_organization(self._organizations, actor, organization_id, OrgPermission.OWN)
        scope = ProviderScope.of_organization(organization_id)
        if await self._providers.count(scope) >= MAX_PROVIDERS:
            raise ProviderLimitError
        if await self._providers.name_taken(scope, checked_name):
            raise ProviderNameTakenError
        now = datetime.now(UTC)
        provider = new_provider(
            provider_id=provider_id,
            scope=scope,
            kind=provider_kind,
            name=checked_name,
            url=url,
            sealed=sealed,
            key=key,
            created_by=actor.user_id,
            now=now,
        )
        await self._providers.add(provider)
        await self._activity.record(
            organization_id,
            actor.user_id,
            OrgAction.AI_PROVIDER_ADDED,
            {"provider_id": str(provider_id), "kind": provider_kind.value, "name": checked_name},
            now,
        )
        await enqueue_refresh(self._queue, provider_id, organization_id=organization_id.value)
        await self._unit_of_work.commit()
        return provider_dto(provider, None)


class ChangeOrganizationProvider:
    def __init__(
        self,
        providers: ProviderRepository,
        organizations: OrganizationRepository,
        unit_of_work: UnitOfWork,
        activity: OrganizationActivityLog,
        box: SecretBox,
        addresses: OutboundAddresses,
        queue: TaskQueue,
        *,
        allow_private: bool,
    ) -> None:
        self._providers = providers
        self._organizations = organizations
        self._unit_of_work = unit_of_work
        self._activity = activity
        self._box = box
        self._queue = queue
        self._base_urls = BaseUrls(addresses, allow_private=allow_private)

    async def execute(
        self,
        actor: Principal,
        organization_id: OrganizationId,
        provider_id: uuid.UUID,
        *,
        name: str | None = None,
        api_key: str | None = None,
        base_url: str | None = None,
        disabled: bool | None = None,
    ) -> ProviderDTO:
        assert_can_in_organization(actor, organization_id, OrgPermission.OWN)
        scope = ProviderScope.of_organization(organization_id)
        current = await self._providers.get_in(scope, provider_id)
        if current is None:
            raise ProviderNotFoundError
        prepared = await prepared_change(
            self._base_urls, self._box, current, name=name, api_key=api_key, base_url=base_url
        )
        await lock_organization(self._organizations, actor, organization_id, OrgPermission.OWN)
        if prepared.name is not None and await self._providers.name_taken(
            scope, prepared.name, other_than=provider_id
        ):
            raise ProviderNameTakenError
        now = datetime.now(UTC)
        changed = await self._providers.change(
            scope,
            provider_id,
            ProviderChange(
                name=prepared.name,
                base_url=prepared.url,
                key_sealed=prepared.sealed,
                key_hint=prepared.hint,
                disabled=disabled,
            ),
            now,
        )
        if changed is None:
            raise ProviderNotFoundError
        fields = changed_fields(current, prepared)
        was_disabled = current.disabled_at is not None
        if disabled is not None and disabled != was_disabled:
            fields.append("disabled" if disabled else "enabled")
        if fields:
            await self._activity.record(
                organization_id,
                actor.user_id,
                OrgAction.AI_PROVIDER_CHANGED,
                {"provider_id": str(provider_id), "fields": fields},
                now,
            )
        if changed.disabled_at is None and (prepared.sealed is not None or was_disabled):
            await enqueue_refresh(self._queue, provider_id, organization_id=organization_id.value)
        await self._unit_of_work.commit()
        return provider_dto(changed, None)


class RemoveOrganizationProvider:
    """A reference from any team of the organisation - an archived one too - refuses with
    `409 ai_provider_in_use`; only the legacy `agent` assignments go with the provider."""

    def __init__(
        self,
        providers: ProviderRepository,
        organizations: OrganizationRepository,
        unit_of_work: UnitOfWork,
        activity: OrganizationActivityLog,
    ) -> None:
        self._providers = providers
        self._organizations = organizations
        self._unit_of_work = unit_of_work
        self._activity = activity

    async def execute(
        self, actor: Principal, organization_id: OrganizationId, provider_id: uuid.UUID
    ) -> None:
        assert_can_in_organization(actor, organization_id, OrgPermission.OWN)
        await lock_organization(self._organizations, actor, organization_id, OrgPermission.OWN)
        removed = await self._providers.remove(
            ProviderScope.of_organization(organization_id), provider_id
        )
        if removed is None:
            raise ProviderNotFoundError
        await self._activity.record(
            organization_id,
            actor.user_id,
            OrgAction.AI_PROVIDER_REMOVED,
            {"provider_id": str(provider_id), "name": removed.name},
            datetime.now(UTC),
        )
        await self._unit_of_work.commit()


class TestOrganizationProvider:
    """An explicit test of an organisation key. Its usage row belongs to the organisation and
    to no team's budget (D15)."""

    def __init__(
        self,
        providers: ProviderRepository,
        organizations: OrganizationRepository,
        unit_of_work: UnitOfWork,
        activity: OrganizationActivityLog,
        box: SecretBox,
        probe: ProviderProbe,
        limiter: RateLimiter,
        ledger: AiLedger,
    ) -> None:
        self._providers = providers
        self._organizations = organizations
        self._unit_of_work = unit_of_work
        self._activity = activity
        self._box = box
        self._probe = probe
        self._limiter = limiter
        self._ledger = ledger

    async def execute(
        self,
        actor: Principal,
        organization_id: OrganizationId,
        provider_id: uuid.UUID,
        model: str,
    ) -> TestResultDTO:
        assert_can_in_organization(actor, organization_id, OrgPermission.OWN)
        chosen = model.strip()
        if not 1 <= len(chosen) <= MAX_MODEL:
            raise InvalidModelError(f"A model is 1 to {MAX_MODEL} characters.")
        scope = ProviderScope.of_organization(organization_id)
        provider = await self._providers.get_in(scope, provider_id)
        if provider is None:
            raise ProviderNotFoundError
        await spend_test(self._limiter, scope)
        key = open_key(self._box, provider)
        await self._unit_of_work.rollback()

        result = await self._probe.probe(
            ProbeTarget(
                kind=provider.kind,
                endpoint=provider.endpoint,
                pinned=True,
                model=chosen,
                max_output_tokens=TEST_OUTPUT_TOKENS,
            ),
            key,
        )
        await lock_organization(self._organizations, actor, organization_id, OrgPermission.OWN)
        await record_test_usage(self._ledger, scope, provider, chosen, result, actor.user_id.value)
        status = status_after_test(result.outcome)
        now = datetime.now(UTC)
        await self._providers.record_test(
            provider_id,
            status,
            None if result.outcome is ProbeOutcome.OK else result.outcome.value,
            now,
        )
        await self._activity.record(
            organization_id,
            actor.user_id,
            OrgAction.AI_PROVIDER_TESTED,
            {"provider_id": str(provider_id), "model": chosen, "outcome": result.outcome.value},
            now,
        )
        await self._unit_of_work.commit()
        return TestResultDTO(
            ok=result.outcome is ProbeOutcome.OK,
            outcome=result.outcome.value,
            latency_ms=result.latency_ms,
            reply=result.reply,
            cost_usd=result.cost_usd,
            balance_usd=result.balance_usd,
            status=(status or provider.status).value,
        )


class RequestOrganizationCatalogRefresh:
    def __init__(
        self,
        providers: ProviderRepository,
        queue: TaskQueue,
        limiter: RateLimiter,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._providers = providers
        self._queue = queue
        self._limiter = limiter
        self._unit_of_work = unit_of_work

    async def execute(
        self, actor: Principal, organization_id: OrganizationId, provider_id: uuid.UUID
    ) -> None:
        assert_can_in_organization(actor, organization_id, OrgPermission.MANAGE)
        provider = await self._providers.get_in(
            ProviderScope.of_organization(organization_id), provider_id
        )
        if provider is None:
            raise ProviderNotFoundError
        try:
            decision = await self._limiter.consume(
                f"ai:catalog:{provider_id}", limit=REFRESHES_PER_MINUTE, window_seconds=60
            )
        except RateLimiterUnavailableError:
            raise CatalogRefreshLimitError(60) from None
        if not decision.allowed:
            raise CatalogRefreshLimitError(decision.retry_after_seconds)
        await enqueue_refresh(self._queue, provider.id, organization_id=organization_id.value)
        await self._unit_of_work.commit()


class BrowseOrganizationCatalog:
    def __init__(self, providers: ProviderRepository, catalog: ModelCatalogRepository) -> None:
        self._providers = providers
        self._catalog = catalog

    async def execute(
        self, actor: Principal, organization_id: OrganizationId, provider_id: uuid.UUID
    ) -> CatalogDTO:
        assert_can_in_organization(actor, organization_id, OrgPermission.MANAGE)
        provider = await self._providers.get_in(
            ProviderScope.of_organization(organization_id), provider_id
        )
        state = None if provider is None else await self._catalog.state(provider_id)
        if provider is None or state is None:
            raise ProviderNotFoundError
        return catalog_dto(provider_id, state, await self._catalog.for_provider(provider_id))
