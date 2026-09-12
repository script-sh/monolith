from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Self

from src.app.domain.playbooks.errors.playbook_errors import EmptyVersionError, TooManyStepsError
from src.app.domain.playbooks.value_objects.identifiers import VersionId
from src.app.domain.playbooks.value_objects.version_fingerprint import VersionFingerprint
from src.app.domain.shared.entity import Entity
from src.app.domain.steps.services.canonical_json import canonical_json_bytes

if TYPE_CHECKING:
    from collections.abc import Sequence

    from src.app.domain.playbooks.value_objects.identifiers import PlaybookId
    from src.app.domain.playbooks.value_objects.os_target import OsTarget
    from src.app.domain.playbooks.value_objects.version_step import VersionStep
    from src.app.domain.steps.payloads.context import StepContext

MAX_STEPS_PER_VERSION = 256


@dataclass(eq=False, kw_only=True)
class PlaybookVersion(Entity[VersionId]):
    """An immutable snapshot. Nothing here mutates after minting except revocation, which is
    a kill switch rather than an edit."""

    # Narrowed from Entity's `IdT | None`: mint requires an id, so there is no unsaved
    # version without one and no caller should have to handle a None that cannot occur.
    id: VersionId
    playbook_id: PlaybookId
    version_number: int
    os_target: OsTarget
    context: StepContext
    steps: tuple[VersionStep, ...] = field(default_factory=tuple)
    created_at: datetime
    revoked_at: datetime | None = None

    @classmethod
    def mint(
        cls,
        *,
        id: VersionId,
        playbook_id: PlaybookId,
        version_number: int,
        os_target: OsTarget,
        context: StepContext,
        steps: Sequence[VersionStep],
        at: datetime | None = None,
    ) -> Self:
        """`id` is supplied, never generated here.

        On the create path it has to be the same value already written into
        playbooks.current_version_id: the foreign key between the two tables is deferred to
        COMMIT precisely so both rows can be written in one transaction, and a version that
        generated its own uuid would not be the one the playbook row points at. The failure
        would surface at COMMIT, far from the cause.
        """
        if not steps:
            raise EmptyVersionError
        if len(steps) > MAX_STEPS_PER_VERSION:
            raise TooManyStepsError(MAX_STEPS_PER_VERSION)
        # Contiguous and ordered: step_index is the primary key alongside version_id, and a
        # gap would silently drop a step from the compiled script rather than fail.
        if [step.index for step in steps] != list(range(len(steps))):
            # Not a domain error with a wire code: the use case builds these indices, so a
            # gap here is a defect in this code rather than anything a caller sent.
            raise ValueError("Step indices must be exactly 0..n-1, in order.")
        if version_number < 1:
            raise ValueError("A version number starts at 1.")
        return cls(
            id=id,
            playbook_id=playbook_id,
            version_number=version_number,
            os_target=os_target,
            context=context,
            steps=tuple(steps),
            created_at=at or datetime.now(UTC),
        )

    @property
    def fingerprint(self) -> VersionFingerprint:
        return VersionFingerprint(
            os_target=self.os_target,
            context=canonical_json_bytes(self.context.model_dump(mode="json")),
            steps=tuple(
                (step.step_hash.value, canonical_json_bytes(step.context.model_dump(mode="json")))
                for step in self.steps
            ),
        )

    @property
    def is_revoked(self) -> bool:
        return self.revoked_at is not None

    def revoke(self, at: datetime | None = None) -> None:
        """Idempotent: the first revocation is the one that counts, and re-stamping would
        misreport when the link actually died."""
        if self.is_revoked:
            return
        self.revoked_at = at or datetime.now(UTC)
