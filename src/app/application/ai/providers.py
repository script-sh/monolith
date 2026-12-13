from __future__ import annotations

import ipaddress
import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final
from urllib.parse import urlsplit

from src.app.application.ai.budget import record_test_usage
from src.app.application.ai.catalog_task import enqueue_refresh
from src.app.application.common.policies.access_policy import Permission, assert_can
from src.app.application.common.ports.ai_models import ProbeOutcome, ProbeTarget
from src.app.application.common.ports.outbound_addresses import AddressCheck
from src.app.application.common.ports.rate_limiter import RateLimiterUnavailableError
from src.app.application.common.ports.secret_box import SecretBoxUnavailableError
from src.app.core.errors.base import (
    ConflictError,
    NotFoundError,
    ServiceUnavailableError,
    TooManyRequestsError,
    ValidationError,
)
from src.app.domain.ai.providers import (
    MAX_BASE_URL,
    MAX_KEY,
    MAX_MODEL,
    MAX_NAME,
    MAX_PROVIDERS,
    STATUS_AFTER,
    Provider,
    ProviderChange,
    ProviderFailure,
    ProviderKind,
    ProviderScope,
    ProviderStatus,
    bound_sealing_context,
    key_hint,
    sealing_context,
)
from src.app.domain.workspaces.activity import Action
from src.app.domain.workspaces.errors import OrganizationManagedError, WorkspaceNotFoundError
from src.app.domain.workspaces.notifications import is_public_address

if TYPE_CHECKING:
    from decimal import Decimal

    from src.app.application.common.policies.access_policy import Principal
    from src.app.application.common.ports.ai_ledger import AiLedger
    from src.app.application.common.ports.ai_models import ProviderProbe
    from src.app.application.common.ports.outbound_addresses import OutboundAddresses
    from src.app.application.common.ports.rate_limiter import RateLimiter
    from src.app.application.common.ports.secret_box import SecretBox
    from src.app.application.common.ports.task_queue import TaskQueue
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.domain.ai.providers import ProviderListing, ProviderRepository
    from src.app.domain.users.value_objects.user_id import UserId
    from src.app.domain.workspaces.activity import ActivityLog
    from src.app.domain.workspaces.repositories import WorkspaceRepository
    from src.app.domain.workspaces.value_objects import WorkspaceId

logger = logging.getLogger(__name__)

TESTS_PER_MINUTE: Final = 10
TEST_OUTPUT_TOKENS: Final = 256


class AiProvidersDisabledError(ServiceUnavailableError):
    code = "ai_providers_disabled"

    def __init__(self) -> None:
        super().__init__("Model providers are not available on this deployment.")


class InvalidBaseUrlError(ValidationError):
    code = "ai_invalid_base_url"
    field = "base_url"


class ProviderKeyRequiredError(ValidationError):
    code = "ai_key_required"
    field = "api_key"

    def __init__(self) -> None:
        super().__init__("Pointing a provider at another base URL needs its API key again.")


class InvalidProviderKindError(ValidationError):
    field = "kind"


class InvalidProviderNameError(ValidationError):
    field = "name"


class InvalidApiKeyError(ValidationError):
    field = "api_key"


class InvalidModelError(ValidationError):
    field = "model"


class ProviderNameTakenError(ConflictError):
    code = "ai_provider_name_taken"
    field = "name"

    def __init__(self) -> None:
        super().__init__("This workspace already has a provider with that name.")


class ProviderLimitError(ConflictError):
    code = "ai_provider_limit"

    def __init__(self) -> None:
        super().__init__(f"A workspace may have at most {MAX_PROVIDERS} model providers.")


class ProviderNotFoundError(NotFoundError):
    code = "ai_provider_not_found"

    def __init__(self) -> None:
        super().__init__("No such model provider.")


class ProviderInUseError(ConflictError):
    code = "ai_provider_in_use"

    def __init__(self) -> None:
        super().__init__("A purpose still uses this provider; assign another one first.")


class ProviderTestLimitError(TooManyRequestsError):
    code = "ai_test_rate_limited"

    def __init__(self, retry_after_seconds: int) -> None:
        super().__init__("Too many provider tests; try again shortly.", retry_after_seconds)


