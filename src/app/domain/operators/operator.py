from __future__ import annotations

import secrets
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Final

from src.app.domain.operators.errors import InvalidOperatorError

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import datetime

    from src.app.domain.workspaces.value_objects import WorkspaceId

KEY_PREFIX: Final = "ssok_"
KEY_DISPLAY: Final = 12
MAX_OPERATORS: Final = 20
MAX_LIVE_KEYS: Final = 5
MAX_NAME: Final = 100
MAX_CAPABILITIES: Final = 50
MAX_PLAYBOOKS: Final = 100
DEFAULT_CALLS_PER_MINUTE: Final = 60
MAX_CALLS_PER_MINUTE: Final = 600
LIMITS_SCHEMA: Final = 1
KEY_TOUCH_EVERY: Final = timedelta(minutes=1)
EVENTS_PAGE: Final = 100
ID_NOT_SEEN: Final = "id_not_seen"


class RiskClass(StrEnum):
    READ = "read"
    PROPOSE = "propose"
    ACT = "act"

    def within(self, ceiling: RiskClass) -> bool:
        return _RANK[self] <= _RANK[ceiling]


_RANK: Final = {RiskClass.READ: 0, RiskClass.PROPOSE: 1, RiskClass.ACT: 2}


class OperatorKind(StrEnum):
    EXTERNAL = "external"
    ASSISTANT = "assistant"


ASSISTANT_NAME: Final = "Assistant"


class OperatorState(StrEnum):
    ACTIVE = "active"
    PAUSED = "paused"
    REVOKED = "revoked"


def new_key() -> str:
    return KEY_PREFIX + secrets.token_urlsafe(32)


def looks_like_a_key(value: str) -> bool:
    return value.startswith(KEY_PREFIX) and 30 <= len(value) <= 100


def operator_name(value: str) -> str:
    name = value.strip()
    if not 1 <= len(name) <= MAX_NAME:
        raise InvalidOperatorError("name", f"A name is 1-{MAX_NAME} characters.")
    return name


_LIMIT_BOUNDS: Final = {
    "calls_per_minute": (DEFAULT_CALLS_PER_MINUTE, 1, MAX_CALLS_PER_MINUTE),
    "max_machines": (20, 1, 500),
    "open_change_requests": (5, 1, 50),
    "checks_per_day": (50, 0, 1000),
}


def _bounded(document: dict[str, Any], name: str) -> int:
    default, low, high = _LIMIT_BOUNDS[name]
    value = document.get(name, default)
    if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
        raise InvalidOperatorError("limits", f"{name} is a whole number from {low} to {high}.")
    return value


@dataclass(frozen=True, slots=True)
class Limits:
    calls_per_minute: int = DEFAULT_CALLS_PER_MINUTE
    max_machines: int = 20
    open_change_requests: int = 5
    checks_per_day: int = 50

    @classmethod
    def parse(cls, document: dict[str, Any] | None) -> Limits:
        if document is None:
            return cls()
        return cls(**{name: _bounded(document, name) for name in _LIMIT_BOUNDS})

    def document(self) -> dict[str, Any]:
        return {
            "schema": LIMITS_SCHEMA,
            "calls_per_minute": self.calls_per_minute,
            "max_machines": self.max_machines,
            "open_change_requests": self.open_change_requests,
            "checks_per_day": self.checks_per_day,
        }


@dataclass(frozen=True, slots=True)
class OperatorKey:
    id: uuid.UUID
    operator_id: uuid.UUID
    prefix: str
    created_at: datetime
    last_used_at: datetime | None = None
    revoked_at: datetime | None = None


@dataclass(slots=True)
class Operator:
    id: uuid.UUID
    workspace_id: WorkspaceId
    name: str
    state: OperatorState
    risk_ceiling: RiskClass
    capabilities: tuple[str, ...] | None
    selector: dict[str, str] | None
    playbook_ids: tuple[uuid.UUID, ...] | None
    limits: Limits
    created_by_user_id: int | None
    created_by_username: str | None
    created_at: datetime
    revoked_at: datetime | None = None
    keys: list[OperatorKey] = field(default_factory=list)
    kind: OperatorKind = OperatorKind.EXTERNAL

    @property
    def live_keys(self) -> list[OperatorKey]:
        return [key for key in self.keys if key.revoked_at is None]


@dataclass(frozen=True, slots=True)
class KeyHolder:
    key_id: uuid.UUID
    key_revoked: bool
    operator: Operator


