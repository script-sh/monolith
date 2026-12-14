"""What a machine reports about itself (`FLEET_SPEC.md` E10-E11): bounded and versioned."""

from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Annotated, Any, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

MAX_FACTS_BYTES: Final = 2 * 1024 * 1024
MAX_PACKAGES: Final = 10_000
MAX_SERVICES: Final = 1_000
MAX_DISKS: Final = 20
MAX_LISTENING: Final = 500
MAX_USERS: Final = 500

_Short = Annotated[str, Field(max_length=200)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class OsFacts(_Strict):
    id: Annotated[str, Field(max_length=64)]
    version_id: Annotated[str, Field(max_length=64)] = ""
    pretty_name: _Short = ""


class DiskFacts(_Strict):
    mount: _Short
    size_mb: Annotated[int, Field(ge=0)]
    free_mb: Annotated[int, Field(ge=0)]


class PackageFacts(_Strict):
    manager: Literal["apt", "apk", "none"]
    items: dict[Annotated[str, Field(max_length=200)], Annotated[str, Field(max_length=200)]]
    truncated: bool = False

    @field_validator("items")
    @classmethod
    def _bounded(cls, value: dict[str, str]) -> dict[str, str]:
        if len(value) > MAX_PACKAGES:
            raise ValueError(f"at most {MAX_PACKAGES} packages; send truncated: true beyond")
        return value


class ServiceFacts(_Strict):
    name: _Short
    active: bool
    enabled: bool
    failed: bool | None = None


class ListeningFacts(_Strict):
    proto: Literal["tcp", "tcp6", "udp", "udp6"]
    address: Annotated[str, Field(max_length=64)]
    port: Annotated[int, Field(ge=0, le=65535)]
    public: bool
    process: Annotated[str, Field(max_length=100)] = ""
    user: Annotated[str, Field(max_length=64)] = ""


class UserFacts(_Strict):
    name: Annotated[str, Field(max_length=64)]
    uid: Annotated[int, Field(ge=0)]
    shell: Annotated[str, Field(max_length=200)] = ""
    home: Annotated[str, Field(max_length=200)] = ""
    groups: Annotated[list[Annotated[str, Field(max_length=64)]], Field(max_length=100)] = []
    sudo: bool = False


class Facts(_Strict):
    schema_: Annotated[Literal[1, 2], Field(alias="schema")]
    hostname: _Short
    os: OsFacts
    kernel: _Short = ""
    arch: Annotated[str, Field(max_length=32)] = ""
    cpus: Annotated[int, Field(ge=0, le=100_000)] = 0
    memory_mb: Annotated[int, Field(ge=0)] = 0
    disks: Annotated[list[DiskFacts], Field(max_length=MAX_DISKS)] = []
    packages: PackageFacts | None = None
    services: Annotated[list[ServiceFacts], Field(max_length=MAX_SERVICES)] = []
    listening: Annotated[list[ListeningFacts], Field(max_length=MAX_LISTENING)] | None = None
    users: Annotated[list[UserFacts], Field(max_length=MAX_USERS)] | None = None
    uptime_seconds: Annotated[int, Field(ge=0)] = 0
    collected_at: datetime


VOLATILE_KEYS: Final = frozenset({"collected_at", "uptime_seconds", "disks"})


def stable_part(document: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in document.items() if key not in VOLATILE_KEYS}


def volatile_part(document: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in document.items() if key in VOLATILE_KEYS}


def canonical_bytes(stable: dict[str, Any]) -> bytes:
    return json.dumps(stable, sort_keys=True, separators=(",", ":")).encode()


def dumped(facts: Facts) -> dict[str, Any]:
    """Schema 1 documents keep their exact bytes: a section or flag a machine did not send is
    absent, not null, so the stable hash of every machine enrolled before schema 2 is unchanged."""
    document = facts.model_dump(mode="json", by_alias=True)
    for key in ("listening", "users"):
        if document[key] is None:
            del document[key]
    for service in document["services"]:
        if service["failed"] is None:
            del service["failed"]
    return document


def merged_document(stable: dict[str, Any], volatile: dict[str, Any]) -> dict[str, Any]:
    return dumped(Facts.model_validate({**stable, **volatile}))


CHAT_PACKAGES: Final = 500
CHAT_SERVICES: Final = 200
_NAME: Final = re.compile(r"^[a-z0-9][a-z0-9.+:@_-]{0,127}$")
_TOKEN: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.+:~_-]{0,127}$")
_MOUNT: Final = re.compile(r"^/[A-Za-z0-9._/-]{0,199}$")


def _token(value: object) -> str | None:
    return value if isinstance(value, str) and _TOKEN.match(value) else None


def _mapping(value: object) -> dict[Any, Any]:
    return value if isinstance(value, dict) else {}


def _sequence(value: object) -> list[Any]:
    return value if isinstance(value, list) else []


def _count(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def _packages(raw: object) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    items = _mapping(raw.get("items"))
    kept: dict[str, str | None] = {}
    dropped = 0
    for name, version in sorted(items.items(), key=lambda pair: str(pair[0])):
        if not isinstance(name, str) or not _NAME.match(name):
            dropped += 1
            continue
        if len(kept) < CHAT_PACKAGES:
            kept[name] = _token(version)
    valid = len(items) - dropped
    return {
        "manager": raw.get("manager") if raw.get("manager") in ("apt", "apk", "none") else None,
        "items": kept,
        "dropped": dropped,
        "omitted": valid - len(kept),
        "truncated": raw.get("truncated") is True,
    }


def _services(raw: object) -> dict[str, Any]:
    entries = _sequence(raw)
    kept: list[dict[str, Any]] = []
    dropped = 0
    for entry in entries:
        name = entry.get("name") if isinstance(entry, dict) else None
        if not isinstance(name, str) or not _NAME.match(name):
            dropped += 1
            continue
        if len(kept) < CHAT_SERVICES:
            kept.append(
                {
                    "name": name,
                    "active": entry.get("active") is True,
                    "enabled": entry.get("enabled") is True,
                }
            )
    return {"items": kept, "dropped": dropped, "omitted": len(entries) - dropped - len(kept)}


def chat_view(document: dict[str, Any] | None) -> dict[str, Any] | None:
    """The facts a model may read (B5 F1b): numbers and names in a strict charset, counted when
    dropped. Nothing a machine writes as free text - hostname, pretty name, a name outside the
    charset - reaches it; the person's own views keep the whole document."""
    if not isinstance(document, dict):
        return None
    os = _mapping(document.get("os"))
    disks = _sequence(document.get("disks"))
    return {
        "os": {"id": _token(os.get("id")), "version_id": _token(os.get("version_id"))},
        "kernel": _token(document.get("kernel")),
        "arch": _token(document.get("arch")),
        "cpus": _count(document.get("cpus")),
        "memory_mb": _count(document.get("memory_mb")),
        "disks": [
            {
                "mount": disk["mount"],
                "size_mb": _count(disk.get("size_mb")),
                "free_mb": _count(disk.get("free_mb")),
            }
            for disk in disks[:MAX_DISKS]
            if isinstance(disk, dict)
            and isinstance(disk.get("mount"), str)
            and _MOUNT.match(disk["mount"])
        ],
        "uptime_seconds": _count(document.get("uptime_seconds")),
        "packages": _packages(document.get("packages")),
        "services": _services(document.get("services")),
        "collected_at": document.get("collected_at")
        if isinstance(document.get("collected_at"), str)
        else None,
    }
