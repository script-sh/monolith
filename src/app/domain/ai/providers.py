from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    import uuid
    from datetime import datetime

    from src.app.domain.users.value_objects.user_id import UserId
    from src.app.domain.workspaces.organizations import OrganizationId
    from src.app.domain.workspaces.value_objects import WorkspaceId

MAX_PROVIDERS: Final = 10
MAX_NAME: Final = 100
MAX_KEY: Final = 500
MAX_BASE_URL: Final = 500
MAX_MODEL: Final = 120
HINT_FROM: Final = 16


class ProviderKind(StrEnum):
    OPENROUTER = "openrouter"
    OPENAI = "openai"
    ANTHROPIC = "anthropic"
    OPENAI_COMPATIBLE = "openai_compatible"


class Funding(StrEnum):
    BYOK = "byok"


class ProviderStatus(StrEnum):
    OK = "ok"
    UNFUNDED = "unfunded"
    INVALID = "invalid"
    DOWN = "down"


class ProviderFailure(StrEnum):
    INSUFFICIENT_FUNDS = "insufficient_funds"
    INVALID_KEY = "invalid_key"
    RATE_LIMITED = "rate_limited"
    PROVIDER_DOWN = "provider_down"


TRANSCRIBING_KINDS: Final = frozenset(
    {ProviderKind.OPENAI, ProviderKind.OPENAI_COMPATIBLE, ProviderKind.OPENROUTER}
)

FIXED_BASE_URLS: Final = {
    ProviderKind.OPENROUTER: "https://openrouter.ai/api/v1",
    ProviderKind.OPENAI: "https://api.openai.com/v1",
    ProviderKind.ANTHROPIC: "https://api.anthropic.com",
}

STATUS_AFTER: Final = {
    ProviderFailure.INSUFFICIENT_FUNDS: ProviderStatus.UNFUNDED,
    ProviderFailure.INVALID_KEY: ProviderStatus.INVALID,
    ProviderFailure.PROVIDER_DOWN: ProviderStatus.DOWN,
}


def key_hint(key: str) -> str:
    return key[-4:] if len(key) >= HINT_FROM else ""


def sealing_context(provider_id: uuid.UUID) -> bytes:
    """The first sealing format, bound to the row only. Still opened, never written."""
    return b"ai_provider:" + provider_id.bytes


def bound_sealing_context(
    provider_id: uuid.UUID, kind: ProviderKind, base_url: str | None
) -> bytes:
    """A key sealed for one kind and one endpoint opens for no other, so repointing a provider
    cannot carry the key along: the ciphertext itself refuses."""
    parts = (b"ai_provider.v2", provider_id.bytes, kind.value.encode(), (base_url or "").encode())
    return b"\x00".join(parts)


def base_url_of(kind: ProviderKind, stored: str | None) -> str:
    if kind is ProviderKind.OPENAI_COMPATIBLE:
        assert stored is not None
        return stored
    return FIXED_BASE_URLS[kind]


@dataclass(frozen=True, slots=True)
class ProviderScope:
    """Whose provider set a provider belongs to: one workspace's own, or an organisation's."""

    workspace_id: WorkspaceId | None = None
    organization_id: OrganizationId | None = None

    def __post_init__(self) -> None:
        if (self.workspace_id is None) == (self.organization_id is None):
            raise ValueError("A provider scope names a workspace or an organisation, not both.")

    @classmethod
    def of_workspace(cls, workspace_id: WorkspaceId) -> ProviderScope:
        return cls(workspace_id=workspace_id)

    @classmethod
    def of_organization(cls, organization_id: OrganizationId) -> ProviderScope:
        return cls(organization_id=organization_id)


@dataclass(frozen=True, slots=True)
class Provider:
    id: uuid.UUID
    scope: ProviderScope
    kind: ProviderKind
    name: str
    base_url: str | None
    key_sealed: bytes
    key_hint: str
    status: ProviderStatus
    last_error: str | None
    last_error_at: datetime | None
    last_used_at: datetime | None
    last_tested_at: datetime | None
    disabled_at: datetime | None
    created_by: UserId | None
    created_at: datetime
    funding: Funding = Funding.BYOK

    @property
    def endpoint(self) -> str:
        return base_url_of(self.kind, self.base_url)


@dataclass(frozen=True, slots=True)
class Renamed:
    provider_id: uuid.UUID
    old: str
    new: str


@dataclass(frozen=True, slots=True)
class Rehomed:
    provider_ids: list[uuid.UUID]
    renamed: list[Renamed]


@dataclass(frozen=True, slots=True)
class ProviderListing:
    provider: Provider
    created_by: str | None


@dataclass(frozen=True, slots=True)
class ProviderChange:
    name: str | None = None
    base_url: str | None = None
    key_sealed: bytes | None = None
    key_hint: str | None = None
    disabled: bool | None = None


class ProviderRepository(ABC):
    @abstractmethod
    async def listing(self, workspace_id: WorkspaceId) -> list[ProviderListing]:
        """What the workspace resolves: its organisation's providers, else its own."""

    @abstractmethod
    async def listing_of(self, scope: ProviderScope) -> list[ProviderListing]: ...

    @abstractmethod
    async def get(self, workspace_id: WorkspaceId, provider_id: uuid.UUID) -> Provider | None:
        """Only a provider the workspace resolves: a miss is never the platform's."""

    @abstractmethod
    async def get_in(self, scope: ProviderScope, provider_id: uuid.UUID) -> Provider | None: ...

    @abstractmethod
    async def count(self, scope: ProviderScope) -> int: ...

    @abstractmethod
    async def name_taken(
        self, scope: ProviderScope, name: str, *, other_than: uuid.UUID | None = None
    ) -> bool: ...

    @abstractmethod
    async def add(self, provider: Provider) -> None: ...

    @abstractmethod
    async def change(
        self,
        scope: ProviderScope,
        provider_id: uuid.UUID,
        change: ProviderChange,
        at: datetime,
    ) -> Provider | None: ...

    @abstractmethod
    async def remove(self, scope: ProviderScope, provider_id: uuid.UUID) -> Provider | None: ...

    @abstractmethod
    async def rehome(self, team: WorkspaceId, organization: OrganizationId) -> Rehomed:
        """Move in: the team's own providers become the organisation's, ids unchanged, so every
        allow-list and assignment row keeps resolving. A name an organisation provider or an
        older candidate already holds becomes `name (8-char id)`."""

    @abstractmethod
    async def drop_references(
        self, team: WorkspaceId, organization: OrganizationId, at: datetime
    ) -> tuple[int, int]:
        """Detach: deletes the team's chat-model and assignment rows that point at the
        organisation's providers - `(chat models, assignments)` - and leaves the team with a
        default chat model: the platform row, inserted when the team had removed it."""

    @abstractmethod
    async def record_test(
        self, provider_id: uuid.UUID, status: ProviderStatus | None, error: str | None, at: datetime
    ) -> None: ...

    @abstractmethod
    async def record_failure(
        self, provider_id: uuid.UUID, failure: ProviderFailure, at: datetime
    ) -> None: ...

    @abstractmethod
    async def record_success(self, provider_id: uuid.UUID, at: datetime) -> None: ...
