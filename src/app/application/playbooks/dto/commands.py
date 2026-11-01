from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

    from src.app.domain.playbooks.value_objects.identifiers import VersionId
    from src.app.domain.steps.payloads.context import StepContext
    from src.app.domain.steps.payloads.modules import StepPayload
    from src.app.domain.workspaces.value_objects import WorkspaceId


@dataclass(frozen=True, slots=True)
class NewStepCommand:
    payload: StepPayload
    context: StepContext | None = None


@dataclass(frozen=True, slots=True)
class NewPlaybookCommand:
    title: str
    targets: Sequence[str]
    steps: Sequence[NewStepCommand]
    context: StepContext | None = None
    # None means the caller's personal workspace.
    workspace_id: WorkspaceId | None = None


@dataclass(frozen=True, slots=True)
class NewVersionCommand:
    """`None` on targets or context means INHERIT the playbook's current default; a value
    means use it for this version and make it the new default.

    The distinction matters and is easy to lose: `"context": null` inherits, while
    `"context": {}` is an explicit empty context that clears the default. They stay
    distinguishable because StepContext() is not None.
    """

    steps: Sequence[NewStepCommand]
    targets: Sequence[str] | None = None
    context: StepContext | None = None
    restored_from: VersionId | None = None
