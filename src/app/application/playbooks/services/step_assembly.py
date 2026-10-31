"""Turning submitted steps into the two shapes every write path needs.

Shared by create and mint so the byte cap, the canonicalisation and the index numbering
cannot drift apart between them.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from src.app.domain.playbooks.errors.playbook_errors import (
    InvalidOsTargetError,
    StepPayloadTooLargeError,
)
from src.app.domain.playbooks.value_objects.os_target import OsTarget, Targets, TargetsError
from src.app.domain.playbooks.value_objects.version_step import VersionStep
from src.app.domain.steps.payloads.context import StepContext
from src.app.domain.steps.services.canonical_json import canonical_json_bytes
from src.app.domain.steps.services.step_factory import canonical_step

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from src.app.application.playbooks.dto.commands import NewStepCommand
    from src.app.domain.steps.services.canonical_json import JsonValue
    from src.app.domain.steps.services.step_factory import CanonicalStep

MAX_PAYLOAD_BYTES = 64 * 1024


def parse_os_target(value: str) -> OsTarget:
    try:
        return OsTarget(value)
    except ValueError as unknown:
        supported = ", ".join(target.value for target in OsTarget)
        raise InvalidOsTargetError(f"Supported targets are: {supported}.") from unknown


def parse_targets(values: Sequence[str]) -> Targets:
    """UNIVERSAL_SPEC U1-U2: any order in, the canonical set out."""
    try:
        return Targets.of(parse_os_target(value) for value in values)
    except TargetsError as invalid:
        raise InvalidOsTargetError(str(invalid)) from invalid


def assemble_steps(
    steps: Sequence[NewStepCommand],
) -> tuple[list[CanonicalStep], list[VersionStep]]:
    """Canonicalises every step and numbers them 0..n-1.

    The size check is on the CANONICAL bytes, which is the only measurement taken on what
    actually gets stored: the character bounds in the schemas run before normalisation, and
    NFC can change a string's length, so they are an early approximation rather than the
    limit.
    """
    canonical: list[CanonicalStep] = []
    assembled: list[VersionStep] = []
    for index, step in enumerate(steps):
        prepared = canonical_step(step.payload)
        # Canonicalising a second time rather than carrying the bytes out of canonical_step:
        # canonicalize is pure and idempotent, and at most 256 steps of at most 64 KiB this
        # costs nothing worth the coupling. Do not "optimise" it into a cache without first
        # checking that both of those remain true.
        if len(canonical_json_bytes(prepared.document)) > MAX_PAYLOAD_BYTES:
            raise StepPayloadTooLargeError(MAX_PAYLOAD_BYTES)
        canonical.append(prepared)
        assembled.append(
            VersionStep(
                index=index,
                step_hash=prepared.hash_id,
                context=step.context or StepContext(),
            )
        )
    return canonical, assembled


def indexed_documents(
    canonical: Sequence[CanonicalStep], version_steps: Sequence[VersionStep]
) -> list[tuple[int, Mapping[str, JsonValue]]]:
    """Each position with the document it runs, the shape the workspace policy judges."""
    documents = {step.hash_id: step.document for step in canonical}
    return [(step.index, documents[step.step_hash]) for step in version_steps]
