from __future__ import annotations

import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Final

from src.app.domain.ai.assignments import DEFAULT_OUTPUT_TOKENS
from src.app.domain.ai.providers import ProviderKind

if TYPE_CHECKING:
    from datetime import datetime
    from decimal import Decimal

    from src.app.domain.ai.catalog import EffortStyle, ListedModel
    from src.app.domain.users.value_objects.user_id import UserId
    from src.app.domain.workspaces.value_objects import WorkspaceId

MAX_CHAT_MODELS: Final = 30
MAX_LABEL: Final = 80
MAX_CHAT_MODEL_ID: Final = 200


class Effort(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class Unusable(StrEnum):
    MISSING = "missing"
    NO_TOOLS = "no_tools"
    PROVIDER = "provider"
    PRICE = "price"


class NotSelectable(StrEnum):
    NOT_IN_CATALOG = "not_in_catalog"
    MISSING = "missing"
    NO_TOOLS = "no_tools"
    TOOLS_UNKNOWN = "tools_unknown"
    PRICE_UNKNOWN = "price_unknown"


@dataclass(frozen=True, slots=True)
class ModelRef:
    provider_id: uuid.UUID | None
    model: str | None

    @property
    def platform(self) -> bool:
        return self.provider_id is None

    def to_body(self) -> dict[str, Any]:
        if self.provider_id is None:
            return {"platform": True}
        return {"id": self.model, "provider_id": str(self.provider_id)}

    @classmethod
    def from_body(cls, raw: object) -> ModelRef | None:
        if not isinstance(raw, dict):
            return None
        if raw == {"platform": True}:
            return PLATFORM
        if set(raw) != {"id", "provider_id"}:
            return None
        model, provider = raw["id"], raw["provider_id"]
        if not isinstance(model, str) or not 1 <= len(model) <= MAX_CHAT_MODEL_ID:
            return None
        if not isinstance(provider, str):
            return None
        try:
            return cls(uuid.UUID(provider), model)
        except ValueError:
            return None


PLATFORM: Final = ModelRef(None, None)


@dataclass(frozen=True, slots=True)
class ChatModel:
    id: uuid.UUID
    workspace_id: WorkspaceId
    ref: ModelRef
    label: str | None
    is_default: bool
    max_output_tokens: int
    input_usd_per_mtok: Decimal | None
    output_usd_per_mtok: Decimal | None
    tool_calling_confirmed: bool
    effort_confirmed: bool
    context_window: int | None
    verified_at: datetime | None
    created_by: UserId | None
    created_at: datetime

    @property
    def override(self) -> tuple[Decimal, Decimal] | None:
        if self.input_usd_per_mtok is None or self.output_usd_per_mtok is None:
            return None
        return self.input_usd_per_mtok, self.output_usd_per_mtok


def platform_entry(workspace_id: WorkspaceId, at: datetime, *, is_default: bool) -> ChatModel:
    return ChatModel(
        id=uuid.uuid7(),
        workspace_id=workspace_id,
        ref=PLATFORM,
        label=None,
        is_default=is_default,
        max_output_tokens=DEFAULT_OUTPUT_TOKENS,
        input_usd_per_mtok=None,
        output_usd_per_mtok=None,
        tool_calling_confirmed=False,
        effort_confirmed=False,
        context_window=None,
        verified_at=None,
        created_by=None,
        created_at=at,
    )


@dataclass(frozen=True, slots=True)
class EffectiveModel:
    entry: ChatModel
    catalog: ListedModel | None
    tool_calling: bool | None
    supports_effort: bool
    effort_style: EffortStyle | None
    forced_tools: bool
    prices: tuple[Decimal, Decimal] | None
    price_source: str | None
    context_window: int | None
    name: str | None
    missing: bool


def is_missing(
    catalog: ListedModel | None, missing_since: datetime | None, *, complete: bool
) -> bool:
    if catalog is None:
        return complete
    return missing_since is not None


def effective(
    entry: ChatModel,
    catalog: ListedModel | None,
    *,
    missing_since: datetime | None,
    catalog_complete: bool,
) -> EffectiveModel:
    listed_prices: tuple[Decimal, Decimal] | None = None
    if (
        catalog is not None
        and catalog.input_usd_per_mtok is not None
        and catalog.output_usd_per_mtok is not None
    ):
        listed_prices = (catalog.input_usd_per_mtok, catalog.output_usd_per_mtok)
    override = entry.override
    prices = override or listed_prices
    source: str | None = None
    if override is not None:
        source = "override"
    elif listed_prices is not None and catalog is not None and catalog.price_source is not None:
        source = catalog.price_source.value
    listed_tools = None if catalog is None else catalog.tool_calling
    tool_calling = True if entry.tool_calling_confirmed else listed_tools
    style = None if catalog is None else catalog.effort_style
    listed_effort = catalog is not None and catalog.effort is True
    supports_effort = style is not None and (entry.effort_confirmed or listed_effort)
    return EffectiveModel(
        entry=entry,
        catalog=catalog,
        tool_calling=tool_calling,
        supports_effort=supports_effort,
        effort_style=style if supports_effort else None,
        forced_tools=catalog is None or catalog.forced_tools is not False,
        prices=prices,
        price_source=source,
        context_window=entry.context_window
        if entry.context_window is not None or catalog is None
        else catalog.context_window,
        name=None if catalog is None else catalog.name,
        missing=is_missing(catalog, missing_since, complete=catalog_complete),
    )


def selectable(
    catalog: ListedModel | None,
    *,
    missing_since: datetime | None,
    catalog_complete: bool,
    kind: ProviderKind,
    stated_tools: bool | None,
    override: tuple[Decimal, Decimal] | None,
) -> NotSelectable | None:
    if catalog is None:
        if catalog_complete or kind is not ProviderKind.OPENAI_COMPATIBLE:
            return NotSelectable.NOT_IN_CATALOG
    elif missing_since is not None:
        return NotSelectable.MISSING
    listed_tools = None if catalog is None else catalog.tool_calling
    if listed_tools is False:
        return NotSelectable.NO_TOOLS
    if listed_tools is None and stated_tools is not True:
        return NotSelectable.TOOLS_UNKNOWN
    priced = (catalog is not None and catalog.priced) or kind is ProviderKind.OPENROUTER
    if not priced and override is None:
        return NotSelectable.PRICE_UNKNOWN
    return None


def unusable(model: EffectiveModel) -> Unusable | None:
    if model.missing:
        return Unusable.MISSING
    if model.tool_calling is not True:
        return Unusable.NO_TOOLS
    return None


@dataclass(frozen=True, slots=True)
class ChatModelChange:
    label: str | None = None
    clear_label: bool = False
    context_window: int | None = None
    clear_context_window: bool = False
    prices: tuple[Decimal | None, Decimal | None] | None = None
    clear_prices: bool = False


@dataclass(frozen=True, slots=True)
class ChatModelListing:
    entry: ChatModel
    provider_name: str | None
    provider_kind: ProviderKind | None
    provider_usable: bool
    catalog: ListedModel | None
    missing_since: datetime | None
    catalog_complete: bool

    def effective(self) -> EffectiveModel:
        return effective(
            self.entry,
            self.catalog,
            missing_since=self.missing_since,
            catalog_complete=self.catalog_complete,
        )


class ChatModelRepository(ABC):
    @abstractmethod
    async def listing(self, workspace_id: WorkspaceId) -> list[ChatModelListing]: ...

    @abstractmethod
    async def find(self, workspace_id: WorkspaceId, ref: ModelRef | None) -> ChatModel | None: ...

    @abstractmethod
    async def get(self, workspace_id: WorkspaceId, entry_id: uuid.UUID) -> ChatModel | None: ...

    @abstractmethod
    async def count(self, workspace_id: WorkspaceId) -> int: ...

    @abstractmethod
    async def add(self, entry: ChatModel) -> bool: ...

    @abstractmethod
    async def change(
        self, workspace_id: WorkspaceId, entry_id: uuid.UUID, change: ChatModelChange
    ) -> ChatModel | None: ...

    @abstractmethod
    async def make_default(self, workspace_id: WorkspaceId, entry_id: uuid.UUID) -> bool: ...

    @abstractmethod
    async def remove(self, workspace_id: WorkspaceId, entry_id: uuid.UUID) -> ChatModel | None: ...
