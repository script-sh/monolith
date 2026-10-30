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

    from src.app.domain.playbooks.value_objects.identifiers import VersionId

MAX_RUN_SECONDS: Final = 7 * 86_400
MAX_OS_LENGTH: Final = 64
_OS: Final = re.compile(r"^[a-z0-9.-]{0,64}$")


class RunStatus(StrEnum):
    OK = "ok"
    FAILED = "failed"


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

    def __post_init__(self) -> None:
        if not 0 <= self.total <= MAX_STEPS_PER_VERSION:
            raise InvalidRunReportError("total")
        if not 0 <= self.step <= self.total:
            raise InvalidRunReportError("step")
        if not 0 <= self.exit_code <= 255:
            raise InvalidRunReportError("exit")
        if (self.status is RunStatus.OK) != (self.exit_code == 0):
            raise InvalidRunReportError("status")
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