@dataclass(frozen=True, slots=True)
class ProviderDTO:
    id: uuid.UUID
    kind: str
    funding: str
    name: str
    base_url: str | None
    key_hint: str
    status: str
    last_error: str | None
    last_error_at: datetime | None
    last_used_at: datetime | None
    last_tested_at: datetime | None
    disabled: bool
    created_by: str | None
    created_at: datetime
    organization_id: uuid.UUID | None = None


@dataclass(frozen=True, slots=True)
class TestResultDTO:
    ok: bool
    outcome: str
    latency_ms: int
    reply: str | None
    cost_usd: Decimal | None
    balance_usd: Decimal | None
    status: str


def provider_dto(provider: Provider, created_by: str | None) -> ProviderDTO:
    return ProviderDTO(
        id=provider.id,
        kind=provider.kind.value,
        funding=provider.funding.value,
        name=provider.name,
        base_url=provider.base_url,
        key_hint=provider.key_hint,
        status=provider.status.value,
        last_error=provider.last_error,
        last_error_at=provider.last_error_at,
        last_used_at=provider.last_used_at,
        last_tested_at=provider.last_tested_at,
        disabled=provider.disabled_at is not None,
        created_by=created_by,
        created_at=provider.created_at,
        organization_id=(
            None if provider.scope.organization_id is None else provider.scope.organization_id.value
        ),
    )


def _name(raw: str) -> str:
    name = raw.strip()
    if not 1 <= len(name) <= MAX_NAME:
        raise InvalidProviderNameError(f"A name is 1 to {MAX_NAME} characters.")
    return name


def _key(raw: str) -> str:
    key = raw.strip()
    if not 1 <= len(key) <= MAX_KEY or any(char.isspace() for char in key):
        raise InvalidApiKeyError(f"An API key is 1 to {MAX_KEY} characters with no spaces.")
    return key


def _base_url_shape(raw: str, *, allow_private: bool) -> str:
    url = raw.strip()
    parts = urlsplit(url)
    if len(url) > MAX_BASE_URL:
        raise InvalidBaseUrlError("The base URL is too long.")
    if parts.scheme != "https" and not (allow_private and parts.scheme == "http"):
        raise InvalidBaseUrlError("A base URL must start with https://.")
    if not parts.hostname or parts.username or parts.password:
        raise InvalidBaseUrlError("A base URL needs a host and no credentials.")
    if parts.query or parts.fragment:
        raise InvalidBaseUrlError("A base URL has no query or fragment.")
    try:
        ipaddress.ip_address(parts.hostname)
    except ValueError:
        return url.rstrip("/")
    if not allow_private and not is_public_address(parts.hostname):
        raise InvalidBaseUrlError("A base URL cannot point at a private or local address.")
    return url.rstrip("/")


_ADDRESS_MESSAGES: Final = {
    AddressCheck.NOT_HTTPS: "A base URL must start with https://.",
    AddressCheck.BLOCKED_ADDRESS: "This host resolves to a private or local address.",
    AddressCheck.UNRESOLVABLE_HOST: "This host does not resolve.",
    AddressCheck.INVALID_URL: "This is not a usable URL.",
}


class BaseUrls:
    def __init__(self, addresses: OutboundAddresses, *, allow_private: bool) -> None:
        self._addresses = addresses
        self._allow_private = allow_private

    async def checked(self, raw: str) -> str:
        url = _base_url_shape(raw, allow_private=self._allow_private)
        verdict = await self._addresses.check(url)
        if verdict is not AddressCheck.OK:
            raise InvalidBaseUrlError(_ADDRESS_MESSAGES[verdict])
        return url


async def validated_new(
    base_urls: BaseUrls, kind: str, name: str, api_key: str, base_url: str | None
) -> tuple[ProviderKind, str, str, str | None]:
    try:
        provider_kind = ProviderKind(kind)
    except ValueError as exc:
        raise InvalidProviderKindError("Unknown provider kind.") from exc
    checked_name = _name(name)
    key = _key(api_key)
    if provider_kind is ProviderKind.OPENAI_COMPATIBLE:
        if base_url is None:
            raise InvalidBaseUrlError("An OpenAI-compatible provider needs a base URL.")
        url: str | None = await base_urls.checked(base_url)
    elif base_url is not None:
        raise InvalidBaseUrlError("Only an OpenAI-compatible provider takes a base URL.")
    else:
        url = None
    return provider_kind, checked_name, key, url


