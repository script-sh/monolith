from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from src.app.domain.shared.value_object import ValueObject

if TYPE_CHECKING:
    from src.app.domain.playbooks.value_objects.os_target import OsTarget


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
