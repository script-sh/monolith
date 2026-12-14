"""An enrolled server (`FLEET_SPEC.md` E1-E14)."""

from __future__ import annotations

import re
import secrets
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import timedelta
from typing import TYPE_CHECKING, Any, Final

from src.app.domain.fleet.errors import InvalidLabelsError, InvalidMachineNameError

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import datetime

    from src.app.domain.workspaces.value_objects import WorkspaceId

MACHINE_CREDENTIAL_PREFIX: Final = "ssmc_"
MAX_MACHINES: Final = 500
MAX_LABELS: Final = 20
MAX_NAME: Final = 100
ONLINE_WINDOW: Final = timedelta(minutes=15)
HEARTBEAT_EVERY_SECONDS: Final = 20
SILENT_AFTER_BEATS: Final = 3
MIN_HEARTBEAT_SECONDS: Final = 10
MAX_HEARTBEAT_SECONDS: Final = ONLINE_WINDOW.seconds // SILENT_AFTER_BEATS
AGENT_CAPABILITIES: Final = frozenset({"metrics", "inventory", "live", "inspect", "reboot"})
FACTS_SCHEMA_ADVERTISED: Final = 2

_KEY: Final = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,62}$")
_VALUE: Final = re.compile(r"^[A-Za-z0-9_.-]{0,63}$")
_NAME: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}$")


def online_window(heartbeat_seconds: int | None) -> timedelta:
    """One rule for "silent" everywhere: three missed beats, or the old fixed window for an agent
    that never said how often it beats."""
    if heartbeat_seconds is None:
        return ONLINE_WINDOW
    return timedelta(seconds=SILENT_AFTER_BEATS * heartbeat_seconds)


def new_machine_credential() -> str:
    return MACHINE_CREDENTIAL_PREFIX + secrets.token_urlsafe(32)


def looks_like_a_machine_credential(value: str) -> bool:
    return value.startswith(MACHINE_CREDENTIAL_PREFIX) and 30 <= len(value) <= 100


def machine_name(value: str) -> str:
    name = value.strip()
    if not _NAME.match(name):
        raise InvalidMachineNameError(
            "A machine name is 1-100 characters of letters, digits, '.', '_' and '-'."
        )
    return name


def _pair(text: str) -> tuple[str, str]:
    key, separator, value = text.strip().partition("=")
    if not separator or not _KEY.match(key) or not _VALUE.match(value):
        raise InvalidLabelsError(
            f"{text!r} is not key=value (a lowercase key, a value of letters, digits, '._-')."
        )
    return key, value


def labels_from(texts: list[str]) -> dict[str, str]:
    """E13: one value per key, at most twenty, in key order so one set has one spelling."""
    labels: dict[str, str] = {}
    for text in texts:
        key, value = _pair(text)
        if key in labels:
            raise InvalidLabelsError(f"The label {key!r} is given twice.")
        labels[key] = value
    if len(labels) > MAX_LABELS:
        raise InvalidLabelsError(f"A machine carries at most {MAX_LABELS} labels.")
    return dict(sorted(labels.items()))


def as_texts(labels: dict[str, str]) -> list[str]:
    return [f"{key}={value}" for key, value in sorted(labels.items())]


@dataclass(frozen=True, slots=True)
class Selector:
    """E14: every pair must be carried. An empty selector matches everything."""

    pairs: dict[str, str] = field(default_factory=dict)

    @classmethod
    def parse(cls, text: str | None) -> Selector:
        if text is None or not text.strip():
            return cls()
        return cls(labels_from([part for part in text.split(",") if part.strip()]))

    def matches(self, labels: dict[str, str]) -> bool:
        return all(labels.get(key) == value for key, value in self.pairs.items())


@dataclass(slots=True)
class Machine:
    workspace_id: WorkspaceId
    name: str
    labels: dict[str, str]
    credential_hash: str
    credential_prefix: str
    token_id: int | None
    enrolled_at: datetime
    id: uuid.UUID = field(default_factory=uuid.uuid4)
    last_seen_at: datetime | None = None
    last_address: str | None = None
    agent_version: str | None = None
    facts_hash: str | None = None
    facts_volatile: dict[str, Any] | None = None
    facts_hostname: str | None = None
    facts_os_id: str | None = None
    facts_os_version_id: str | None = None
    facts_arch: str | None = None
    facts_at: datetime | None = None
    revoked_at: datetime | None = None
    agent_protocol: int = 1
    heartbeat_seconds: int | None = None
    agent_capabilities: tuple[str, ...] = ()
    boot_id: str | None = None
    boot_time: datetime | None = None
    metrics_at: datetime | None = None
    cpu_now: float | None = None
    mem_used_now_mb: int | None = None
    mem_total_now_mb: int | None = None
    disk_max_used_percent: float | None = None
    inventory_requested_at: datetime | None = None

    def online(self, now: datetime) -> bool:
        return (
            self.revoked_at is None
            and self.last_seen_at is not None
            and now - self.last_seen_at <= online_window(self.heartbeat_seconds)
        )


MACHINE_PLAYBOOKS_WINDOW: Final = timedelta(days=30)
MACHINE_PLAYBOOKS_LIMIT: Final = 20


@dataclass(frozen=True, slots=True)
class MachinePlaybook:
    playbook_id: uuid.UUID
    title: str
    version_id: uuid.UUID
    version_number: int
    current: bool
    last_at: datetime
    via: str


class MachinePlaybooks(ABC):
    @abstractmethod
    async def of(
        self,
        workspace_id: WorkspaceId,
        machine_ids: Sequence[uuid.UUID],
        since: datetime,
        playbook_ids: frozenset[uuid.UUID] | None = None,
    ) -> dict[uuid.UUID, tuple[MachinePlaybook, ...]]: ...


@dataclass(frozen=True, slots=True)
class MachineListing:
    machine: Machine
    token_name: str | None
    playbooks: tuple[MachinePlaybook, ...] = ()


@dataclass(frozen=True, slots=True)
class MachineDetail:
    listing: MachineListing
    facts: dict[str, Any] | None


@dataclass(frozen=True, slots=True)
class MachineQuery:
    selector: Selector = field(default_factory=Selector)
    text: str | None = None
    status: str | None = None
    limit: int = 50
    offset: int = 0
    playbook_id: uuid.UUID | None = None


class MachineRepository(ABC):
    @abstractmethod
    async def add(self, machine: Machine) -> None: ...

    @abstractmethod
    async def get(self, machine_id: uuid.UUID) -> MachineListing | None: ...

    @abstractmethod
    async def by_credential(self, credential_hash: str) -> Machine | None: ...

    @abstractmethod
    async def count_live(self, workspace_id: WorkspaceId) -> int: ...

    @abstractmethod
    async def browse(
        self, workspace_id: WorkspaceId, query: MachineQuery, now: datetime
    ) -> tuple[list[MachineListing], int]: ...

    @abstractmethod
    async def save(self, machine: Machine) -> None: ...

    @abstractmethod
    async def facts_of(self, machine: Machine) -> dict[str, Any] | None: ...

    @abstractmethod
    async def names(self, machine_ids: set[uuid.UUID]) -> dict[uuid.UUID, str]: ...
