from __future__ import annotations

import json
import re
import unicodedata
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Annotated, Any, Final, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
)

if TYPE_CHECKING:
    import uuid

    from src.app.domain.fleet.consistency import ConsistencyData
    from src.app.domain.workspaces.value_objects import WorkspaceId

from src.app.core.errors.base import (
    NotFoundError,
    PayloadTooLargeError,
)
from src.app.core.errors.base import (
    ValidationError as AppValidationError,
)

MAX_PACKED_BYTES: Final = 2 * 1024 * 1024
MAX_RAW_BYTES: Final = 8 * 1024 * 1024
MAX_ITEMS: Final = 20_000
MAX_FIELD: Final = 200
SEARCH_PAGE: Final = 50
SECTIONS: Final = (
    "packages",
    "kernels",
    "python",
    "node",
    "containers",
    "images",
    "reboot_required",
    "last_used",
)
KINDS: Final = ("package", "python", "node", "container", "image")

_PACKAGE: Final = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9+._-]*$")
_PYTHON: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_NODE: Final = re.compile(r"^(@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*$")


def _clean(value: object) -> object:
    if not isinstance(value, str):
        return value
    kept = "".join(c for c in value if not unicodedata.category(c).startswith("C"))
    return kept.strip()[:MAX_FIELD]


Text = Annotated[str, BeforeValidator(_clean)]


def _named(pattern: re.Pattern[str]) -> AfterValidator:
    def check(value: str) -> str:
        if not pattern.match(value):
            raise ValueError("not a valid name")
        return value

    return AfterValidator(check)


PackageName = Annotated[
    str, StringConstraints(max_length=MAX_FIELD), BeforeValidator(_clean), _named(_PACKAGE)
]
PythonName = Annotated[
    str, StringConstraints(max_length=MAX_FIELD), BeforeValidator(_clean), _named(_PYTHON)
]
NodeName = Annotated[
    str, StringConstraints(max_length=MAX_FIELD), BeforeValidator(_clean), _named(_NODE)
]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Upgradable(_Strict):
    name: PackageName
    current: Text = ""
    candidate: Text = ""
    security: bool = False


class PackageDetail(_Strict):
    version: Text = ""
    source: Text = ""
    source_version: Text = ""
    priority: Text = ""
    essential: bool = False
    size_kb: Annotated[int, Field(ge=0, le=10**12)] = 0
    section: Text = ""


class PackagesSection(_Strict):
    upgradable: Annotated[list[Upgradable], Field(max_length=MAX_ITEMS)] = []
    autoremovable: Annotated[list[PackageName], Field(max_length=MAX_ITEMS)] = []
    residual_configs: Annotated[list[PackageName], Field(max_length=MAX_ITEMS)] = []
    manual: Annotated[list[PackageName], Field(max_length=MAX_ITEMS)] = []
    packages: Annotated[dict[PackageName, PackageDetail], Field(max_length=MAX_ITEMS)] = {}
    cache_age_seconds: Annotated[int | None, Field(ge=0)] = None
    truncated: bool = False


class Kernels(_Strict):
    running: Text = ""
    installed: Annotated[list[Text], Field(max_length=200)] = []


class Python(_Strict):
    name: PythonName
    version: Text = ""
    location: Text = ""
    installer: Text = ""


class Node(_Strict):
    name: NodeName
    version: Text = ""
    location: Text = ""


class PythonSection(_Strict):
    items: Annotated[list[Python], Field(max_length=MAX_ITEMS)] = []
    truncated: bool = False


class NodeSection(_Strict):
    items: Annotated[list[Node], Field(max_length=MAX_ITEMS)] = []
    truncated: bool = False


class Container(_Strict):
    name: Text
    image: Text = ""
    image_id: Text = ""
    state: Text = ""
    ports: Annotated[list[Text], Field(max_length=100)] = []
    created: Text = ""
    label_keys: Annotated[list[Text], Field(max_length=200)] = []
    compose: Annotated[dict[Text, Text], Field(max_length=10)] = {}


class ContainersSection(_Strict):
    items: Annotated[list[Container], Field(max_length=2000)] = []


class Image(_Strict):
    id: Text
    tags: Annotated[list[Text], Field(max_length=50)] = []
    size_mb: Annotated[int, Field(ge=0, le=10**9)] = 0
    created: Text = ""


class ImagesSection(_Strict):
    items: Annotated[list[Image], Field(max_length=2000)] = []


class RebootRequired(_Strict):
    required: bool = False
    packages: Annotated[list[PackageName], Field(max_length=200)] = []


class LastUsedItem(_Strict):
    atime: datetime | None = None
    files: Annotated[int, Field(ge=0, le=100_000)] = 0
    running: bool = False


class LastUsedSection(_Strict):
    items: Annotated[dict[PackageName, LastUsedItem], Field(max_length=MAX_ITEMS)] = {}
    dependents: Annotated[
        dict[PackageName, Annotated[list[PackageName], Field(max_length=50)]],
        Field(max_length=MAX_ITEMS),
    ] = {}
    atime_tracked: bool = False
    truncated: bool = False


class InventorySections(_Strict):
    packages: PackagesSection | None = None
    kernels: Kernels | None = None
    python: PythonSection | None = None
    node: NodeSection | None = None
    containers: ContainersSection | None = None
    images: ImagesSection | None = None
    reboot_required: RebootRequired | None = None
    last_used: LastUsedSection | None = None


