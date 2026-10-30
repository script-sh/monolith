"""Every single-resource use case must route its access decision through the one policy.

Parametrised on purpose: a use case added later that forgets the check fails here rather
than shipping a hole nobody looks for. It is also the first real exercise of the seam built
in Phase 0 - access_policy.py itself did not change to accommodate any of this.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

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
from src.app.application.playbooks.use_cases.read_playbooks import (
    GetPlaybook,
    GetVersion,
    GetVersionScript,
    ListPlaybooks,
    ListVersions,
)
from src.app.core.errors.base import ForbiddenError
from src.app.domain.playbooks.repositories.playbook_repository import PlaybookFilter
from src.app.domain.playbooks.value_objects.identifiers import PlaybookId, VersionId
from src.app.domain.steps.payloads.modules import PackagePayload
from src.app.domain.users.value_objects.user_id import UserId
from tests._doubles import InMemoryCompiledScripts, stub_gate
from tests.unit.application.playbook_fakes import (
    FakePlaybookRepository,
    FakeStepRepository,
    FakeTagRepository,
    FakeUnitOfWork,
    FakeVersionRepository,
    no_insights,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

OWNER = UserId(1)
STRANGER = UserId(2)


class _World:
    def __init__(self) -> None:
        self.playbooks = FakePlaybookRepository()
        self.versions = FakeVersionRepository(self.playbooks)
        self.steps = FakeStepRepository()
        self.unit_of_work = FakeUnitOfWork()
        self.tags = FakeTagRepository()


async def _seeded() -> tuple[_World, PlaybookId, VersionId]:
    world = _World()
    created = await CreatePlaybook(
        world.playbooks, world.steps, InMemoryCompiledScripts(), stub_gate(), world.unit_of_work
    ).execute(
        OWNER,
        NewPlaybookCommand(
            title="Nginx",
            os_target="ubuntu",
            steps=[NewStepCommand(payload=PackagePayload(module="package", name="nginx"))],
        ),
    )
    return world, PlaybookId(created.summary.id), VersionId(created.current_version.id)


def _calls(
    world: _World, playbook_id: PlaybookId, version_id: VersionId
) -> dict[str, Callable[[UserId], Awaitable[Any]]]:
    return {
        "get": lambda actor: GetPlaybook(
            world.playbooks, world.versions, world.steps, InMemoryCompiledScripts(), no_insights()
        ).execute(actor, playbook_id),
        "rename": lambda actor: RenamePlaybook(
            world.playbooks,
            world.versions,
            InMemoryCompiledScripts(),
            no_insights(),
            world.unit_of_work,
        ).execute(actor, playbook_id, "Renamed"),
        "set_tags": lambda actor: SetPlaybookTags(
            world.playbooks,
            world.versions,
            InMemoryCompiledScripts(),
            world.tags,
            no_insights(world.tags),
            world.unit_of_work,
        ).execute(actor, playbook_id, ["web"]),
        "mint": lambda actor: MintVersion(
            world.playbooks,
            world.versions,
            world.steps,
            InMemoryCompiledScripts(),
            stub_gate(),
            world.unit_of_work,
        ).execute(
            actor,
            playbook_id,
            NewVersionCommand(
                steps=[NewStepCommand(payload=PackagePayload(module="package", name="curl"))]
            ),
        ),
        "delete": lambda actor: DeletePlaybook(world.playbooks, world.unit_of_work).execute(
            actor, playbook_id, "Nginx"
        ),
        "list_versions": lambda actor: ListVersions(
            world.playbooks, world.versions, no_insights()
        ).execute(actor, playbook_id, 20, 0),
        "get_version": lambda actor: GetVersion(
            world.versions, world.steps, InMemoryCompiledScripts(), no_insights()
        ).execute(actor, version_id),
        "get_script": lambda actor: GetVersionScript(
            world.versions, InMemoryCompiledScripts()
        ).execute(actor, version_id),
    }


@pytest.mark.parametrize(
    "use_case",
    [
        "get",
        "rename",
        "set_tags",
        "mint",
        "delete",
        "list_versions",
        "get_version",
        "get_script",
    ],
)
async def test_a_stranger_is_refused(use_case: str) -> None:
    world, playbook_id, version_id = await _seeded()

    with pytest.raises(ForbiddenError):
        await _calls(world, playbook_id, version_id)[use_case](STRANGER)


async def test_a_refusal_writes_nothing() -> None:
    """403 and a mutated row would be the worst of both worlds."""
    world, playbook_id, version_id = await _seeded()
    commits_before = world.unit_of_work.commits

    with pytest.raises(ForbiddenError):
        await _calls(world, playbook_id, version_id)["delete"](STRANGER)

    assert world.unit_of_work.commits == commits_before
    assert world.playbooks.rows[str(playbook_id)].is_active


async def test_a_refused_tagging_writes_no_tags() -> None:
    world, playbook_id, version_id = await _seeded()

    with pytest.raises(ForbiddenError):
        await _calls(world, playbook_id, version_id)["set_tags"](STRANGER)

    assert world.tags.tags == {}


async def test_a_listing_shows_only_the_actor_s_own() -> None:
    """Scoped by query rather than by policy, deliberately: there is no deny branch here, and
    routing it through the policy would mean loading everyone's rows to discard most."""
    world, _, _ = await _seeded()

    page = await ListPlaybooks(world.playbooks, no_insights()).execute(
        STRANGER, 20, 0, PlaybookFilter()
    )

    assert page.items == ()
    assert page.total == 0
