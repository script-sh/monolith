from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from src.app.domain.shared.value_object import ValueObject
from src.app.domain.steps.services.canonical_json import canonical_json_bytes

if TYPE_CHECKING:
    from collections.abc import Sequence

    from src.app.domain.playbooks.value_objects.os_target import OsTarget
    from src.app.domain.playbooks.value_objects.version_step import VersionStep
    from src.app.domain.steps.payloads.context import StepContext


@dataclass(frozen=True, slots=True)
class VersionFingerprint(ValueObject):
    """Everything that decides whether a save changed anything.

    Equality here IS the no-op rule, so that rule is one value comparison rather than a chain
    of ifs in a use case that a later reader could extend incorrectly. Contexts are compared
    as canonical bytes rather than as models, so that reordering an env mapping cannot make
    an unchanged save look changed.

    Step order is part of the identity: the tuple preserves it, so swapping two steps is a
    different fingerprint even though the set of hashes is the same.
    """

    os_target: OsTarget
    context: bytes
    steps: tuple[tuple[str, bytes], ...]


def fingerprint_of(
    os_target: OsTarget, context: StepContext, steps: Sequence[VersionStep]
) -> VersionFingerprint:
    """One definition, reachable before a version exists.

    The mint path has to decide whether a save changed anything BEFORE allocating a version
    number and an id for it, and the entity property has to answer the same question for a
    version already minted. Two implementations of "what makes a version distinct" is exactly
    how a later edit ends up applying to only one of them.
    """
    return VersionFingerprint(
        os_target=os_target,
        context=canonical_json_bytes(context.to_json()),
        steps=tuple(
            (step.step_hash.value, canonical_json_bytes(step.context.to_json())) for step in steps
        ),
    )
