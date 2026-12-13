from __future__ import annotations

import uuid
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final

from src.app.application.ai.assignments import (
    AssignmentTestFailedError,
    InvalidMaxOutputTokensError,
    InvalidPriceError,
    ProviderIsDisabledError,
    check_prices,
)
from src.app.application.ai.budget import BudgetNeedsCostError, record_test_usage
from src.app.application.ai.errors import EffortUnsupportedError, ModelUnavailableError
from src.app.application.ai.providers import (
    InvalidModelError,
    ProviderNotFoundError,
    open_key,
    spend_test,
    status_after_test,
)
from src.app.application.common.policies.access_policy import Permission, assert_can
from src.app.application.common.ports.ai_models import ProbeOutcome, ProbeTarget
from src.app.core.errors.base import (
    ConflictError,
    FieldError,
    NotFoundError,
    ValidationError,
)
from src.app.domain.ai.assignments import (
    DEFAULT_OUTPUT_TOKENS,
    MAX_OUTPUT_TOKENS,
    MIN_OUTPUT_TOKENS,
    Purpose,
)
from src.app.domain.ai.budget import has_cost_source
from src.app.domain.ai.chat_models import (
    MAX_CHAT_MODEL_ID,
    MAX_CHAT_MODELS,
    MAX_LABEL,
    PLATFORM,
    ChatModel,
    ChatModelChange,
    Effort,
    ModelRef,
    NotSelectable,
    Unusable,
    platform_entry,
    selectable,
    unusable,
)
from src.app.domain.ai.providers import ProviderScope
from src.app.domain.workspaces.activity import Action

if TYPE_CHECKING:
    from decimal import Decimal

    from src.app.application.ai.resolve import ResolveModel
    from src.app.application.common.policies.access_policy import Principal
    from src.app.application.common.ports.ai_ledger import AiLedger
    from src.app.application.common.ports.ai_models import ProviderProbe, Route
    from src.app.application.common.ports.rate_limiter import RateLimiter
    from src.app.application.common.ports.secret_box import SecretBox
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.domain.ai.budget import BudgetRepository
    from src.app.domain.ai.catalog import CatalogEntry, ModelCatalogRepository
    from src.app.domain.ai.chat_models import ChatModelListing, ChatModelRepository
    from src.app.domain.ai.providers import Provider, ProviderRepository
    from src.app.domain.workspaces.activity import ActivityLog
    from src.app.domain.workspaces.repositories import WorkspaceRepository
    from src.app.domain.workspaces.value_objects import WorkspaceId

MAX_CONTEXT_WINDOW: Final = 100_000_000
EFFORTS: Final = tuple(effort.value for effort in Effort)


class ChatModelExistsError(ConflictError):
    code = "ai_chat_model_exists"

    def __init__(self) -> None:
        super().__init__("This model is already on the list.")


class ChatModelLimitError(ConflictError):
    code = "ai_chat_model_limit"

    def __init__(self) -> None:
        super().__init__(f"A workspace lists at most {MAX_CHAT_MODELS} chat models.")


class ChatModelIsDefaultError(ConflictError):
    code = "ai_chat_model_is_default"

    def __init__(self) -> None:
        super().__init__("Make another model the default before removing this one.")


class ChatModelNotFoundError(NotFoundError):
    code = "ai_chat_model_not_found"

    def __init__(self) -> None:
        super().__init__("No such chat model in this workspace.")


class ModelNotInCatalogError(ValidationError):
    code = "ai_model_not_in_catalog"
    field = "model"

    def __init__(self) -> None:
        super().__init__(
            "The provider does not list this model; refresh its catalogue or check the id."
        )


class ModelNoToolsError(ValidationError):
    code = "ai_model_no_tools"
    field = "model"

    def __init__(self) -> None:
        super().__init__("This model does not call tools, which the assistant needs.")


class ModelNeedsDetailsError(ValidationError):
    code = "ai_model_needs_details"

    def __init__(self, field: str, message: str) -> None:
        super().__init__(message)
        self.field_name = field

    @property
    def fields(self) -> list[FieldError]:
        return [FieldError(field=self.field_name, code=self.code, message=self.message)]


class InvalidLabelError(ValidationError):
    field = "label"


class InvalidContextWindowError(ValidationError):
    field = "context_window"


