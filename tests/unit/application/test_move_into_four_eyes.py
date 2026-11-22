"""W4: a version moved into a four-eyes workspace waits for that workspace's admin, and what the
source decided - a release of the analysis gate - does not travel."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from src.app.application.playbooks.services.approval_requests import ApprovalRequests
from src.app.application.playbooks.use_cases.edit_playbook import MovePlaybook
from src.app.domain.playbooks.repositories.approval_repository import Approval, ApprovalState
from src.app.domain.workspaces.policy import WorkspacePolicy
from src.app.domain.workspaces.value_objects import Role, WorkspaceId
from tests._doubles import (
    InMemoryCompiledScripts,
    NoApprovalRows,
    NoChangeRequests,
    NoPolicy,
    principal,
)
from tests.unit.application.playbook_fakes import no_insights
from tests.unit.application.test_playbook_access import MEMBER, TEAM, _seeded
from tests.unit.application.workspace_fakes import (
    FakeMachineTokenRepository,
    NoVersionPolicy,
    RecordingActivityLog,
)

if TYPE_CHECKING:
    from src.app.domain.playbooks.entities.playbook_version import PlaybookVersion
    from src.app.domain.playbooks.value_objects.identifiers import PlaybookId, VersionId
    from src.app.domain.users.value_objects.user_id import UserId

ELSEWHERE = WorkspaceId(uuid.UUID("00000000-0000-4000-8000-000000000002"))


class FourEyesIn(NoPolicy):
    async def get(self, workspace_id: WorkspaceId) -> WorkspacePolicy:
        return WorkspacePolicy(four_eyes=workspace_id == ELSEWHERE)


class RecordingApprovals(ApprovalRequests):
    def __init__(self) -> None:
        self.requested: list[tuple[VersionId, WorkspaceId, UserId]] = []

    async def request(
        self,
        version: PlaybookVersion,
        *,
        workspace_id: WorkspaceId,
        title: str,
        by: UserId,
        at: datetime,
    ) -> None:
        self.requested.append((version.id, workspace_id, by))


class RejectedRow(NoApprovalRows):
    async def get(self, version_id: VersionId) -> Approval | None:
        return Approval(
            state=ApprovalState.REJECTED,
            requested_by=None,
            requested_by_name=None,
            requested_at=datetime(2026, 1, 1, tzinfo=UTC),
        )


class ReleasesWithdrawn(NoVersionPolicy):
    def __init__(self) -> None:
        self.cleared: list[PlaybookId] = []

    async def remove_releases_of(self, playbook_id: PlaybookId) -> None:
        self.cleared.append(playbook_id)


async def move(
    *, policies: NoPolicy, approvals: RecordingApprovals, rows: NoApprovalRows, releases: object
) -> tuple[PlaybookId, VersionId]:
    world, playbook_id, version_id = await _seeded()
    actor = principal(MEMBER, **{str(TEAM): Role.ADMIN, str(ELSEWHERE): Role.EDITOR})
    await MovePlaybook(
        world.playbooks,
        world.versions,
        InMemoryCompiledScripts(),
        no_insights(),
        FakeMachineTokenRepository(),
        world.unit_of_work,
        policies,
        releases,  # type: ignore[arg-type]
        RecordingActivityLog(),
        NoChangeRequests(),
        rows,
        approvals,
    ).execute(actor, playbook_id, ELSEWHERE)
    return playbook_id, version_id


async def test_the_current_version_waits_for_an_admin_of_the_workspace_it_moved_into() -> None:
    approvals = RecordingApprovals()

    _, version_id = await move(
        policies=FourEyesIn(),
        approvals=approvals,
        rows=NoApprovalRows(),
        releases=ReleasesWithdrawn(),
    )

    assert approvals.requested == [(version_id, ELSEWHERE, MEMBER)]


async def test_a_workspace_without_four_eyes_asks_nobody() -> None:
    approvals = RecordingApprovals()

    await move(
        policies=NoPolicy(),
        approvals=approvals,
        rows=NoApprovalRows(),
        releases=ReleasesWithdrawn(),
    )

    assert approvals.requested == []


async def test_a_rejection_in_the_source_is_not_washed_by_the_move() -> None:
    approvals = RecordingApprovals()

    await move(
        policies=FourEyesIn(), approvals=approvals, rows=RejectedRow(), releases=ReleasesWithdrawn()
    )

    assert approvals.requested == []


async def test_a_release_given_in_the_source_is_dropped_on_the_move() -> None:
    releases = ReleasesWithdrawn()

    playbook_id, _ = await move(
        policies=NoPolicy(),
        approvals=RecordingApprovals(),
        rows=NoApprovalRows(),
        releases=releases,
    )

    assert releases.cleared == [playbook_id]
