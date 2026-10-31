"""What a machine reported it has, and what OSV says about it (`VULNERABILITIES_SPEC.md`)."""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from datetime import datetime
    from uuid import UUID

MAX_FIELD: Final = 100
SUMMARY_LENGTH: Final = 200
_NAME: Final = re.compile(r"^[a-z0-9][a-z0-9+._-]{0,99}$")
_VERSION: Final = re.compile(r"^[A-Za-z0-9.+~:_-]{1,100}$")
_DEBIAN: Final = re.compile(r"^debian-(\d+)$")
_UBUNTU: Final = re.compile(r"^ubuntu-(\d+)\.(\d+)$")
_ALPINE: Final = re.compile(r"^alpine-(\d+)\.(\d+)(?:\.\d+)?$")


class InvalidPackagesError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class InstalledPackage:
    """A source package and the version installed, as the machine reported it (V1, V2)."""

    name: str
    version: str


def parse_packages(raw: str, limit: int) -> tuple[InstalledPackage, ...]:
    """`nginx=1.22.1-9,glibc=2.36-9+deb12u14`; empty is none."""
    if raw == "":
        return ()
    found: list[InstalledPackage] = []
    for pair in raw.split(","):
        name, separator, version = pair.partition("=")
        if not separator or not _NAME.match(name) or not _VERSION.match(version):
            raise InvalidPackagesError(pair[:MAX_FIELD])
        found.append(InstalledPackage(name, version))
    if len(found) > limit or len({package.name for package in found}) != len(found):
        raise InvalidPackagesError("packages")
    return tuple(found)


def ecosystem_for(os: str | None) -> str | None:
    """V4: OSV's name for the distribution a report came from; None for one it does not cover."""
    if os is None:
        return None
    if debian := _DEBIAN.match(os):
        return f"Debian:{debian[1]}"
    if ubuntu := _UBUNTU.match(os):
        major, minor = ubuntu[1], ubuntu[2]
        long_term = minor == "04" and int(major) % 2 == 0
        return f"Ubuntu:{major}.{minor}" + (":LTS" if long_term else "")
    if alpine := _ALPINE.match(os):
        return f"Alpine:v{alpine[1]}.{alpine[2]}"
    return None


@dataclass(frozen=True, slots=True)
class Fix:
    advisory: str
    cve: str | None
    summary: str
    fixed: str


@dataclass(frozen=True, slots=True)
class Assessment:
    """V5: what the advisories against one installed package come to."""

    fixable: tuple[Fix, ...]
    unfixed: int


def _cve(advisory: Mapping[str, Any]) -> str | None:
    names = [*advisory.get("upstream", []), *advisory.get("aliases", [])]
    return next((name for name in names if str(name).startswith("CVE-")), None)


def _summary(advisory: Mapping[str, Any]) -> str:
    text = str(advisory.get("summary") or advisory.get("details") or "")
    flat = " ".join(text.split())
    return flat if len(flat) <= SUMMARY_LENGTH else flat[: SUMMARY_LENGTH - 1] + "…"


def fixed_version(advisory: Mapping[str, Any], ecosystem: str, name: str) -> str | None:
    """The version the distribution fixed this package in, if it has."""
    for affected in advisory.get("affected", []):
        package = affected.get("package", {})
        if package.get("ecosystem") != ecosystem or package.get("name") != name:
            continue
        fixes = [
            str(event["fixed"])
            for found in affected.get("ranges", [])
            for event in found.get("events", [])
            if "fixed" in event
        ]
        if fixes:
            return fixes[-1]
    return None


def assess(advisories: Sequence[Mapping[str, Any]], ecosystem: str, name: str) -> Assessment:
    fixable: list[Fix] = []
    unfixed = 0
    for advisory in advisories:
        fixed = fixed_version(advisory, ecosystem, name)
        if fixed is None:
            unfixed += 1
            continue
        fixable.append(
            Fix(
                advisory=str(advisory.get("id", "")),
                cve=_cve(advisory),
                summary=_summary(advisory),
                fixed=fixed,
            )
        )
    fixable.sort(key=lambda fix: fix.advisory)
    return Assessment(fixable=tuple(fixable), unfixed=unfixed)


@dataclass(frozen=True, slots=True)
class Triple:
    ecosystem: str
    name: str
    version: str


@dataclass(frozen=True, slots=True)
class Scan:
    triple: Triple
    assessment: Assessment
    scanned_at: datetime


@dataclass(frozen=True, slots=True)
class ReportedPackages:
    """A machine's latest report that carried packages (V6)."""

    key: str
    kind: str
    reported_at: datetime
    os: str | None
    packages: tuple[InstalledPackage, ...]

    @property
    def ecosystem(self) -> str | None:
        return ecosystem_for(self.os)


class PackageScanRepository(ABC):
    @abstractmethod
    async def due(self, since: datetime, stale_before: datetime, limit: int) -> list[Triple]:
        """Triples from reports since `since` not scanned since `stale_before`."""

    @abstractmethod
    async def advisories(self, ids: Sequence[str]) -> dict[str, tuple[str, dict[str, Any]]]:
        """Cached advisories by id: (modified, document)."""

    @abstractmethod
    async def keep_advisory(
        self, advisory_id: str, modified: str, document: dict[str, Any]
    ) -> None: ...

    @abstractmethod
    async def save(self, scan: Scan) -> None: ...

    @abstractmethod
    async def reported(self, playbook_id: UUID, since: datetime) -> list[ReportedPackages]:
        """Per machine identity, its latest report with packages for any version of the playbook."""

    @abstractmethod
    async def scans(self, triples: Sequence[Triple]) -> dict[Triple, Scan]: ...