def new_provider(
    *,
    provider_id: uuid.UUID,
    scope: ProviderScope,
    kind: ProviderKind,
    name: str,
    url: str | None,
    sealed: bytes,
    key: str,
    created_by: UserId,
    now: datetime,
) -> Provider:
    return Provider(
        id=provider_id,
        scope=scope,
        kind=kind,
        name=name,
        base_url=url,
        key_sealed=sealed,
        key_hint=key_hint(key),
        status=ProviderStatus.OK,
        last_error=None,
        last_error_at=None,
        last_used_at=None,
        last_tested_at=None,
        disabled_at=None,
        created_by=created_by,
        created_at=now,
    )


@dataclass(frozen=True, slots=True)
class PreparedChange:
    name: str | None
    url: str | None
    sealed: bytes | None
    hint: str | None


async def prepared_change(
    base_urls: BaseUrls,
    box: SecretBox,
    current: Provider,
    *,
    name: str | None,
    api_key: str | None,
    base_url: str | None,
) -> PreparedChange:
    checked_name = None if name is None else _name(name)
    url = None
    if base_url is not None:
        if current.kind is not ProviderKind.OPENAI_COMPATIBLE:
            raise InvalidBaseUrlError("Only an OpenAI-compatible provider takes a base URL.")
        url = await base_urls.checked(base_url)
    if url is not None and url != current.base_url and api_key is None:
        raise ProviderKeyRequiredError
    sealed = hint = None
    if api_key is not None:
        key = _key(api_key)
        sealed = seal_key(box, key, current.id, current.kind, url or current.base_url)
        hint = key_hint(key)
    return PreparedChange(checked_name, url, sealed, hint)


def changed_fields(current: Provider, prepared: PreparedChange) -> list[str]:
    return [
        field
        for field, value in (
            ("name", prepared.name is not None and prepared.name != current.name),
            ("base_url", prepared.url is not None and prepared.url != current.base_url),
            ("api_key", prepared.sealed is not None),
        )
        if value
    ]


class ListProviders:
    def __init__(self, providers: ProviderRepository) -> None:
        self._providers = providers

    async def execute(self, actor: Principal, workspace_id: WorkspaceId) -> list[ProviderDTO]:
        assert_can(actor, workspace_id, Permission.MANAGE)
        listing: list[ProviderListing] = await self._providers.listing(workspace_id)
        return [provider_dto(found.provider, found.created_by) for found in listing]


class AddProvider:
    def __init__(
        self,
        providers: ProviderRepository,
        workspaces: WorkspaceRepository,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
        box: SecretBox,
        addresses: OutboundAddresses,
        queue: TaskQueue,
        *,
        allow_private: bool,
    ) -> None:
        self._queue = queue
        self._providers = providers
        self._workspaces = workspaces
        self._unit_of_work = unit_of_work
        self._activity = activity
        self._box = box
        self._base_urls = BaseUrls(addresses, allow_private=allow_private)

    async def execute(
        self,
        actor: Principal,
        workspace_id: WorkspaceId,
        *,
        kind: str,
        name: str,
        api_key: str,
        base_url: str | None,
    ) -> ProviderDTO:
        assert_can(actor, workspace_id, Permission.MANAGE)
        provider_kind, checked_name, key, url = await validated_new(
            self._base_urls, kind, name, api_key, base_url
        )
        provider_id = uuid.uuid7()
        sealed = seal_key(self._box, key, provider_id, provider_kind, url)
        await lock_standalone(self._workspaces, workspace_id)
        scope = ProviderScope.of_workspace(workspace_id)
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
            workspace_id,
            actor.user_id,
            Action.AI_PROVIDER_ADDED,
            {"provider_id": str(provider_id), "kind": provider_kind.value, "name": checked_name},
            now,
        )
        await enqueue_refresh(self._queue, provider_id, workspace_id=workspace_id.value)
        await self._unit_of_work.commit()
        return provider_dto(provider, None)


