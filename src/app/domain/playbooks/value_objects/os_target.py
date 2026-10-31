from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

from src.app.domain.shared.value_object import ValueObject

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator


class OsTarget(StrEnum):
    """Frozen into a version at mint time. The value on the playbook is only the default for
    the next mint, so moving a playbook from Ubuntu to Alpine is legitimate and leaves every
    existing version compiling for what it was minted against."""

    UBUNTU = "ubuntu"
    DEBIAN = "debian"
    ALPINE = "alpine"

    @property
    def family(self) -> Family:
        return Family.APK if self is OsTarget.ALPINE else Family.APT


class Family(StrEnum):
    """UNIVERSAL_SPEC U3: what decides the commands. A target names a distribution."""

    APT = "apt"
    APK = "apk"


class TargetsError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class Targets(ValueObject):
    """UNIVERSAL_SPEC U1-U2: the distributions a version runs on, non-empty, without duplicates,
    always in the enum's order so that one set has one spelling wherever it is stored or hashed."""

    values: tuple[OsTarget, ...]

    def __post_init__(self) -> None:
        if not self.values:
            raise TargetsError("A version needs at least one target.")
        if len(set(self.values)) != len(self.values):
            raise TargetsError("A target is listed twice.")
        if self.values != tuple(sorted(self.values, key=list(OsTarget).index)):
            raise TargetsError("Targets must be in canonical order.")

    @classmethod
    def of(cls, targets: Iterable[OsTarget]) -> Targets:
        listed = list(targets)
        if len(set(listed)) != len(listed):
            raise TargetsError("A target is listed twice.")
        return cls(tuple(sorted(listed, key=list(OsTarget).index)))

    @classmethod
    def every(cls) -> Targets:
        return cls(tuple(OsTarget))

    @property
    def families(self) -> tuple[Family, ...]:
        present = {target.family for target in self.values}
        return tuple(family for family in Family if family in present)

    @property
    def single(self) -> OsTarget | None:
        return self.values[0] if len(self.values) == 1 else None

    def __iter__(self) -> Iterator[OsTarget]:
        return iter(self.values)

    def __contains__(self, target: object) -> bool:
        return target in self.values

    def __str__(self) -> str:
        return ", ".join(target.value for target in self.values)


class Visibility(StrEnum):
    """Exists because the column does, and the column exists because the purge job partitions
    on it. Nothing in this slice reads it from a request or writes it to a response; the API
    surface and the transition that can set PRIVATE arrive with the pull endpoint."""

    PUBLIC = "public"
    PRIVATE = "private"
