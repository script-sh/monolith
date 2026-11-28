"""Minting is where the shape of a version is fixed forever, so the checks that happen here
are the last chance to refuse something that would otherwise be frozen into a pull URL."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest

from src.app.domain.playbooks.entities.playbook import Playbook
from src.app.domain.playbooks.entities.playbook_version import (
    MAX_STEPS_PER_VERSION,
    PlaybookVersion,
)
from src.app.domain.playbooks.errors.playbook_errors import EmptyVersionError, TooManyStepsError
from src.app.domain.playbooks.value_objects.identifiers import PlaybookId, VersionId
from src.app.domain.playbooks.value_objects.os_target import OsTarget, Targets, Visibility
from src.app.domain.playbooks.value_objects.playbook_title import PlaybookTitle
from src.app.domain.playbooks.value_objects.short_id import ShortId
from src.app.domain.playbooks.value_objects.version_step import VersionStep
from src.app.domain.steps.payloads.context import StepContext
from src.app.domain.steps.value_objects.step_hash import StepHash
from src.app.domain.users.value_objects.user_id import UserId
from src.app.domain.workspaces.value_objects import WorkspaceId

PLAYBOOK = PlaybookId.generate()
AT = datetime(2026, 9, 12, tzinfo=UTC)


def _steps(count: int) -> list[VersionStep]:
    return [
        VersionStep(index=index, step_hash=StepHash(f"{index:064x}"), context=StepContext())
        for index in range(count)
    ]


def _mint(steps: list[VersionStep], *, version_number: int = 1) -> PlaybookVersion:
    return PlaybookVersion.mint(
        short_id=ShortId.random(),
        id=VersionId.generate(),
        playbook_id=PLAYBOOK,
        version_number=version_number,
        targets=Targets.of([OsTarget.UBUNTU]),
        context=StepContext(),
        steps=steps,
        at=AT,
    )


def test_a_version_with_no_steps_is_refused() -> None:
    """An empty version would compile to a script that does nothing while still handing out
    a pull URL that looks like it does something."""
    with pytest.raises(EmptyVersionError):
        _mint([])


def test_a_version_past_the_step_ceiling_is_refused() -> None:
    with pytest.raises(TooManyStepsError):
        _mint(_steps(MAX_STEPS_PER_VERSION + 1))


def test_the_ceiling_itself_is_allowed() -> None:
    """Off-by-one in the other direction: the limit is inclusive."""
    assert len(_mint(_steps(MAX_STEPS_PER_VERSION)).steps) == MAX_STEPS_PER_VERSION


def test_a_gap_in_the_indices_is_refused() -> None:
    """step_index is half the primary key of the assembly table, so a gap does not fail on
    insert - it silently drops a step out of the compiled script."""
    gapped = [_steps(3)[0], _steps(3)[2]]

    with pytest.raises(ValueError, match=r"0\.\.n-1"):
        _mint(gapped)


def test_revocation_keeps_the_first_timestamp() -> None:
    """Re-revoking would misreport when the link actually died, which is the one fact a
    revocation timestamp exists to record."""
    version = _mint(_steps(1))
    version.revoke(AT)
    version.revoke(datetime(2026, 12, 31, tzinfo=UTC))

    assert version.revoked_at == AT


def test_a_playbook_is_created_private_and_has_no_way_to_be_created_otherwise() -> None:
    """Nothing a person or an agent creates is downloadable until somebody opens it, so
    'created private' has to be true by construction rather than by convention."""
    playbook = Playbook.create(
        short_id=ShortId.random(),
        id=PLAYBOOK,
        workspace_id=WorkspaceId(uuid.uuid4()),
        user_id=UserId(1),
        title=PlaybookTitle("Nginx"),
        targets=Targets.of([OsTarget.UBUNTU]),
        context=StepContext(),
        current_version_id=VersionId.generate(),
        created_at=AT,
    )

    assert playbook.visibility is Visibility.PRIVATE
    assert "visibility" not in Playbook.create.__annotations__


def test_pointing_at_a_version_carries_its_defaults_forward_but_not_its_visibility() -> None:
    """os_target and context on the playbook are defaults for the next mint, not properties
    of the playbook - which is why a version freezes its own copy."""
    playbook = Playbook.create(
        short_id=ShortId.random(),
        id=PLAYBOOK,
        workspace_id=WorkspaceId(uuid.uuid4()),
        user_id=UserId(1),
        title=PlaybookTitle("Nginx"),
        targets=Targets.of([OsTarget.UBUNTU]),
        context=StepContext(),
        current_version_id=VersionId.generate(),
        created_at=AT,
    )
    moved = PlaybookVersion.mint(
        short_id=ShortId.random(),
        id=VersionId.generate(),
        playbook_id=PLAYBOOK,
        version_number=2,
        targets=Targets.of([OsTarget.ALPINE]),
        context=StepContext(cwd="/srv"),
        steps=_steps(1),
        at=AT,
    )

    playbook.point_at(moved, at=AT)

    assert playbook.current_version_id == moved.id
    assert playbook.os_target is OsTarget.ALPINE
    assert playbook.context.cwd == "/srv"
    assert playbook.visibility is Visibility.PRIVATE