async def lock_standalone(workspaces: WorkspaceRepository, workspace_id: WorkspaceId) -> None:
    """The workspace row first, then its scope read again: a move into an organisation may have
    committed since the caller's checks, and from then on the organisation owns the providers."""
    team = await workspaces.lock(workspace_id)
    if team is None:
        raise WorkspaceNotFoundError
    if team.organization_id is not None:
        raise OrganizationManagedError


def seal_key(
    box: SecretBox, key: str, provider_id: uuid.UUID, kind: ProviderKind, base_url: str | None
) -> bytes:
    try:
        return box.seal(key.encode(), bound_sealing_context(provider_id, kind, base_url))
    except SecretBoxUnavailableError:
        raise AiProvidersDisabledError from None


def open_key(box: SecretBox, provider: Provider) -> str:
    """Bound to the kind and endpoint first; a row sealed before that binding existed opens
    under its id alone, and is re-sealed the next time its key is sent."""
    try:
        try:
            bound = bound_sealing_context(provider.id, provider.kind, provider.base_url)
            return box.open(provider.key_sealed, bound).decode()
        except ValueError:
            return box.open(provider.key_sealed, sealing_context(provider.id)).decode()
    except SecretBoxUnavailableError:
        raise AiProvidersDisabledError from None
    except ValueError:
        logger.warning("ai_provider_key_unreadable", extra={"provider_id": str(provider.id)})
        raise AiProvidersDisabledError from None


class ChangeProvider:
    def __init__(
        self,
        providers: ProviderRepository,
        workspaces: WorkspaceRepository,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
        box: SecretBox,
        addresses: OutboundAddresses,
        queue: TaskQueue,
        *,
        allow_private: bool,
    ) -> None:
        self._queue = queue
        self._providers = providers
        self._workspaces = workspaces
        self._unit_of_work = unit_of_work
        self._activity = activity
        self._box = box
        self._base_urls = BaseUrls(addresses, allow_private=allow_private)

    async def execute(
        self,
        actor: Principal,
        workspace_id: WorkspaceId,
        provider_id: uuid.UUID,
        *,
        name: str | None = None,
        api_key: str | None = None,
        base_url: str | None = None,
        disabled: bool | None = None,
    ) -> ProviderDTO:
        assert_can(actor, workspace_id, Permission.MANAGE)
        current = await self._providers.get(workspace_id, provider_id)
        if current is None:
            raise ProviderNotFoundError
        prepared = await prepared_change(
            self._base_urls, self._box, current, name=name, api_key=api_key, base_url=base_url
        )
        checked_name, url, sealed, hint = (
            prepared.name,
            prepared.url,
            prepared.sealed,
            prepared.hint,
        )

        await lock_standalone(self._workspaces, workspace_id)
        scope = ProviderScope.of_workspace(workspace_id)
        if checked_name is not None and await self._providers.name_taken(
            scope, checked_name, other_than=provider_id
        ):
            raise ProviderNameTakenError
        now = datetime.now(UTC)
        changed = await self._providers.change(
            scope,
            provider_id,
            ProviderChange(
                name=checked_name,
                base_url=url,
                key_sealed=sealed,
                key_hint=hint,
                disabled=disabled,
            ),
            now,
        )
        if changed is None:
            raise ProviderNotFoundError
        fields = changed_fields(current, prepared)
        if fields:
            details: dict[str, object] = {"provider_id": str(provider_id), "fields": fields}
            if hint is not None:
                details["key_hint"] = hint
            await self._activity.record(
                workspace_id, actor.user_id, Action.AI_PROVIDER_CHANGED, details, now
            )
        was_disabled = current.disabled_at is not None
        if disabled is not None and disabled != was_disabled:
            await self._activity.record(
                workspace_id,
                actor.user_id,
                Action.AI_PROVIDER_DISABLED if disabled else Action.AI_PROVIDER_ENABLED,
                {"provider_id": str(provider_id)},
                now,
            )
        if changed.disabled_at is None and (sealed is not None or was_disabled):
            await enqueue_refresh(self._queue, provider_id, workspace_id=workspace_id.value)
        await self._unit_of_work.commit()
        return provider_dto(changed, None)