class InventoryDocument(_Strict):
    schema_: Literal[1] = Field(alias="schema")
    scanned_at: datetime
    duration_ms: Annotated[int, Field(ge=0, le=3_600_000)] = 0
    sections: InventorySections
    errors: Annotated[dict[Text, Text], Field(max_length=20)] = {}

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    def stable_bytes(self) -> bytes:
        stable = self.model_dump(mode="json", by_alias=True, exclude={"scanned_at", "duration_ms"})
        return json.dumps(stable, sort_keys=True, separators=(",", ":")).encode()


def parse_stored(stable: bytes) -> InventoryDocument:
    return parse_inventory(
        json.dumps({**json.loads(stable), "scanned_at": "1970-01-01T00:00:00Z"}).encode()
    )


def parse_inventory(raw: bytes) -> InventoryDocument:
    try:
        return InventoryDocument.model_validate_json(raw)
    except ValidationError as error:
        raise InvalidInventoryError(str(error.errors()[0]["loc"])) from error


@dataclass(frozen=True, slots=True)
class InventoryCounts:
    packages: int = 0
    upgradable: int = 0
    security_upgradable: int = 0
    autoremovable: int = 0
    python: int = 0
    node: int = 0
    containers: int = 0
    images: int = 0
    reboot_required: bool = False


def counts_of(document: InventoryDocument) -> InventoryCounts:
    sections = document.sections
    packages = sections.packages
    return InventoryCounts(
        packages=len(packages.packages) if packages else 0,
        upgradable=len(packages.upgradable) if packages else 0,
        security_upgradable=sum(1 for item in packages.upgradable if item.security)
        if packages
        else 0,
        autoremovable=len(packages.autoremovable) if packages else 0,
        python=len(sections.python.items) if sections.python else 0,
        node=len(sections.node.items) if sections.node else 0,
        containers=len(sections.containers.items) if sections.containers else 0,
        images=len(sections.images.items) if sections.images else 0,
        reboot_required=bool(sections.reboot_required and sections.reboot_required.required),
    )


@dataclass(frozen=True, slots=True)
class InventoryItem:
    kind: str
    name: str
    version: str
    location: str
    detail: dict[str, Any] = field(default_factory=dict)


def items_of(document: InventoryDocument) -> list[InventoryItem]:
    sections = document.sections
    found: list[InventoryItem] = []
    if sections.packages is not None:
        upgradable = {item.name: item for item in sections.packages.upgradable}
        manual = set(sections.packages.manual)
        for name, detail in sections.packages.packages.items():
            update = upgradable.get(name)
            found.append(
                InventoryItem(
                    "package",
                    name,
                    detail.version,
                    "",
                    {
                        "source": detail.source,
                        "size_kb": detail.size_kb,
                        "section": detail.section,
                        "manual": name in manual,
                        "upgradable_to": update.candidate if update else None,
                        "security": bool(update and update.security),
                    },
                )
            )
    if sections.python is not None:
        found.extend(
            InventoryItem(
                "python", item.name, item.version, item.location, {"installer": item.installer}
            )
            for item in sections.python.items
        )
    if sections.node is not None:
        found.extend(
            InventoryItem("node", item.name, item.version, item.location)
            for item in sections.node.items
        )
    if sections.containers is not None:
        found.extend(
            InventoryItem(
                "container",
                item.name,
                item.image,
                item.name,
                {"state": item.state, "ports": item.ports, "compose": item.compose},
            )
            for item in sections.containers.items
        )
    if sections.images is not None:
        found.extend(
            InventoryItem("image", tag, item.id, tag, {"size_mb": item.size_mb})
            for item in sections.images.items
            for tag in (item.tags or [item.id])
        )
    return list({(i.kind, i.name, i.version, i.location): i for i in found}.values())


@dataclass(frozen=True, slots=True)
class InventoryRecord:
    machine_id: uuid.UUID
    workspace_id: WorkspaceId
    inventory_hash: str
    previous_hash: str | None
    scanned_at: datetime
    duration_ms: int
    counts: InventoryCounts
    errors: dict[str, str]
    previous_scanned_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class SearchHit:
    machine_id: uuid.UUID
    machine_name: str
    version: str
    location: str
    detail: dict[str, Any]


@dataclass(frozen=True, slots=True)
class SearchGroup:
    kind: str
    name: str
    hits: list[SearchHit]


class InventoryStore(ABC):
    @abstractmethod
    async def get(self, machine_id: uuid.UUID) -> InventoryRecord | None: ...

    @abstractmethod
    async def save(self, record: InventoryRecord) -> None: ...

    @abstractmethod
    async def replace_items(
        self, machine_id: uuid.UUID, workspace_id: WorkspaceId, items: list[InventoryItem]
    ) -> None: ...

    @abstractmethod
    async def consistency(
        self, workspace_id: WorkspaceId, label: str, value: str | None
    ) -> ConsistencyData:
        """The label's groups and, for `value` (else the largest), who holds which packages."""

    @abstractmethod
    async def search(
        self,
        workspace_id: WorkspaceId,
        query: str,
        kind: str | None,
        version: tuple[str, str] | None,
        limit: int,
        offset: int,
    ) -> tuple[list[SearchGroup], int]: ...


class InvalidInventoryError(AppValidationError):
    code = "invalid_inventory"

    def __init__(self, where: str) -> None:
        super().__init__(f"The inventory is not valid at {where}.")


class InventoryTooLargeError(PayloadTooLargeError):
    code = "inventory_too_large"

    def __init__(self) -> None:
        super().__init__("The inventory is larger than the limit.")


class InventoryNotFoundError(NotFoundError):
    code = "inventory_not_found"

    def __init__(self) -> None:
        super().__init__("This machine has not sent an inventory yet.")
