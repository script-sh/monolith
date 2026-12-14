"""The workspace's record of who changed what (`POLICIES_SPEC.md` P11, P12)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Final

if TYPE_CHECKING:
    from datetime import datetime

    from src.app.domain.users.value_objects.user_id import UserId
    from src.app.domain.workspaces.value_objects import WorkspaceId

ACTIVITY_RETENTION: Final = timedelta(days=365)
MAX_ACTIVITY_PAGE: Final = 100


class Action(StrEnum):
    INVITATION_SENT = "invitation.sent"
    INVITATION_REVOKED = "invitation.revoked"
    MEMBER_JOINED = "member.joined"
    MEMBER_ROLE_CHANGED = "member.role_changed"
    MEMBER_REMOVED = "member.removed"
    MEMBER_LEFT = "member.left"
    WORKSPACE_RENAMED = "workspace.renamed"
    WORKSPACE_DELETED = "workspace.deleted"
    WORKSPACE_RESTORED = "workspace.restored"
    TEAM_ARCHIVED_BY_ORGANIZATION = "team.archived_by_organization"
    TEAM_MOVED_IN = "team.moved_in"
    TEAM_DETACHED = "team.detached"
    MACHINE_TOKEN_CREATED = "machine_token.created"
    MACHINE_TOKEN_REVOKED = "machine_token.revoked"
    MACHINE_TOKEN_ENROLMENT_CLOSED = "machine_token.enrolment_closed"
    IP_RULE_ADDED = "ip_rule.added"
    IP_RULE_REMOVED = "ip_rule.removed"
    POLICY_CHANGED = "policy.changed"
    VERSION_RELEASED = "version.released"
    VERSION_RELEASE_WITHDRAWN = "version.release_withdrawn"
    LINK_LIMITS_SET = "link_limits.set"
    VERSION_APPROVED = "version.approved"
    VERSION_REJECTED = "version.rejected"
    CHANNEL_CREATED = "channel.created"
    CHANNEL_REMOVED = "channel.removed"
    PLAYBOOK_MOVED_IN = "playbook.moved_in"
    PLAYBOOK_MOVED_OUT = "playbook.moved_out"
    JOBS_DISPATCHED = "jobs.dispatched"
    JOBS_CANCELLED = "jobs.cancelled"
    OPERATOR_CREATED = "operator.created"
    OPERATOR_CHANGED = "operator.changed"
    OPERATOR_PAUSED = "operator.paused"
    OPERATOR_RESUMED = "operator.resumed"
    OPERATOR_REVOKED = "operator.revoked"
    OPERATOR_KEY_CREATED = "operator_key.created"
    OPERATOR_KEY_REVOKED = "operator_key.revoked"
    OPERATORS_FROZEN = "operators.frozen"
    OPERATORS_UNFROZEN = "operators.unfrozen"
    CHANGE_REQUEST_APPROVED = "change_request.approved"
    CHANGE_REQUEST_REJECTED = "change_request.rejected"
    AI_PROVIDER_ADDED = "ai_provider.added"
    AI_PROVIDER_CHANGED = "ai_provider.changed"
    AI_PROVIDER_DISABLED = "ai_provider.disabled"
    AI_PROVIDER_ENABLED = "ai_provider.enabled"
    AI_PROVIDER_REMOVED = "ai_provider.removed"
    ALERT_RULE_CREATED = "alert_rule.created"
    ALERT_RULE_CHANGED = "alert_rule.changed"
    ALERT_RULE_REMOVED = "alert_rule.removed"
    ALERT_RULE_MUTED = "alert_rule.muted"
    AI_PROVIDER_TESTED = "ai_provider.tested"
    AI_CATALOG_REFRESH_REQUESTED = "ai_catalog.refresh_requested"
    AI_CHAT_MODEL_ADDED = "ai_chat_model.added"
    AI_CHAT_MODEL_CHANGED = "ai_chat_model.changed"
    AI_CHAT_MODEL_DEFAULT_SET = "ai_chat_model.default_set"
    AI_CHAT_MODEL_REMOVED = "ai_chat_model.removed"
    AI_ASSIGNMENT_SET = "ai_assignment.set"
    AI_ASSIGNMENT_REMOVED = "ai_assignment.removed"
    AI_BUDGET_SET = "ai_budget.set"
    AI_PERSON_LIMIT_SET = "ai_person_limit.set"
    ASSISTANT_CREATED = "assistant.created"
    ASSISTANT_OFF = "assistant.off"
    ASSISTANT_ON = "assistant.on"


@dataclass(frozen=True, slots=True)
class ActivityEntry:
    id: int
    action: str
    actor: str | None
    details: dict[str, Any]
    created_at: datetime


class ActivityLog(ABC):
    """Writes into the caller's transaction, never one of its own: an entry exists exactly when
    the change it records was committed (P11)."""

    @abstractmethod
    async def record(
        self,
        workspace_id: WorkspaceId,
        actor: UserId | None,
        action: Action,
        details: dict[str, Any],
        at: datetime,
    ) -> None: ...

    @abstractmethod
    async def page(
        self, workspace_id: WorkspaceId, limit: int, offset: int
    ) -> tuple[list[ActivityEntry], int]:
        """Newest first, with the total."""

    @abstractmethod
    async def delete_before(self, cutoff: datetime, limit: int) -> int: ...
