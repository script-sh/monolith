from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    import uuid
    from datetime import datetime

    from src.app.domain.ai.providers import ProviderKind
    from src.app.domain.users.value_objects.user_id import UserId
    from src.app.domain.workspaces.value_objects import WorkspaceId

MIN_OUTPUT_TOKENS: Final = 256
MAX_OUTPUT_TOKENS: Final = 32000
DEFAULT_OUTPUT_TOKENS: Final = 4096
MAX_PRICE: Final = Decimal("999999.9999")


class Purpose(StrEnum):
    GENERATE = "generate"
    EXPLAIN = "explain"
    ANALYZE = "analyze"
    AGENT = "agent"
    TRANSCRIBE = "transcribe"


@dataclass(frozen=True, slots=True)
class Assignment:
    workspace_id: WorkspaceId
    purpose: Purpose
    provider_id: uuid.UUID
    model: str
    max_output_tokens: int
    updated_by: UserId | None
    updated_at: datetime
    input_usd_per_mtok: Decimal | None = None
    output_usd_per_mtok: Decimal | None = None
    usd_per_minute: Decimal | None = None


@dataclass(frozen=True, slots=True)
class AssignmentListing:
    assignment: Assignment
    provider_name: str
    provider_kind: ProviderKind


class AssignmentRepository(ABC):
    @abstractmethod
    async def listing(self, workspace_id: WorkspaceId) -> list[AssignmentListing]: ...

    @abstractmethod
    async def upsert(self, assignment: Assignment) -> None: ...

    @abstractmethod
    async def remove(self, workspace_id: WorkspaceId, purpose: Purpose) -> bool: ...
