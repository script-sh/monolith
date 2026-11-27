"""Static analysis of emitted shell, behind a port.

`shellcheck` is an external dependency in the fullest sense - a binary, a process boundary, a
timeout and an exit code - so it is reached through a port rather than called from the gate. That
also lets the gate be tested without the binary present, which matters because the one test that
genuinely needs it is an integration test and the rest are not.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence


@dataclass(frozen=True, slots=True)
class ScriptFinding:
    """`label` is whatever key the caller used for the fragment, handed back unchanged so the
    gate can turn it into a field path without the adapter knowing what a step is."""

    label: str
    code: str
    line: int
    message: str


class ScriptChecker(ABC):
    @abstractmethod
    async def check(self, fragments: Mapping[str, str]) -> Sequence[ScriptFinding]:
        """Every fragment in one call. Raises `ScriptCheckerUnavailableError` when the tool
        itself fails - a missing binary, a crash, a timeout - which is never a finding about
        the input and must not be reported as one."""

    @abstractmethod
    async def version(self) -> str:
        """Recorded beside every compiled script, so a stored row can say what judged it."""


class ScriptCheckerUnavailableError(Exception):
    """Deliberately not an `AppError`: the application layer decides what a failed checker means
    for a publish, and what it means is a refusal rather than a pass."""


class ScriptCheckerBusyError(ScriptCheckerUnavailableError):
    """Every slot stayed taken for the whole wait: a refusal like any other, but one worth
    retrying in a moment."""