@dataclass(frozen=True, slots=True)
class ChatModelDTO:
    id: uuid.UUID
    source: str
    provider_id: uuid.UUID | None
    provider_name: str | None
    provider_kind: str | None
    model: str | None
    name: str | None
    label: str | None
    is_default: bool
    max_output_tokens: int
    input_usd_per_mtok: Decimal | None
    output_usd_per_mtok: Decimal | None
    price_source: str | None
    price_known: bool
    override: bool
    context_window: int | None
    tool_calling: bool | None
    forced_tools: bool
    efforts: list[str]
    missing: bool
    usable: bool
    unavailable_reason: str | None
    created_at: datetime


def describe(
    found: ChatModelListing,
    *,
    has_budget: bool,
    platform_usable: bool,
    platform_effort: bool = False,
) -> ChatModelDTO:
    entry = found.entry
    model = found.effective()
    reason: Unusable | None
    if entry.ref.platform:
        reason = None if platform_usable else Unusable.PROVIDER
    elif not found.provider_usable:
        reason = Unusable.PROVIDER
    else:
        reason = unusable(model)
        if (
            reason is None
            and has_budget
            and found.provider_kind is not None
            and not has_cost_source(
                found.provider_kind,
                None if model.prices is None else model.prices[0],
                Purpose.AGENT,
                None,
            )
        ):
            reason = Unusable.PRICE
    return ChatModelDTO(
        id=entry.id,
        source="platform" if entry.ref.platform else "workspace",
        provider_id=entry.ref.provider_id,
        provider_name=found.provider_name,
        provider_kind=None if found.provider_kind is None else found.provider_kind.value,
        model=entry.ref.model,
        name=model.name,
        label=entry.label,
        is_default=entry.is_default,
        max_output_tokens=entry.max_output_tokens,
        input_usd_per_mtok=None if model.prices is None else model.prices[0],
        output_usd_per_mtok=None if model.prices is None else model.prices[1],
        price_source=model.price_source,
        price_known=model.prices is not None,
        override=entry.override is not None,
        context_window=model.context_window,
        tool_calling=True if entry.ref.platform else model.tool_calling,
        forced_tools=model.forced_tools,
        efforts=list(EFFORTS)
        if (platform_effort if entry.ref.platform else model.supports_effort)
        else [],
        missing=False if entry.ref.platform else model.missing,
        usable=reason is None,
        unavailable_reason=None if reason is None else reason.value,
        created_at=entry.created_at,
    )


async def described(
    models: ChatModelRepository,
    budgets: BudgetRepository,
    resolve: ResolveModel,
    workspace_id: WorkspaceId,
) -> list[ChatModelDTO]:
    has_budget = await budgets.get(workspace_id) is not None
    platform = await resolve.usable_chat(workspace_id, PLATFORM, platform_allowed=True)
    return [
        describe(
            found,
            has_budget=has_budget,
            platform_usable=platform is not None,
            platform_effort=resolve.platform_effort,
        )
        for found in await models.listing(workspace_id)
    ]


def _label(raw: str | None) -> str | None:
    if raw is None:
        return None
    label = raw.strip()
    if not 1 <= len(label) <= MAX_LABEL:
        raise InvalidLabelError(f"A label is 1 to {MAX_LABEL} characters.")
    return label


def _context_window(raw: int | None) -> int | None:
    if raw is not None and not 1 <= raw <= MAX_CONTEXT_WINDOW:
        raise InvalidContextWindowError("The context window is a positive number of tokens.")
    return raw


def _prices(
    input_price: Decimal | None, output_price: Decimal | None
) -> tuple[Decimal, Decimal] | None:
    check_prices(input_price, output_price)
    if input_price is None or output_price is None:
        return None
    return input_price, output_price


def _effort_unlisted(listed: CatalogEntry | None) -> bool:
    if listed is None or listed.listed.effort_style is None or listed.listed.effort is False:
        raise EffortUnsupportedError
    return listed.listed.effort is not True


def _refusal(reason: NotSelectable) -> Exception:
    if reason is NotSelectable.NOT_IN_CATALOG:
        return ModelNotInCatalogError()
    if reason is NotSelectable.MISSING:
        return ModelUnavailableError(Unusable.MISSING.value)
    if reason is NotSelectable.NO_TOOLS:
        return ModelNoToolsError()
    if reason is NotSelectable.TOOLS_UNKNOWN:
        return ModelNeedsDetailsError(
            "tool_calling",
            "The provider does not say whether this model calls tools; state it to have it tested.",
        )
    return ModelNeedsDetailsError(
        "input_usd_per_mtok", "The price of this model is not known; enter it."
    )


