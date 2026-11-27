"""Asking for a second admin's approval (`FOUR_EYES_SPEC.md` F3), and telling the admins
(`NOTIFICATIONS_SPEC.md` N2) - or, when none is needed, signing the version that is servable now
(`SIGNED_SCRIPTS_SPEC.md` S11)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

from src.app.domain.playbooks.repositories.approval_repository import FOUR_EYES_OFF
from src.app.domain.workspaces.notifications import NotificationEvent

if TYPE_CHECKING:
    from datetime import datetime

    from src.app.application.playbooks.services.version_signing import VersionSigning
    from src.app.application.workspaces.notifications import Notifier
    from src.app.domain.playbooks.entities.playbook_version import PlaybookVersion
    from src.app.domain.playbooks.repositories.approval_repository import ApprovalRepository
    from src.app.domain.playbooks.value_objects.identifiers import PlaybookId, VersionId
    from src.app.domain.users.value_objects.user_id import UserId
    from src.app.domain.workspaces.value_objects import WorkspaceId


class ApprovalRequests(ABC):
    @abstractmethod
    async def request(
        self,
        version: PlaybookVersion,
        *,
        workspace_id: WorkspaceId,
        title: str,
        by: UserId,
        at: datetime,
    ) -> None: ...

    @abstractmethod
    async def not_needed(self, version: PlaybookVersion) -> None:
        """Published with no approval row: servable at once, so signed now."""

    @abstractmethod
    async def release(
        self,
        *,
        workspace_id: WorkspaceId | None = None,
        playbook_id: PlaybookId | None = None,
        by: UserId | None,
        at: datetime,
    ) -> list[VersionId]:
        """Four-eyes no longer governs these versions (switched off, or the playbook moved into
        a workspace without it): every pending row is approved by `by` with one conditional
        update, and only the rows that update changed are signed."""


class RequestApproval(ApprovalRequests):
    def __init__(
        self, approvals: ApprovalRepository, notifier: Notifier, signing: VersionSigning
    ) -> None:
        self._approvals = approvals
        self._notifier = notifier
        self._signing = signing

    async def not_needed(self, version: PlaybookVersion) -> None:
        await self._signing.sign(version.id)

    async def release(
        self,
        *,
        workspace_id: WorkspaceId | None = None,
        playbook_id: PlaybookId | None = None,
        by: UserId | None,
        at: datetime,
    ) -> list[VersionId]:
        approved = await self._approvals.approve_pending(
            workspace_id=workspace_id, playbook_id=playbook_id, by=by, at=at, reason=FOUR_EYES_OFF
        )
        await self._signing.sign_all(approved)
        return approved

    async def request(
        self,
        version: PlaybookVersion,
        *,
        workspace_id: WorkspaceId,
        title: str,
        by: UserId,
        at: datetime,
    ) -> None:
        await self._approvals.request(version.id, by, at)
        await self._notifier.emit(
            workspace_id,
            NotificationEvent.VERSION_AWAITING_APPROVAL,
            {
                "playbook_id": str(version.playbook_id.value),
                "title": title,
                "version_id": str(version.id.value),
                "version_number": version.version_number,
                "requested_by_id": by.value,
            },
        )
