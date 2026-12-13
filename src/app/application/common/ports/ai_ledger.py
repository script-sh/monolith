from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import uuid
    from decimal import Decimal

    from src.app.application.common.ports.ai_models import Caller, Route
    from src.app.domain.ai.providers import ProviderFailure
    from src.app.domain.workspaces.organizations import OrganizationId
    from src.app.domain.workspaces.value_objects import WorkspaceId


@dataclass(frozen=True, slots=True)
class Reservation:
    id: uuid.UUID
    amount_usd: Decimal


@dataclass(frozen=True, slots=True)
class UsageEntry:
    workspace_id: WorkspaceId | None
    purpose: str
    source: str
    provider_id: uuid.UUID | None
    provider_kind: str | None
    model: str
    user_id: int | None
    operator_id: uuid.UUID | None
    input_tokens: int | None
    output_tokens: int | None
    cost_usd: Decimal | None
    cost_estimated: bool
    outcome: str
    session_id: uuid.UUID | None = None
    agent: str | None = None
    audio_ms: int | None = None
    input_usd_per_mtok: Decimal | None = None
    output_usd_per_mtok: Decimal | None = None
    organization_id: OrganizationId | None = None


class AiLedger(ABC):
    @abstractmethod
    async def reserve(
        self, route: Route, caller: Caller, prompt_chars: int
    ) -> Reservation | None: ...

    @abstractmethod
    async def reserve_amount(
        self, route: Route, caller: Caller, amount_usd: Decimal | None
    ) -> Reservation | None: ...

    @abstractmethod
    async def settle(self, entry: UsageEntry, reservation_id: uuid.UUID | None) -> bool: ...

    @abstractmethod
    async def provider_failed(self, provider_id: uuid.UUID, failure: ProviderFailure) -> None: ...

    @abstractmethod
    async def provider_succeeded(self, provider_id: uuid.UUID) -> None: ...
