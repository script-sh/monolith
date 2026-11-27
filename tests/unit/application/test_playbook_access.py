"""Every single-resource use case must route its access decision through the one policy, with
the permission WORKSPACES_SPEC K6 gives it.

Parametrised on purpose: a use case added later that forgets the check, or asks for the wrong
permission, fails here rather than shipping a hole nobody looks for.
"""

from __future__ import annotations

import uuid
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
    MovePlaybook,
    RenamePlaybook,
    SetPlaybookAccess,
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
from src.app.domain.playbooks.value_objects.os_target import Visibility
from src.app.domain.steps.payloads.modules import PackagePayload
from src.app.domain.users.value_objects.user_id import UserId
from src.app.domain.workspaces.value_objects import Role, WorkspaceId
from tests._doubles import (
    InMemoryCompiledScripts,
    NoApprovalRows,
    NoApprovals,
    NoChangeRequests,
    NoPolicy,
    RecordingTasks,
    personal_workspace,
    principal,
    stub_gate,
)
from tests.unit.application.playbook_fakes import (
    FakePlaybookRepository,
    FakeStepRepository,
    FakeTagRepository,
    FakeUnitOfWork,
    FakeVersionRepository,
    InMemoryListings,
    no_insights,
)
from tests.unit.application.workspace_fakes import (
    FakeMachineTokenRepository,
    NoVersionPolicy,
    RecordingActivityLog,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from src.app.application.common.policies.access_policy import Principal
    from src.app.application.playbooks.services.insights import PlaybookInsights

type SummaryDeps = tuple[
    FakePlaybookRepository,
    FakeVersionRepository,
    InMemoryCompiledScripts,
    "PlaybookInsights",
    FakeUnitOfWork,
]

OWNER = UserId(1)
MEMBER = UserId(2)
STRANGER = UserId(3)
TEAM = WorkspaceId(uuid.UUID("00000000-0000-4000-8000-000000000001"))


def _in_team(user: UserId, role: Role) -> Principal:
    return principal(user, **{str(TEAM): role})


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
        world.playbooks,
        world.steps,
        InMemoryCompiledScripts(),
        stub_gate(),
        world.unit_of_work,
        NoPolicy(),
        NoApprovals(),
        RecordingTasks(),
    ).execute(
        _in_team(OWNER, Role.OWNER),
        NewPlaybookCommand(
            title="Nginx",
            targets=("ubuntu",),
            steps=[NewStepCommand(payload=PackagePayload(module="package", name="nginx"))],
            workspace_id=TEAM,
        ),
    )
    return world, PlaybookId(created.summary.id), VersionId(created.current_version.id)


def _summary(world: _World) -> SummaryDeps:
    return (
        world.playbooks,
        world.versions,
        InMemoryCompiledScripts(),
        no_insights(),
        world.unit_of_work,
    )


def _calls(
    world: _World, playbook_id: PlaybookId, version_id: VersionId
) -> dict[str, Callable[[Principal], Awaitable[Any]]]:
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
        "set_access": lambda actor: SetPlaybookAccess(
            world.playbooks,
            world.versions,
            InMemoryCompiledScripts(),
            no_insights(),
            InMemoryListings(),
            world.unit_of_work,
        ).execute(actor, playbook_id, visibility=Visibility.PRIVATE, latest_link_enabled=None),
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
            NoPolicy(),
            NoApprovals(),
            RecordingTasks(),
        ).execute(
            actor,
            playbook_id,
            NewVersionCommand(
                steps=[NewStepCommand(payload=PackagePayload(module="package", name="curl"))]
            ),
        ),
        "delete": lambda actor: DeletePlaybook(
            world.playbooks, NoChangeRequests(), world.unit_of_work
        ).execute(actor, playbook_id, "Nginx"),
        "move_out": lambda actor: MovePlaybook(
            world.playbooks,
            world.versions,
            InMemoryCompiledScripts(),
            no_insights(),
            FakeMachineTokenRepository(),
            world.unit_of_work,
            NoPolicy(),
            NoVersionPolicy(),
            RecordingActivityLog(),
            NoChangeRequests(),
            NoApprovalRows(),
            NoApprovals(),
            InMemoryListings(),
        ).execute(actor, playbook_id, actor.personal_workspace_id),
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


LEAST_ROLE = {
    "get": Role.VIEWER,
    "list_versions": Role.VIEWER,
    "get_version": Role.VIEWER,
    "get_script": Role.VIEWER,
    "rename": Role.EDITOR,
    "set_tags": Role.EDITOR,
    "mint": Role.EDITOR,
    "set_access": Role.ADMIN,
    "delete": Role.ADMIN,
    "move_out": Role.ADMIN,
}


