"""What a script says about its own run (`RUN_HISTORY_SPEC.md` H5). A claim, never proof: anyone
who can pull a version can post one, so every field is bounded and checked here."""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Final

from src.app.domain.playbooks.entities.playbook_version import MAX_STEPS_PER_VERSION

if TYPE_CHECKING:
    from datetime import datetime

    from src.app.domain.packages.advisories import InstalledPackage
    from src.app.domain.playbooks.value_objects.identifiers import VersionId

MAX_RUN_SECONDS: Final = 7 * 86_400
MAX_OS_LENGTH: Final = 64
_OS: Final = re.compile(r"^[a-z0-9.-]{0,64}$")


class RunStatus(StrEnum):
    OK = "ok"
    FAILED = "failed"
    # DRIFT_SPEC D5: a check run - nothing would change, or something would.
    CLEAN = "clean"
    DRIFT = "drift"


DRIFT_EXIT: Final = 3
_CHECKS: Final = frozenset({RunStatus.CLEAN, RunStatus.DRIFT})


def parse_steps(raw: str) -> tuple[int, ...]:
    """`2,5` as a script sends it; empty is none. Anything else is not a report."""
    if raw == "":
        return ()
    try:
        return tuple(int(part) for part in raw.split(","))
    except ValueError:
        raise InvalidRunReportError("steps") from None


class InvalidRunReportError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class RunReport:
    version_id: VersionId
    status: RunStatus
    step: int
    total: int
    exit_code: int
    seconds: int
    os: str | None
    client_ip: str | None
    drifted: tuple[int, ...] = ()
    unchecked: tuple[int, ...] = ()
    # VULNERABILITIES_SPEC V1, V2: parsed and bounded by `parse_packages`.
    packages: tuple[InstalledPackage, ...] = ()

    def __post_init__(self) -> None:
        if not 0 <= self.total <= MAX_STEPS_PER_VERSION:
            raise InvalidRunReportError("total")
        if not 0 <= self.step <= self.total:
            raise InvalidRunReportError("step")
        if not 0 <= self.exit_code <= 255:
            raise InvalidRunReportError("exit")
        expected_exit = {RunStatus.OK: 0, RunStatus.CLEAN: 0, RunStatus.DRIFT: DRIFT_EXIT}
        if self.status is RunStatus.FAILED:
            if self.exit_code == 0:
                raise InvalidRunReportError("status")
        elif self.exit_code != expected_exit[self.status]:
            raise InvalidRunReportError("status")
        for steps in (self.drifted, self.unchecked):
            if self.status not in _CHECKS and steps:
                raise InvalidRunReportError("steps")
            if list(steps) != sorted(set(steps)) or any(not 1 <= s <= self.total for s in steps):
                raise InvalidRunReportError("steps")
        if (self.status is RunStatus.DRIFT) != bool(self.drifted):
            raise InvalidRunReportError("drifted")
        if not 0 <= self.seconds <= MAX_RUN_SECONDS:
            raise InvalidRunReportError("seconds")
        if self.os is not None and not _OS.match(self.os):
            raise InvalidRunReportError("os")


@dataclass(frozen=True, slots=True)
class RecordedRun:
    id: int
    version_id: VersionId
    version_number: int
    status: RunStatus
    step: int
    total: int
    exit_code: int
    seconds: int
    os: str | None
    client_ip: str | None
    reported_at: datetime
    drifted: tuple[int, ...] = ()
    unchecked: tuple[int, ...] = ()