class ChatModelChoices:
    def __init__(
        self, models: ChatModelRepository, budgets: BudgetRepository, resolve: ResolveModel
    ) -> None:
        self._models = models
        self._budgets = budgets
        self._resolve = resolve

    async def listed(self, workspace_id: WorkspaceId) -> list[ChatModelDTO]:
        return await described(self._models, self._budgets, self._resolve, workspace_id)

    async def platform_route(self, workspace_id: WorkspaceId) -> Route | None:
        return await self._resolve.usable_chat(workspace_id, PLATFORM, platform_allowed=True)


class ListChatModels:
    def __init__(
        self, models: ChatModelRepository, budgets: BudgetRepository, resolve: ResolveModel
    ) -> None:
        self._models = models
        self._budgets = budgets
        self._resolve = resolve

    async def execute(self, actor: Principal, workspace_id: WorkspaceId) -> list[ChatModelDTO]:
        assert_can(actor, workspace_id, Permission.MANAGE)
        return await described(self._models, self._budgets, self._resolve, workspace_id)


@dataclass(frozen=True, slots=True)
class NewChatModel:
    provider_id: uuid.UUID | None
    model: str | None
    label: str | None = None
    max_output_tokens: int | None = None
    input_usd_per_mtok: Decimal | None = None
    output_usd_per_mtok: Decimal | None = None
    tool_calling: bool | None = None
    context_window: int | None = None
    effort: bool | None = None


