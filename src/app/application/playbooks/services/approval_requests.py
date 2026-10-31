"""Asking for a second admin's approval (`FOUR_EYES_SPEC.md` F3), and telling the admins
(`NOTIFICATIONS_SPEC.md` N2)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

from src.app.domain.workspaces.notifications import NotificationEvent

if TYPE_CHECKING:
    from datetime import datetime

    from src.app.application.workspaces.notifications import Notifier
    from src.app.domain.playbooks.entities.playbook_version import PlaybookVersion
    from src.app.domain.playbooks.repositories.approval_repository import ApprovalRepository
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


class RequestApproval(ApprovalRequests):
    def __init__(self, approvals: ApprovalRepository, notifier: Notifier) -> None:
        self._approvals = approvals
        self._notifier = notifier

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
