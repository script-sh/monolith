"""Minting: the unchanged-save rule, and the two inheritance readings of `null`."""

from __future__ import annotations

import pytest

from src.app.application.playbooks.dto.commands import (
    NewPlaybookCommand,
    NewStepCommand,
    NewVersionCommand,
)
from src.app.application.playbooks.use_cases.create_playbook import CreatePlaybook
from src.app.application.playbooks.use_cases.mint_version import MintVersion
from src.app.domain.playbooks.errors.playbook_errors import VersionUnchangedError
from src.app.domain.playbooks.value_objects.identifiers import PlaybookId
from src.app.domain.playbooks.value_objects.os_target import OsTarget
from src.app.domain.steps.payloads.context import StepContext
from src.app.domain.steps.payloads.modules import PackagePayload
from src.app.domain.users.value_objects.user_id import UserId
from tests._doubles import (
    InMemoryCompiledScripts,
    NoApprovals,
    NoPolicy,
    RecordingTasks,
    principal,
    stub_gate,
)
from tests.unit.application.playbook_fakes import (
    FakePlaybookRepository,
    FakeStepRepository,
    FakeUnitOfWork,
    FakeVersionRepository,
)

OWNER = principal(UserId(1))


def _step(name: str) -> NewStepCommand:
    return NewStepCommand(payload=PackagePayload(module="package", name=name))


class _World:
    def __init__(self) -> None:
        self.playbooks = FakePlaybookRepository()
        self.versions = FakeVersionRepository(self.playbooks)
        self.steps = FakeStepRepository()
        self.unit_of_work = FakeUnitOfWork()
        self.compiled = InMemoryCompiledScripts()
        self.create = CreatePlaybook(
            self.playbooks,
            self.steps,
            self.compiled,
            stub_gate(),
            self.unit_of_work,
            NoPolicy(),
            NoApprovals(),
            RecordingTasks(),
        )
        self.mint = MintVersion(
            self.playbooks,
            self.versions,
            self.steps,
            self.compiled,
            stub_gate(),
            self.unit_of_work,
            NoPolicy(),
            NoApprovals(),
            RecordingTasks(),
        )


async def _world_with_playbook(*, context: StepContext | None = None) -> tuple[_World, PlaybookId]:
    world = _World()
    created = await world.create.execute(
        OWNER,
        NewPlaybookCommand(
            title="Nginx", targets=("ubuntu",), steps=[_step("nginx")], context=context
        ),
    )
    return world, PlaybookId(created.summary.id)


async def test_an_identical_save_is_refused_and_writes_nothing() -> None:
    """The double-clicked Save. Returning the existing version instead would leave the client
    unable to tell a save from nothing-to-save, and a 201 on a resource that was not created
    would simply be untrue."""
    world, playbook_id = await _world_with_playbook()
    commits_before = world.unit_of_work.commits
    updates_before = world.playbooks.updates

    with pytest.raises(VersionUnchangedError):
        await world.mint.execute(OWNER, playbook_id, NewVersionCommand(steps=[_step("nginx")]))

    assert world.unit_of_work.commits == commits_before
    assert world.playbooks.updates == updates_before
    assert len(world.playbooks.versions[str(playbook_id)]) == 1


async def test_a_changed_save_mints_the_next_version() -> None:
    world, playbook_id = await _world_with_playbook()

    minted = await world.mint.execute(
        OWNER, playbook_id, NewVersionCommand(steps=[_step("nginx"), _step("curl")])
    )

    assert minted.version_number == 2
    assert world.playbooks.rows[str(playbook_id)].current_version_id.value == minted.id


async def test_a_null_context_inherits_the_current_default() -> None:
    world, playbook_id = await _world_with_playbook(context=StepContext(cwd="/opt/app"))

    minted = await world.mint.execute(
        OWNER, playbook_id, NewVersionCommand(steps=[_step("curl")], context=None)
    )

    assert minted.context == {"cwd": "/opt/app"}


async def test_an_explicitly_empty_context_clears_the_default() -> None:
    """The bug this guards against is treating `{}` as absent. In JSON `"context": null` means
    inherit and `"context": {}` means explicitly nothing, and they stay distinguishable
    because StepContext() is not None."""
    world, playbook_id = await _world_with_playbook(context=StepContext(cwd="/opt/app"))

    minted = await world.mint.execute(
        OWNER,
        playbook_id,
        NewVersionCommand(steps=[_step("curl")], context=StepContext()),
    )

    assert minted.context == {}
    assert world.playbooks.rows[str(playbook_id)].context == StepContext()


async def test_a_supplied_target_is_frozen_here_and_becomes_the_next_default() -> None:
    """Moving from Ubuntu to Alpine is legitimate; what must not happen is the earlier
    version silently changing what it compiles for."""
    world, playbook_id = await _world_with_playbook()
    first = world.playbooks.versions[str(playbook_id)][0]

    minted = await world.mint.execute(
        OWNER, playbook_id, NewVersionCommand(steps=[_step("nginx")], targets=("alpine",))
    )

    assert minted.targets == ("alpine",)
    assert first.os_target is OsTarget.UBUNTU
    assert world.playbooks.rows[str(playbook_id)].os_target is OsTarget.ALPINE


async def test_the_same_steps_under_a_different_target_are_not_unchanged() -> None:
    """The target is part of the fingerprint: the same steps compiled for another
    distribution are a different script, so this must not be refused as a no-op."""
    world, playbook_id = await _world_with_playbook()

    minted = await world.mint.execute(
        OWNER, playbook_id, NewVersionCommand(steps=[_step("nginx")], targets=("alpine",))
    )

    assert minted.version_number == 2