class AddChatModel:
    def __init__(
        self,
        models: ChatModelRepository,
        providers: ProviderRepository,
        catalog: ModelCatalogRepository,
        budgets: BudgetRepository,
        workspaces: WorkspaceRepository,
        resolve: ResolveModel,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
        box: SecretBox,
        probe: ProviderProbe,
        limiter: RateLimiter,
        ledger: AiLedger,
    ) -> None:
        self._models = models
        self._providers = providers
        self._catalog = catalog
        self._budgets = budgets
        self._workspaces = workspaces
        self._resolve = resolve
        self._unit_of_work = unit_of_work
        self._activity = activity
        self._box = box
        self._probe = probe
        self._limiter = limiter
        self._ledger = ledger

    async def execute(
        self, actor: Principal, workspace_id: WorkspaceId, new: NewChatModel
    ) -> ChatModelDTO:
        assert_can(actor, workspace_id, Permission.MANAGE)
        label = _label(new.label)
        context_window = _context_window(new.context_window)
        prices = _prices(new.input_usd_per_mtok, new.output_usd_per_mtok)
        tokens = DEFAULT_OUTPUT_TOKENS if new.max_output_tokens is None else new.max_output_tokens
        if not MIN_OUTPUT_TOKENS <= tokens <= MAX_OUTPUT_TOKENS:
            raise InvalidMaxOutputTokensError(
                f"Output tokens are {MIN_OUTPUT_TOKENS} to {MAX_OUTPUT_TOKENS}."
            )
        if await self._models.count(workspace_id) >= MAX_CHAT_MODELS:
            raise ChatModelLimitError
        now = datetime.now(UTC)
        if new.provider_id is None:
            if prices is not None:
                raise InvalidPriceError
            if new.model is not None:
                raise InvalidModelError("The platform entry names no model.")
            if await self._models.find(workspace_id, PLATFORM) is not None:
                raise ChatModelExistsError
            entry = platform_entry(workspace_id, now, is_default=False)
            entry = replace(entry, label=label)
            return await self._insert(actor, workspace_id, entry, None)

        if new.model is None:
            raise InvalidModelError("Name the provider's model.")
        chosen = new.model.strip()
        if not 1 <= len(chosen) <= MAX_CHAT_MODEL_ID:
            raise InvalidModelError(f"A model is 1 to {MAX_CHAT_MODEL_ID} characters.")
        provider = await self._providers.get(workspace_id, new.provider_id)
        if provider is None:
            raise ProviderNotFoundError
        if provider.disabled_at is not None:
            raise ProviderIsDisabledError
        if await self._models.find(workspace_id, ModelRef(provider.id, chosen)) is not None:
            raise ChatModelExistsError
        listed = await self._catalog.entry(provider.id, chosen)
        state = await self._catalog.state(provider.id)
        reason = selectable(
            None if listed is None else listed.listed,
            missing_since=None if listed is None else listed.missing_since,
            catalog_complete=state is not None and state.complete,
            kind=provider.kind,
            stated_tools=new.tool_calling,
            override=prices,
        )
        if reason is not None:
            raise _refusal(reason)
        listed_tools = None if listed is None else listed.listed.tool_calling
        confirmed = listed_tools is not True
        effort_tested = new.effort is True and _effort_unlisted(listed)
        if confirmed or effort_tested:
            forced = listed is None or listed.listed.forced_tools is not False
            await self._test(
                actor,
                workspace_id,
                provider,
                chosen,
                tokens,
                prices,
                forced=forced,
                tools=confirmed,
                effort=effort_tested,
            )
        entry = ChatModel(
            id=uuid.uuid7(),
            workspace_id=workspace_id,
            ref=ModelRef(provider.id, chosen),
            label=label,
            is_default=False,
            max_output_tokens=tokens,
            input_usd_per_mtok=None if prices is None else prices[0],
            output_usd_per_mtok=None if prices is None else prices[1],
            tool_calling_confirmed=confirmed,
            effort_confirmed=effort_tested,
            context_window=context_window,
            verified_at=now if confirmed or effort_tested else None,
            created_by=actor.user_id,
            created_at=now,
        )
        listed_input = None if listed is None else listed.listed.input_usd_per_mtok
        effective_input = listed_input if prices is None else prices[0]
        return await self._insert(actor, workspace_id, entry, (provider, effective_input))

    async def _test(
        self,
        actor: Principal,
        workspace_id: WorkspaceId,
        provider: Provider,
        model: str,
        tokens: int,
        prices: tuple[Decimal, Decimal] | None,
        *,
        forced: bool,
        tools: bool,
        effort: bool,
    ) -> None:
        await spend_test(self._limiter, provider.scope)
        key = open_key(self._box, provider)
        await self._unit_of_work.rollback()
        target = ProbeTarget(
            kind=provider.kind,
            endpoint=provider.endpoint,
            pinned=True,
            model=model,
            max_output_tokens=tokens,
        )
        result = await self._probe.probe_agent(
            target, key, forced_tools=forced, tools=tools, effort=effort
        )
        await self._workspaces.lock(workspace_id)
        await record_test_usage(
            self._ledger,
            ProviderScope.of_workspace(workspace_id),
            provider,
            model,
            result,
            actor.user_id.value,
            (None, None) if prices is None else prices,
        )
        now = datetime.now(UTC)
        await self._providers.record_test(
            provider.id,
            status_after_test(result.outcome),
            None if result.outcome is ProbeOutcome.OK else result.outcome.value,
            now,
        )
        await self._activity.record(
            workspace_id,
            actor.user_id,
            Action.AI_PROVIDER_TESTED,
            {"provider_id": str(provider.id), "model": model, "outcome": result.outcome.value},
            now,
        )
        if result.outcome is not ProbeOutcome.OK:
            await self._unit_of_work.commit()
            raise AssignmentTestFailedError(result.outcome)

    async def _insert(
        self,
        actor: Principal,
        workspace_id: WorkspaceId,
        entry: ChatModel,
        priced: tuple[Provider, Decimal | None] | None,
    ) -> ChatModelDTO:
        await self._workspaces.lock(workspace_id)
        count = await self._models.count(workspace_id)
        if count >= MAX_CHAT_MODELS:
            raise ChatModelLimitError
        if priced is not None:
            provider, effective_input = priced
            current = await self._providers.get(workspace_id, provider.id)
            if current is None:
                raise ProviderNotFoundError
            if current.disabled_at is not None:
                raise ProviderIsDisabledError
            if await self._budgets.get(workspace_id) is not None and not has_cost_source(
                current.kind, effective_input, Purpose.AGENT, None
            ):
                await self._unit_of_work.commit()
                raise BudgetNeedsCostError
        entry = replace(entry, is_default=count == 0)
        if not await self._models.add(entry):
            raise ChatModelExistsError
        now = datetime.now(UTC)
        details = _details(entry)
        await self._activity.record(
            workspace_id, actor.user_id, Action.AI_CHAT_MODEL_ADDED, details, now
        )
        if entry.is_default:
            await self._activity.record(
                workspace_id, actor.user_id, Action.AI_CHAT_MODEL_DEFAULT_SET, details, now
            )
        await self._unit_of_work.commit()
        return await _one(self._models, self._budgets, self._resolve, workspace_id, entry.id)


