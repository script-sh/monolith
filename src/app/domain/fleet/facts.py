"""What a machine reports about itself (`FLEET_SPEC.md` E10-E11): bounded and versioned."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Annotated, Any, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

MAX_FACTS_BYTES: Final = 2 * 1024 * 1024
MAX_PACKAGES: Final = 10_000
MAX_SERVICES: Final = 1_000
MAX_DISKS: Final = 20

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


class Facts(_Strict):
    schema_: Annotated[Literal[1], Field(alias="schema")]
    hostname: _Short
    os: OsFacts
    kernel: _Short = ""
    arch: Annotated[str, Field(max_length=32)] = ""
    cpus: Annotated[int, Field(ge=0, le=100_000)] = 0
    memory_mb: Annotated[int, Field(ge=0)] = 0
    disks: Annotated[list[DiskFacts], Field(max_length=MAX_DISKS)] = []
    packages: PackageFacts | None = None
    services: Annotated[list[ServiceFacts], Field(max_length=MAX_SERVICES)] = []
    uptime_seconds: Annotated[int, Field(ge=0)] = 0
    collected_at: datetime


VOLATILE_KEYS: Final = frozenset({"collected_at", "uptime_seconds", "disks"})


def stable_part(document: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in document.items() if key not in VOLATILE_KEYS}


def volatile_part(document: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in document.items() if key in VOLATILE_KEYS}


def canonical_bytes(stable: dict[str, Any]) -> bytes:
    return json.dumps(stable, sort_keys=True, separators=(",", ":")).encode()


def merged_document(stable: dict[str, Any], volatile: dict[str, Any]) -> dict[str, Any]:
    return Facts.model_validate({**stable, **volatile}).model_dump(mode="json", by_alias=True)