@dataclass(frozen=True, slots=True)
class OperatorEvent:
    id: uuid.UUID
    created_at: datetime
    capability: str
    risk: str | None
    outcome: str
    code: str | None
    duration_ms: int
    session_id: uuid.UUID | None = None


@dataclass(frozen=True, slots=True)
class NewEvent:
    workspace_id: WorkspaceId
    operator_id: uuid.UUID
    key_id: uuid.UUID
    capability: str
    risk: RiskClass | None
    outcome: str
    code: str | None
    duration_ms: int
    session_id: uuid.UUID | None = None
    machine_ids: tuple[uuid.UUID, ...] = ()


@dataclass(frozen=True, slots=True)
class TurnReads:
    capabilities: tuple[str, ...]
    machines: tuple[tuple[uuid.UUID, str], ...]
    more_machines: int = 0


def new_assistant(workspace_id: WorkspaceId, now: datetime) -> Operator:
    return Operator(
        id=uuid.uuid7(),
        workspace_id=workspace_id,
        name=ASSISTANT_NAME,
        state=OperatorState.ACTIVE,
        risk_ceiling=RiskClass.PROPOSE,
        capabilities=None,
        selector=None,
        playbook_ids=None,
        limits=Limits(),
        created_by_user_id=None,
        created_by_username=None,
        created_at=now,
        kind=OperatorKind.ASSISTANT,
    )


class OperatorRepository(ABC):
    @abstractmethod
    async def lock_workspace(self, workspace_id: WorkspaceId) -> None: ...

    @abstractmethod
    async def share_workspace(self, workspace_id: WorkspaceId) -> None: ...

    @abstractmethod
    async def lock_operator(self, operator_id: uuid.UUID, *, share: bool) -> None: ...

    @abstractmethod
    async def count_live(self, workspace_id: WorkspaceId) -> int: ...

    @abstractmethod
    async def name_taken(
        self, workspace_id: WorkspaceId, name: str, other_than: uuid.UUID | None
    ) -> bool: ...

    @abstractmethod
    async def add(self, operator: Operator) -> None: ...

    @abstractmethod
    async def save(self, operator: Operator) -> None: ...

    @abstractmethod
    async def get(self, operator_id: uuid.UUID) -> Operator | None: ...

    @abstractmethod
    async def list_for(self, workspace_id: WorkspaceId) -> list[Operator]: ...

    @abstractmethod
    async def add_key(self, operator_id: uuid.UUID, key_hash: str, prefix: str) -> OperatorKey: ...

    @abstractmethod
    async def revoke_key(self, operator_id: uuid.UUID, key_id: uuid.UUID) -> bool | None: ...

    @abstractmethod
    async def revoke_all_keys(self, operator_id: uuid.UUID) -> None: ...

    @abstractmethod
    async def by_key(self, key_hash: str) -> KeyHolder | None: ...

    @abstractmethod
    async def touch_key(self, key_id: uuid.UUID, older_than: timedelta) -> None: ...

    @abstractmethod
    async def key_live(self, key_id: uuid.UUID) -> bool: ...

    @abstractmethod
    async def frozen(self, workspace_id: WorkspaceId) -> bool: ...

    @abstractmethod
    async def set_frozen(self, workspace_id: WorkspaceId, frozen: bool) -> None: ...

    @abstractmethod
    async def live_assistant(self, workspace_id: WorkspaceId) -> Operator | None: ...

    @abstractmethod
    async def assistant_off(self, workspace_id: WorkspaceId) -> bool: ...

    @abstractmethod
    async def set_assistant_off(self, workspace_id: WorkspaceId, off: bool) -> None: ...


class OperatorEventLog(ABC):
    @abstractmethod
    async def record(self, event: NewEvent) -> None: ...

    @abstractmethod
    async def page(
        self, operator_id: uuid.UUID, limit: int, offset: int
    ) -> tuple[Sequence[OperatorEvent], int]: ...

    @abstractmethod
    async def maintain(self) -> None: ...

    @abstractmethod
    async def turn_reads(
        self,
        operator_id: uuid.UUID,
        session_id: uuid.UUID,
        since: datetime | None,
        machine_limit: int,
    ) -> TurnReads:
        """What a chat's calls read successfully since `since`: the capability names in the order
        first called, and the machines those calls reported on, at most `machine_limit` named."""