class ChangeChatModel:
    def __init__(
        self,
        models: ChatModelRepository,
        providers: ProviderRepository,
        budgets: BudgetRepository,
        workspaces: WorkspaceRepository,
        resolve: ResolveModel,
        catalog: ModelCatalogRepository,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
    ) -> None:
        self._models = models
        self._providers = providers
        self._budgets = budgets
        self._workspaces = workspaces
        self._resolve = resolve
        self._catalog = catalog
        self._unit_of_work = unit_of_work
        self._activity = activity

    async def execute(
        self,
        actor: Principal,
        workspace_id: WorkspaceId,
        entry_id: uuid.UUID,
        change: ChatModelChange,
    ) -> ChatModelDTO:
        assert_can(actor, workspace_id, Permission.MANAGE)
        checked = ChatModelChange(
            label=_label(change.label),
            clear_label=change.clear_label,
            context_window=_context_window(change.context_window),
            clear_context_window=change.clear_context_window,
            prices=None if change.prices is None else _prices(*change.prices),
            clear_prices=change.clear_prices,
        )
        await self._workspaces.lock(workspace_id)
        current = await self._models.get(workspace_id, entry_id)
        if current is None:
            raise ChatModelNotFoundError
        if current.ref.platform and checked.prices is not None:
            raise InvalidPriceError
        if checked.clear_prices and current.ref.provider_id is not None:
            await self._price_rule(workspace_id, current)
        changed = await self._models.change(workspace_id, entry_id, checked)
        if changed is None:
            raise ChatModelNotFoundError
        await self._activity.record(
            workspace_id,
            actor.user_id,
            Action.AI_CHAT_MODEL_CHANGED,
            _details(changed),
            datetime.now(UTC),
        )
        await self._unit_of_work.commit()
        return await _one(self._models, self._budgets, self._resolve, workspace_id, entry_id)

    async def _price_rule(self, workspace_id: WorkspaceId, current: ChatModel) -> None:
        provider_id, model = current.ref.provider_id, current.ref.model
        if provider_id is None or model is None:
            return
        if await self._budgets.get(workspace_id) is None:
            return
        provider = await self._providers.get(workspace_id, provider_id)
        if provider is None:
            return
        listed = await self._catalog.entry(provider_id, model)
        listed_input = None if listed is None else listed.listed.input_usd_per_mtok
        if not has_cost_source(provider.kind, listed_input, Purpose.AGENT, None):
            raise BudgetNeedsCostError


class SetDefaultChatModel:
    def __init__(
        self,
        models: ChatModelRepository,
        budgets: BudgetRepository,
        workspaces: WorkspaceRepository,
        resolve: ResolveModel,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
    ) -> None:
        self._models = models
        self._budgets = budgets
        self._workspaces = workspaces
        self._resolve = resolve
        self._unit_of_work = unit_of_work
        self._activity = activity

    async def execute(
        self, actor: Principal, workspace_id: WorkspaceId, entry_id: uuid.UUID
    ) -> ChatModelDTO:
        assert_can(actor, workspace_id, Permission.MANAGE)
        await self._workspaces.lock(workspace_id)
        current = await self._models.get(workspace_id, entry_id)
        if current is None:
            raise ChatModelNotFoundError
        if not current.is_default:
            await self._models.make_default(workspace_id, entry_id)
            await self._activity.record(
                workspace_id,
                actor.user_id,
                Action.AI_CHAT_MODEL_DEFAULT_SET,
                _details(current),
                datetime.now(UTC),
            )
        await self._unit_of_work.commit()
        return await _one(self._models, self._budgets, self._resolve, workspace_id, entry_id)


class RemoveChatModel:
    def __init__(
        self,
        models: ChatModelRepository,
        workspaces: WorkspaceRepository,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
    ) -> None:
        self._models = models
        self._workspaces = workspaces
        self._unit_of_work = unit_of_work
        self._activity = activity

    async def execute(
        self, actor: Principal, workspace_id: WorkspaceId, entry_id: uuid.UUID
    ) -> None:
        assert_can(actor, workspace_id, Permission.MANAGE)
        await self._workspaces.lock(workspace_id)
        current = await self._models.get(workspace_id, entry_id)
        if current is None:
            await self._unit_of_work.commit()
            return
        if current.is_default and await self._models.count(workspace_id) > 1:
            raise ChatModelIsDefaultError
        removed = await self._models.remove(workspace_id, entry_id)
        if removed is not None:
            await self._activity.record(
                workspace_id,
                actor.user_id,
                Action.AI_CHAT_MODEL_REMOVED,
                _details(removed),
                datetime.now(UTC),
            )
        await self._unit_of_work.commit()


def _details(entry: ChatModel) -> dict[str, object]:
    details: dict[str, object] = {"entry_id": str(entry.id)}
    if entry.ref.platform:
        details["platform"] = True
    else:
        details.update(provider_id=str(entry.ref.provider_id), model=entry.ref.model)
    return details


async def _one(
    models: ChatModelRepository,
    budgets: BudgetRepository,
    resolve: ResolveModel,
    workspace_id: WorkspaceId,
    entry_id: uuid.UUID,
) -> ChatModelDTO:
    for found in await described(models, budgets, resolve, workspace_id):
        if found.id == entry_id:
            return found
    raise ChatModelNotFoundError