@pytest.mark.parametrize("use_case", sorted(LEAST_ROLE))
async def test_a_stranger_is_refused(use_case: str) -> None:
    world, playbook_id, version_id = await _seeded()

    with pytest.raises(ForbiddenError):
        await _calls(world, playbook_id, version_id)[use_case](principal(STRANGER))


ROLES = list(Role)
BOUNDARY = [
    pytest.param(use_case, role, id=f"{use_case}-{role}")
    for use_case, least in sorted(LEAST_ROLE.items())
    for role in ROLES[max(ROLES.index(least) - 1, 0) : ROLES.index(least) + 1]
]


@pytest.mark.parametrize(("use_case", "role"), BOUNDARY)
async def test_each_use_case_asks_for_its_own_permission(use_case: str, role: Role) -> None:
    """Below the least role: refused. At or above it: the policy lets it through, whatever the
    use case then does - the get_script stub has nothing compiled, which is not a refusal."""
    world, playbook_id, version_id = await _seeded()
    call = _calls(world, playbook_id, version_id)[use_case]

    if role.at_least(LEAST_ROLE[use_case]):
        try:
            await call(_in_team(MEMBER, role))
        except ForbiddenError:
            pytest.fail(f"{role} was refused {use_case}")
        except Exception:
            pass
    else:
        with pytest.raises(ForbiddenError):
            await call(_in_team(MEMBER, role))


async def test_moving_in_needs_edit_in_the_target() -> None:
    """Admin where it is, but only a viewer where it would go: refused, and nothing moved."""
    world, playbook_id, _ = await _seeded()
    elsewhere = WorkspaceId(uuid.uuid4())
    actor = principal(MEMBER, **{str(TEAM): Role.ADMIN, str(elsewhere): Role.VIEWER})

    with pytest.raises(ForbiddenError):
        await MovePlaybook(
            world.playbooks,
            world.versions,
            InMemoryCompiledScripts(),
            no_insights(),
            FakeMachineTokenRepository(),
            world.unit_of_work,
            NoPolicy(),
            NoVersionPolicy(),
            RecordingActivityLog(),
            NoChangeRequests(),
            NoApprovalRows(),
            NoApprovals(),
            InMemoryListings(),
        ).execute(actor, playbook_id, elsewhere)

    assert world.playbooks.rows[str(playbook_id)].workspace_id == TEAM
    assert world.unit_of_work.commits == 1


async def test_a_refusal_writes_nothing() -> None:
    """403 and a mutated row would be the worst of both worlds."""
    world, playbook_id, version_id = await _seeded()
    commits_before = world.unit_of_work.commits

    with pytest.raises(ForbiddenError):
        await _calls(world, playbook_id, version_id)["delete"](_in_team(MEMBER, Role.EDITOR))

    assert world.unit_of_work.commits == commits_before
    assert world.playbooks.rows[str(playbook_id)].is_active


async def test_a_refused_tagging_writes_no_tags() -> None:
    world, playbook_id, version_id = await _seeded()

    with pytest.raises(ForbiddenError):
        await _calls(world, playbook_id, version_id)["set_tags"](_in_team(MEMBER, Role.VIEWER))

    assert world.tags.tags == {}


async def test_a_listing_is_one_workspace() -> None:
    """The caller's personal workspace by default, which holds nothing of the team's; asking for
    the team without belonging to it is refused rather than answered empty."""
    world, _, _ = await _seeded()
    listing = ListPlaybooks(world.playbooks, no_insights())

    page = await listing.execute(principal(STRANGER), 20, 0, PlaybookFilter())
    assert page.total == 0
    with pytest.raises(ForbiddenError):
        await listing.execute(principal(STRANGER), 20, 0, PlaybookFilter(), TEAM)

    team = await listing.execute(_in_team(MEMBER, Role.VIEWER), 20, 0, PlaybookFilter(), TEAM)
    assert team.total == 1


async def test_creating_without_a_workspace_lands_in_the_personal_one() -> None:
    world = _World()
    created = await CreatePlaybook(
        world.playbooks,
        world.steps,
        InMemoryCompiledScripts(),
        stub_gate(),
        world.unit_of_work,
        NoPolicy(),
        NoApprovals(),
        RecordingTasks(),
    ).execute(
        principal(OWNER),
        NewPlaybookCommand(
            title="Mine",
            targets=("ubuntu",),
            steps=[NewStepCommand(payload=PackagePayload(module="package", name="nginx"))],
        ),
    )
    assert created.summary.workspace_id == personal_workspace(OWNER).value
