from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from src.app.domain.shared.value_object import ValueObject

if TYPE_CHECKING:
    from src.app.domain.steps.payloads.context import StepContext
    from src.app.domain.steps.value_objects.step_hash import StepHash


@dataclass(frozen=True, slots=True)
class VersionStep(ValueObject):
    """One row of the assembly: which step, in what position, with what context.

    The step itself is referenced by hash across an aggregate boundary rather than embedded -
    which is the whole point of content addressing. The context lives here and never in the
    step, because baking it into the payload would fragment dedup.
    """

    index: int
    step_hash: StepHash
    context: StepContext
