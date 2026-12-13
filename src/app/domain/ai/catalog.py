from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from decimal import ROUND_UP, Decimal, InvalidOperation
from enum import StrEnum
from typing import TYPE_CHECKING, Final

from src.app.domain.ai.assignments import MAX_PRICE

if TYPE_CHECKING:
    import uuid
    from datetime import datetime

MAX_CATALOG_MODEL: Final = 200
MAX_LISTED_MODELS: Final = 2000
MISSING_KEPT_DAYS: Final = 30
PER_MILLION: Final = Decimal(1_000_000)
PRICE_STEP: Final = Decimal("0.0001")


class EffortStyle(StrEnum):
    REASONING = "reasoning"
    EFFORT = "effort"


class PriceSource(StrEnum):
    PROVIDER = "provider"
    TABLE = "table"


class CatalogOutcome(StrEnum):
    OK = "ok"
    INVALID_KEY = "invalid_key"
    UNSUPPORTED = "unsupported"


@dataclass(frozen=True, slots=True)
class ListedModel:
    model: str
    name: str | None = None
    context_window: int | None = None
    max_output_tokens: int | None = None
    input_usd_per_mtok: Decimal | None = None
    output_usd_per_mtok: Decimal | None = None
    price_source: PriceSource | None = None
    price_table_version: str | None = None
    tool_calling: bool | None = None
    effort: bool | None = None
    effort_style: EffortStyle | None = None
    forced_tools: bool | None = None
    image_input: bool | None = None

    @property
    def priced(self) -> bool:
        return self.input_usd_per_mtok is not None and self.output_usd_per_mtok is not None


@dataclass(frozen=True, slots=True)
class Listing:
    models: tuple[ListedModel, ...]
    complete: bool


@dataclass(frozen=True, slots=True)
class CatalogEntry:
    provider_id: uuid.UUID
    listed: ListedModel
    first_seen_at: datetime
    last_seen_at: datetime
    missing_since: datetime | None

    @property
    def model(self) -> str:
        return self.listed.model


@dataclass(frozen=True, slots=True)
class CatalogState:
    refreshed_at: datetime | None
    outcome: CatalogOutcome | None
    complete: bool


@dataclass(frozen=True, slots=True)
class StaleProvider:
    provider_id: uuid.UUID
    workspace_id: uuid.UUID | None = None
    organization_id: uuid.UUID | None = None


def per_mtok(raw: object) -> Decimal | None:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        value = Decimal(str(raw).strip())
    except InvalidOperation:
        return None
    if not value.is_finite() or value < 0:
        return None
    scaled = (value * PER_MILLION).quantize(PRICE_STEP, rounding=ROUND_UP)
    return None if scaled > MAX_PRICE else scaled


class ModelCatalogRepository(ABC):
    @abstractmethod
    async def for_provider(self, provider_id: uuid.UUID) -> list[CatalogEntry]: ...

    @abstractmethod
    async def entry(self, provider_id: uuid.UUID, model: str) -> CatalogEntry | None: ...

    @abstractmethod
    async def state(self, provider_id: uuid.UUID) -> CatalogState | None: ...

    @abstractmethod
    async def replace(self, provider_id: uuid.UUID, listing: Listing, at: datetime) -> None: ...

    @abstractmethod
    async def record(
        self, provider_id: uuid.UUID, outcome: CatalogOutcome, complete: bool, at: datetime
    ) -> None: ...

    @abstractmethod
    async def prune(self, before: datetime) -> int: ...

    @abstractmethod
    async def stale(self, before: datetime) -> list[StaleProvider]: ...
