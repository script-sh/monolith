"""Both write paths must take the playbook row lock, not an ordinary read.

The lock is what serialises a mint against a concurrent delete. Lose it and a version can be
written after the revocation sweep has already run - leaving a live pull URL on a playbook
its owner believes they destroyed, which is the most damaging silent failure in this slice.

It is asserted structurally because it cannot be asserted behaviourally: the damaging
interleaving needs the delete to commit in the window between the mint's read and its write,
and that window cannot be forced from outside the process. An integration test that races the
two stays green with the lock removed, so it proves nothing about this.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from src.app.application.playbooks.dto.commands import (
    NewPlaybookCommand,
    NewStepCommand,
    NewVersionCommand,
)
from src.app.application.playbooks.use_cases.create_playbook import CreatePlaybook
from src.app.application.playbooks.use_cases.edit_playbook import (
    DeletePlaybook,
    RenamePlaybook,
    SetPlaybookTags,
)
from src.app.application.playbooks.use_cases.mint_version import MintVersion
from src.app.domain.playbooks.value_objects.identifiers import PlaybookId
from src.app.domain.steps.payloads.modules import PackagePayload

if TYPE_CHECKING:
    from src.app.domain.playbooks.entities.playbook import Playbook
from src.app.domain.users.value_objects.user_id import UserId
from tests._doubles import (
    InMemoryCompiledScripts,
    NoApprovals,
    NoChangeRequests,
    NoPolicy,
    RecordingTasks,
    principal,
    stub_gate,
)
from tests.unit.application.playbook_fakes import (
    FakePlaybookRepository,
    FakeStepRepository,
    FakeTagRepository,
    FakeUnitOfWork,
    FakeVersionRepository,
    no_insights,
)

OWNER = principal(UserId(1))


class _RecordingPlaybooks(FakePlaybookRepository):
    def __init__(self) -> None:
        super().__init__()
        self.locked: list[str] = []
        self.read_unlocked: list[str] = []
        self.blanket_updates: list[str] = []

    async def lock(self, playbook_id: PlaybookId) -> object:  # type: ignore[override]
        self.locked.append(str(playbook_id))
        return await super().lock(playbook_id)

    async def get(self, playbook_id: PlaybookId) -> object:  # type: ignore[override]
        self.read_unlocked.append(str(playbook_id))
        return await super().get(playbook_id)

    async def update(self, playbook: Playbook) -> None:
        self.blanket_updates.append(str(playbook.id))
        await super().update(playbook)


def _step(name: str) -> NewStepCommand:
    return NewStepCommand(payload=PackagePayload(module="package", name=name))


@pytest.fixture
async def world() -> tuple[
    _RecordingPlaybooks, FakeVersionRepository, FakeStepRepository, FakeUnitOfWork, PlaybookId
]:
    playbooks = _RecordingPlaybooks()
    versions = FakeVersionRepository(playbooks)
    steps = FakeStepRepository()
    unit_of_work = FakeUnitOfWork()
    created = await CreatePlaybook(
        playbooks,
        steps,
        InMemoryCompiledScripts(),
        stub_gate(),
        unit_of_work,
        NoPolicy(),
        NoApprovals(),
        RecordingTasks(),
    ).execute(OWNER, NewPlaybookCommand(title="Nginx", targets=("ubuntu",), steps=[_step("nginx")]))
    playbooks.locked.clear()
    playbooks.read_unlocked.clear()
    return playbooks, versions, steps, unit_of_work, PlaybookId(created.summary.id)


async def test_minting_takes_the_row_lock(
    world: tuple[
        _RecordingPlaybooks, FakeVersionRepository, FakeStepRepository, FakeUnitOfWork, PlaybookId
    ],
) -> None:
    playbooks, versions, steps, unit_of_work, playbook_id = world

    await MintVersion(
        playbooks,
        versions,
        steps,
        InMemoryCompiledScripts(),
        stub_gate(),
        unit_of_work,
        NoPolicy(),
        NoApprovals(),
        RecordingTasks(),
    ).execute(OWNER, playbook_id, NewVersionCommand(steps=[_step("curl")]))

    assert playbooks.locked == [str(playbook_id)]
    assert playbooks.read_unlocked == []


async def test_deleting_takes_the_same_row_lock(
    world: tuple[
        _RecordingPlaybooks, FakeVersionRepository, FakeStepRepository, FakeUnitOfWork, PlaybookId
    ],
) -> None:
    playbooks, _, _, unit_of_work, playbook_id = world

    await DeletePlaybook(playbooks, NoChangeRequests(), unit_of_work).execute(
        OWNER, playbook_id, "Nginx"
    )

    assert playbooks.locked == [str(playbook_id)]
    assert playbooks.read_unlocked == []


async def test_tagging_takes_the_same_row_lock(
    world: tuple[
        _RecordingPlaybooks, FakeVersionRepository, FakeStepRepository, FakeUnitOfWork, PlaybookId
    ],
) -> None:
    """A tag set is replaced by a delete and an insert. Two replacements of the same set that
    interleave collide on the primary key and one answers 500; the row lock is what orders them."""
    playbooks, versions, _, unit_of_work, playbook_id = world
    tags = FakeTagRepository()

    await SetPlaybookTags(
        playbooks, versions, InMemoryCompiledScripts(), tags, no_insights(tags), unit_of_work
    ).execute(OWNER, playbook_id, ["Web", "web", " db "])

    assert playbooks.locked == [str(playbook_id)]
    assert playbooks.read_unlocked == []
    assert tags.tags == {playbook_id: ("db", "web")}


async def test_renaming_does_not_need_the_lock(
    world: tuple[
        _RecordingPlaybooks, FakeVersionRepository, FakeStepRepository, FakeUnitOfWork, PlaybookId
    ],
) -> None:
    """Not an oversight: a rename touches one column nothing else reads to make a decision,
    so serialising it would cost contention for no invariant.

    That premise is only true because the rename writes the title through its own targeted
    UPDATE. Routing it through the blanket `update` would make it false - that one writes back
    `current_version_id` and `deleted_at` from a read taken without the lock, and the moving
    pull link resolves through the first of those. The companion assertion below is what keeps
    the two facts tied together.
    """
    playbooks, versions, _, unit_of_work, playbook_id = world

    await RenamePlaybook(
        playbooks, versions, InMemoryCompiledScripts(), no_insights(), unit_of_work
    ).execute(OWNER, playbook_id, "Other")

    assert playbooks.locked == []
    assert playbooks.blanket_updates == [], (
        "a rename must not write back current_version_id or deleted_at from an unlocked read"
    )
