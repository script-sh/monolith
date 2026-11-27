"""Approving and rejecting versions under four-eyes (`FOUR_EYES_SPEC.md` F4, F8, F9)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final

from src.app.application.change_requests.use_cases import wake_rollouts
from src.app.application.common.policies.access_policy import Permission, allows, assert_can
from src.app.domain.playbooks.errors.playbook_errors import VersionNotFoundError
from src.app.domain.playbooks.repositories.approval_repository import (
    ApprovalState,
    NotPendingError,
    OwnVersionError,
)
from src.app.domain.playbooks.repositories.signature_repository import VersionSignedError
from src.app.domain.workspaces.activity import Action

if TYPE_CHECKING:
    from src.app.application.common.policies.access_policy import Principal
    from src.app.application.common.ports.task_queue import TaskQueue
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.application.playbooks.services.version_signing import VersionSigning
    from src.app.domain.change_requests.request import ChangeRequestRepository
    from src.app.domain.playbooks.entities.playbook import Playbook
    from src.app.domain.playbooks.repositories.approval_repository import (
        ApprovalRepository,
        PendingVersion,
    )
    from src.app.domain.playbooks.repositories.playbook_repository import PlaybookRepository
    from src.app.domain.playbooks.repositories.signature_repository import (
        VersionSignatureRepository,
    )
    from src.app.domain.playbooks.repositories.version_repository import VersionRepository
    from src.app.domain.playbooks.value_objects.identifiers import VersionId
    from src.app.domain.workspaces.activity import ActivityLog
    from src.app.domain.workspaces.value_objects import WorkspaceId

MAX_REASON_LENGTH: Final = 500


@dataclass(frozen=True, slots=True)
class ApprovalDTO:
    state: str
    requested_by: str | None
    requested_at: datetime | None
    decided_by: str | None
    decided_at: datetime | None
    reason: str | None
    can_decide: bool
    signed: bool


async def _playbook_of(
    versions: VersionRepository, actor: Principal, version_id: VersionId, permission: Permission
) -> Playbook:
    found = await versions.get_with_playbook(version_id)
    if found is None:
        raise VersionNotFoundError
    _, playbook = found
    assert_can(actor, playbook.workspace_id, permission)
    return playbook


class GetApproval:
    def __init__(
        self,
        versions: VersionRepository,
        approvals: ApprovalRepository,
        signatures: VersionSignatureRepository,
    ) -> None:
        self._versions = versions
        self._approvals = approvals
        self._signatures = signatures

    async def execute(self, actor: Principal, version_id: VersionId) -> ApprovalDTO:
        """`signed` is what makes a reject `409 version_signed`, so a client can leave Reject out
        instead of learning it from the refusal."""
        playbook = await _playbook_of(self._versions, actor, version_id, Permission.VIEW)
        approval = await self._approvals.get(version_id)
        signed = await self._signatures.get(version_id) is not None
        if approval is None:
            return ApprovalDTO(
                state=ApprovalState.APPROVED.value,
                requested_by=None,
                requested_at=None,
                decided_by=None,
                decided_at=None,
                reason=None,
                can_decide=False,
                signed=signed,
            )
        return ApprovalDTO(
            state=approval.state.value,
            requested_by=approval.requested_by_name,
            requested_at=approval.requested_at,
            decided_by=approval.decided_by_name,
            decided_at=approval.decided_at,
            reason=approval.reason,
            can_decide=approval.state is ApprovalState.PENDING
            and allows(actor.role_in(playbook.workspace_id), Permission.MANAGE)
            and approval.requested_by != actor.user_id,
            signed=signed,
        )


class DecideApproval:
    def __init__(
        self,
        versions: VersionRepository,
        approvals: ApprovalRepository,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
        requests: ChangeRequestRepository,
        tasks: TaskQueue,
        playbooks: PlaybookRepository,
        signatures: VersionSignatureRepository,
        signing: VersionSigning,
    ) -> None:
        self._versions = versions
        self._approvals = approvals
        self._unit_of_work = unit_of_work
        self._activity = activity
        self._requests = requests
        self._tasks = tasks
        self._playbooks = playbooks
        self._signatures = signatures
        self._signing = signing

    async def execute(
        self, actor: Principal, version_id: VersionId, *, approve: bool, reason: str | None
    ) -> None:
        """The playbook lock first, as on every write path, so a reject cannot interleave with a
        move that approves and signs the same version; then the signature check."""
        found = await _playbook_of(self._versions, actor, version_id, Permission.MANAGE)
        playbook = await self._playbooks.lock(found.id)
        if playbook is None:
            raise VersionNotFoundError
        assert_can(actor, playbook.workspace_id, Permission.MANAGE)
        if not approve and await self._signatures.get(version_id) is not None:
            raise VersionSignedError
        approval = await self._approvals.get(version_id)
        if approval is None or approval.state is not ApprovalState.PENDING:
            raise NotPendingError
        if approval.requested_by == actor.user_id:
            raise OwnVersionError
        note = None if reason is None else reason.strip()[:MAX_REASON_LENGTH] or None
        now = datetime.now(UTC)
        state = ApprovalState.APPROVED if approve else ApprovalState.REJECTED
        if not await self._approvals.decide(version_id, state, actor.user_id, now, note):
            raise NotPendingError
        if approve:
            await self._signing.sign(version_id)
        await self._activity.record(
            playbook.workspace_id,
            actor.user_id,
            Action.VERSION_APPROVED if approve else Action.VERSION_REJECTED,
            {
                "version_id": str(version_id.value),
                "playbook_id": str(playbook.id.value),
                "title": playbook.title.value,
                "reason": note,
            },
            now,
        )
        await wake_rollouts(self._requests, self._tasks, version_id.value)
        await self._unit_of_work.commit()


class ListPendingApprovals:
    def __init__(self, approvals: ApprovalRepository) -> None:
        self._approvals = approvals

    async def execute(self, actor: Principal, workspace_id: WorkspaceId) -> list[PendingVersion]:
        assert_can(actor, workspace_id, Permission.MANAGE)
        return await self._approvals.pending_in(workspace_id)
