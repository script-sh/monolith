from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING

from src.app.domain.steps.services.canonical_json import canonicalize, digest
from src.app.domain.steps.value_objects.module_name import ModuleName

if TYPE_CHECKING:
    from src.app.domain.steps.payloads.modules import StepPayload
    from src.app.domain.steps.services.canonical_json import JsonValue
    from src.app.domain.steps.value_objects.step_hash import StepHash


@dataclass(frozen=True, slots=True)
class CanonicalStep:
    module: ModuleName
    document: Mapping[str, JsonValue]
    hash_id: StepHash


def canonical_step(payload: StepPayload) -> CanonicalStep:
    """The only way to obtain a step hash.

    Read the signature as the enforcement of CAS purity: there is no parameter through which
    context could enter, and no payload variant declares a context field, so the invariant
    is structural rather than a rule somebody has to remember.

    Defaults are materialised on purpose - model_dump without exclude_unset or
    exclude_defaults - so that an omitted `state` and an explicit "present" are one step. The
    accepted consequence is that hash identity is bound to the schema's defaults: changing a
    default defines a new action and yields new hashes. Golden tests make that deliberate.
    """
    document = canonicalize(payload.model_dump(mode="json", by_alias=False))
    assert isinstance(document, Mapping)
    return CanonicalStep(
        module=ModuleName(payload.module),
        document=document,
        hash_id=digest(document),
    )
