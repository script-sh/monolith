from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping
    from datetime import datetime

    from src.app.domain.steps.services.canonical_json import JsonValue
    from src.app.domain.steps.value_objects.module_name import ModuleName
    from src.app.domain.steps.value_objects.step_hash import StepHash


@dataclass(frozen=True, slots=True)
class Step:
    """A stored CAS row. Deliberately behaviourless: the row is immutable by construction, so
    there is nothing to enforce after creation. It exists so the repository has something to
    return when a version's steps are read back."""

    hash_id: StepHash
    payload: Mapping[str, JsonValue]
    module: ModuleName
    created_at: datetime