class RemoveProvider:
    def __init__(
        self,
        providers: ProviderRepository,
        workspaces: WorkspaceRepository,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
    ) -> None:
        self._providers = providers
        self._workspaces = workspaces
        self._unit_of_work = unit_of_work
        self._activity = activity

    async def execute(
        self, actor: Principal, workspace_id: WorkspaceId, provider_id: uuid.UUID
    ) -> None:
        assert_can(actor, workspace_id, Permission.MANAGE)
        await lock_standalone(self._workspaces, workspace_id)
        removed = await self._providers.remove(
            ProviderScope.of_workspace(workspace_id), provider_id
        )
        if removed is None:
            raise ProviderNotFoundError
        await self._activity.record(
            workspace_id,
            actor.user_id,
            Action.AI_PROVIDER_REMOVED,
            {"provider_id": str(provider_id), "name": removed.name},
            datetime.now(UTC),
        )
        await self._unit_of_work.commit()


_FAILURE_OF: Final = {
    ProbeOutcome.INSUFFICIENT_FUNDS: ProviderFailure.INSUFFICIENT_FUNDS,
    ProbeOutcome.INVALID_KEY: ProviderFailure.INVALID_KEY,
    ProbeOutcome.PROVIDER_DOWN: ProviderFailure.PROVIDER_DOWN,
}


def status_after_test(outcome: ProbeOutcome) -> ProviderStatus | None:
    if outcome is ProbeOutcome.OK:
        return ProviderStatus.OK
    failure = _FAILURE_OF.get(outcome)
    return None if failure is None else STATUS_AFTER[failure]


class TestProvider:
    def __init__(
        self,
        providers: ProviderRepository,
        workspaces: WorkspaceRepository,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
        box: SecretBox,
        probe: ProviderProbe,
        limiter: RateLimiter,
        ledger: AiLedger,
    ) -> None:
        self._providers = providers
        self._workspaces = workspaces
        self._unit_of_work = unit_of_work
        self._activity = activity
        self._box = box
        self._probe = probe
        self._limiter = limiter
        self._ledger = ledger

    async def execute(
        self,
        actor: Principal,
        workspace_id: WorkspaceId,
        provider_id: uuid.UUID,
        model: str,
    ) -> TestResultDTO:
        assert_can(actor, workspace_id, Permission.MANAGE)
        chosen = model.strip()
        if not 1 <= len(chosen) <= MAX_MODEL:
            raise InvalidModelError(f"A model is 1 to {MAX_MODEL} characters.")
        provider = await self._providers.get(workspace_id, provider_id)
        if provider is None:
            raise ProviderNotFoundError
        if provider.scope.organization_id is not None:
            raise OrganizationManagedError
        await spend_test(self._limiter, provider.scope)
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
        await self._workspaces.lock(workspace_id)
        await record_test_usage(
            self._ledger,
            ProviderScope.of_workspace(workspace_id),
            provider,
            chosen,
            result,
            actor.user_id.value,
        )

        status = status_after_test(result.outcome)
        now = datetime.now(UTC)
        await self._providers.record_test(
            provider_id,
            status,
            None if result.outcome is ProbeOutcome.OK else result.outcome.value,
            now,
        )
        await self._activity.record(
            workspace_id,
            actor.user_id,
            Action.AI_PROVIDER_TESTED,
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


async def spend_test(limiter: RateLimiter, scope: ProviderScope) -> None:
    if scope.organization_id is not None:
        key = f"ai:test:org:{scope.organization_id.value}"
    else:
        assert scope.workspace_id is not None
        key = f"ai:test:{scope.workspace_id.value}"
    try:
        decision = await limiter.consume(key, limit=TESTS_PER_MINUTE, window_seconds=60)
    except RateLimiterUnavailableError:
        raise ProviderTestLimitError(60) from None
    if not decision.allowed:
        raise ProviderTestLimitError(decision.retry_after_seconds)
