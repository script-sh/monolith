"""The fingerprint decides whether a save changed anything. A false match refuses a
legitimate save with 409; a false mismatch mints a duplicate version. Neither raises and
neither logs, so both look like correct behaviour from outside."""

from __future__ import annotations

from datetime import UTC, datetime

from src.app.domain.playbooks.entities.playbook_version import PlaybookVersion
from src.app.domain.playbooks.value_objects.identifiers import PlaybookId, VersionId
from src.app.domain.playbooks.value_objects.os_target import OsTarget, Targets
from src.app.domain.playbooks.value_objects.short_id import ShortId
from src.app.domain.playbooks.value_objects.version_step import VersionStep
from src.app.domain.steps.payloads.context import StepContext
from src.app.domain.steps.value_objects.step_hash import StepHash

PLAYBOOK = PlaybookId.generate()
AT = datetime(2026, 9, 12, tzinfo=UTC)
FIRST = StepHash("a" * 64)
SECOND = StepHash("b" * 64)


def _version(
    *, steps: list[VersionStep], targets: Targets = Targets.of([OsTarget.UBUNTU])
) -> PlaybookVersion:
    return PlaybookVersion.mint(
        short_id=ShortId.random(),
        id=VersionId.generate(),
        playbook_id=PLAYBOOK,
        version_number=1,
        targets=targets,
        context=StepContext(),
        steps=steps,
        at=AT,
    )


def _step(index: int, step_hash: StepHash, **context: object) -> VersionStep:
    return VersionStep(index=index, step_hash=step_hash, context=StepContext(**context))


def test_two_versions_of_the_same_content_share_a_fingerprint() -> None:
    one = _version(steps=[_step(0, FIRST), _step(1, SECOND)])
    other = _version(steps=[_step(0, FIRST), _step(1, SECOND)])

    assert one.fingerprint == other.fingerprint
    # The ids differ, so identity is genuinely being taken from the content.
    assert one.id != other.id


def test_swapping_two_steps_is_a_different_version() -> None:
    """Order is part of what a playbook means: installing then configuring is not the same
    desired state as configuring then installing, even though the set of steps is equal."""
    one = _version(steps=[_step(0, FIRST), _step(1, SECOND)])
    swapped = _version(steps=[_step(0, SECOND), _step(1, FIRST)])

    assert one.fingerprint != swapped.fingerprint


def test_the_target_os_is_part_of_the_fingerprint() -> None:
    """Same steps compiled for a different distribution is a different script, so re-minting
    after switching targets must not be refused as unchanged."""
    ubuntu = _version(steps=[_step(0, FIRST)], targets=Targets.of([OsTarget.UBUNTU]))
    alpine = _version(steps=[_step(0, FIRST)], targets=Targets.of([OsTarget.ALPINE]))

    assert ubuntu.fingerprint != alpine.fingerprint


def test_reordering_an_env_mapping_is_not_a_change() -> None:
    """Contexts are compared as canonical bytes precisely so that a mapping the client
    happened to serialise in a different order does not look like an edit."""
    one = _version(steps=[_step(0, FIRST, env={"B": "2", "A": "1"})])
    other = _version(steps=[_step(0, FIRST, env={"A": "1", "B": "2"})])

    assert one.fingerprint == other.fingerprint


def test_an_empty_env_and_no_env_are_the_same_context() -> None:
    """StepContext normalises {} to None so "no environment" has one spelling; without that
    a client sending an empty object would be told its unchanged save changed something."""
    one = _version(steps=[_step(0, FIRST, env={})])
    other = _version(steps=[_step(0, FIRST)])

    assert one.fingerprint == other.fingerprint


def test_changing_one_step_context_changes_the_version() -> None:
    one = _version(steps=[_step(0, FIRST, cwd="/opt/app")])
    other = _version(steps=[_step(0, FIRST, cwd="/opt/other")])

    assert one.fingerprint != other.fingerprint
