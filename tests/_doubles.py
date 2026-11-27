"""Test doubles for the publish gate.

The gate itself is **not** faked: these tests run the real one with a checker that finds
nothing, so the allowlist, the context rules and the compiler all still apply to every version
a test publishes. Only the subprocess is replaced, because spawning shellcheck for each of
several hundred tests buys nothing that `tests/integration/test_shellcheck_gate.py` does not
already prove.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from src.app.application.common.policies.access_policy import Principal
from src.app.application.common.ports.script_checker import ScriptChecker, ScriptFinding
from src.app.application.common.ports.task_queue import TaskQueue
from src.app.application.playbooks.services.approval_requests import ApprovalRequests
from src.app.application.playbooks.services.gate import PublishGate
from src.app.domain.change_requests.request import ChangeRequestRepository
from src.app.domain.playbooks.repositories.approval_repository import ApprovalRepository
from src.app.domain.playbooks.repositories.compiled_script_repository import (
    CompiledScriptRepository,
)
from src.app.domain.workspaces.policy import (
    WorkspaceIpRule,
    WorkspacePolicy,
    WorkspacePolicyRepository,
)
from src.app.domain.workspaces.value_objects import Role, WorkspaceId

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from datetime import datetime
    from typing import Any

    from src.app.application.common.ports.task_queue import Task
    from src.app.domain.change_requests.request import (
        ChangeRequest,
        NewChangeRequest,
        RequestKind,
        RequestState,
        RolloutState,
    )
    from src.app.domain.playbooks.entities.compiled_script import CompiledScript
    from src.app.domain.playbooks.entities.playbook_version import PlaybookVersion
    from src.app.domain.playbooks.repositories.approval_repository import (
        Approval,
        ApprovalState,
        PendingVersion,
    )
    from src.app.domain.playbooks.value_objects.identifiers import PlaybookId, VersionId
    from src.app.domain.users.value_objects.user_id import UserId


class StubScriptChecker(ScriptChecker):
    async def check(self, fragments: Mapping[str, str]) -> Sequence[ScriptFinding]:
        return []

    async def version(self) -> str:
        return "0.0.0-stub"


def stub_gate() -> PublishGate:
    return PublishGate(StubScriptChecker())


class InMemoryCompiledScripts(CompiledScriptRepository):
    def __init__(self) -> None:
        self.rows: dict[VersionId, CompiledScript] = {}

    async def add(self, compiled: CompiledScript) -> None:
        self.rows[compiled.version_id] = compiled

    async def get(self, version_id: VersionId) -> CompiledScript | None:
        return self.rows.get(version_id)

    async def exists_for(self, version_ids: list[VersionId]) -> set[VersionId]:
        return {v for v in version_ids if v in self.rows}


def personal_workspace(user: UserId) -> WorkspaceId:
    """Deterministic, so a test can name a user's personal workspace without a repository, and
    a row inserted by hand can carry the same id."""
    return WorkspaceId(uuid.uuid5(uuid.NAMESPACE_OID, f"personal:{user.value}"))


def principal(user: UserId, **elsewhere: Role) -> Principal:
    """The user as owner of their personal workspace, plus any role in a workspace named by
    `str(WorkspaceId)`."""
    roles = {personal_workspace(user): Role.OWNER}
    roles.update({WorkspaceId(uuid.UUID(key)): role for key, role in elsewhere.items()})
    return Principal(user_id=user, personal_workspace_id=personal_workspace(user), roles=roles)


class NoPolicy(WorkspacePolicyRepository):
    """A workspace that has never set a policy: what every test that is not about policies
    runs under."""

    async def get(self, workspace_id: WorkspaceId) -> WorkspacePolicy:
        return WorkspacePolicy()

    async def save(self, workspace_id: WorkspaceId, policy: WorkspacePolicy) -> None:
        raise AssertionError("NoPolicy is read-only")

    async def ip_rules(self, workspace_id: WorkspaceId) -> list[WorkspaceIpRule]:
        return []

    async def add_ip_rule(self, rule: WorkspaceIpRule) -> WorkspaceIpRule:
        raise AssertionError("NoPolicy is read-only")

    async def remove_ip_rule(
        self, workspace_id: WorkspaceId, rule_id: int
    ) -> WorkspaceIpRule | None:
        return None


class NoApprovalRows(ApprovalRepository):
    """No version has an approval row, and nothing may ask for one."""

    async def get(self, version_id: VersionId) -> Approval | None:
        return None

    async def request(self, version_id: VersionId, by: UserId, at: datetime) -> None:
        raise AssertionError("four-eyes is off under NoPolicy")

    async def decide(
        self,
        version_id: VersionId,
        state: ApprovalState,
        by: UserId,
        at: datetime,
        reason: str | None,
    ) -> bool:
        raise AssertionError("four-eyes is off under NoPolicy")

    async def latest_servable(
        self, playbook_id: PlaybookId, *, four_eyes: bool
    ) -> VersionId | None:
        return None

    async def pending_in(self, workspace_id: WorkspaceId) -> list[PendingVersion]:
        return []

    async def approve_pending(
        self,
        *,
        workspace_id: WorkspaceId | None = None,
        playbook_id: PlaybookId | None = None,
        by: UserId | None,
        at: datetime,
        reason: str,
    ) -> list[VersionId]:
        return []

    async def waiting_without_four_eyes(self) -> list[WorkspaceId]:
        return []


class NoApprovals(ApprovalRequests):
    """Nothing is ever asked to wait: what every test not about four-eyes runs under."""

    async def request(
        self,
        version: PlaybookVersion,
        *,
        workspace_id: WorkspaceId,
        title: str,
        by: UserId,
        at: datetime,
    ) -> None:
        raise AssertionError("four-eyes is off under NoPolicy")

    async def not_needed(self, version: PlaybookVersion) -> None:
        return None

    async def release(
        self,
        *,
        workspace_id: WorkspaceId | None = None,
        playbook_id: PlaybookId | None = None,
        by: UserId | None,
        at: datetime,
    ) -> list[VersionId]:
        return []


class RecordingTasks(TaskQueue):
    def __init__(self) -> None:
        self.enqueued: list[tuple[Task, str | None]] = []

    async def enqueue(
        self,
        task: Task,
        *,
        dedupe_key: str | None = None,
        run_at: datetime | None = None,
        workspace_id: WorkspaceId | None = None,
    ) -> None:
        self.enqueued.append((task, dedupe_key))


class NoChangeRequests(ChangeRequestRepository):
    def __init__(self) -> None:
        self.withdrawn: list[dict[str, uuid.UUID | None]] = []

    async def add(self, request: NewChangeRequest) -> None:
        raise AssertionError("no change requests here")

    async def get(self, request_id: uuid.UUID) -> ChangeRequest | None:
        return None

    async def page(
        self,
        workspace_id: WorkspaceId,
        *,
        operator_id: uuid.UUID | None,
        state: RequestState | None,
        limit: int,
        offset: int,
        requested_for_user_id: int | None = None,
        hidden_from_user_id: int | None = None,
    ) -> tuple[list[ChangeRequest], int]:
        return [], 0

    async def count_pending(
        self, operator_id: uuid.UUID, *, requested_for_user_id: int | None = None
    ) -> int:
        return 0

    async def move(
        self,
        request_id: uuid.UUID,
        to: RequestState,
        *,
        operator_id: uuid.UUID | None = None,
        playbook_id: uuid.UUID | None = None,
        superseded_by: uuid.UUID | None = None,
        kind: RequestKind | None = None,
    ) -> bool:
        return False

    async def decide(
        self,
        request_id: uuid.UUID,
        to: RequestState,
        *,
        by: int,
        reason: str | None,
        at: datetime,
        version_id: uuid.UUID | None,
        rollout_state: RolloutState,
        playbook_id: uuid.UUID | None = None,
    ) -> bool:
        return False

    async def settle_rollout(
        self,
        request_id: uuid.UUID,
        to: RolloutState,
        *,
        reason: str | None,
        dispatch_id: uuid.UUID | None = None,
        skipped: Sequence[dict[str, str]] = (),
    ) -> bool:
        return False

    async def waiting_for(self, version_id: uuid.UUID) -> list[uuid.UUID]:
        return []

    async def waiting_overdue(self) -> list[uuid.UUID]:
        return []

    async def waiting_in(self, workspace_id: WorkspaceId) -> list[uuid.UUID]:
        return []

    async def withdraw_pending(
        self, *, operator_id: uuid.UUID | None = None, playbook_id: uuid.UUID | None = None
    ) -> int:
        self.withdrawn.append({"operator_id": operator_id, "playbook_id": playbook_id})
        return 0

    async def cancel_waiting(
        self,
        *,
        workspace_id: WorkspaceId | None = None,
        operator_id: uuid.UUID | None = None,
        reason: str,
    ) -> int:
        return 0

    async def jobs_of(self, request_id: uuid.UUID) -> list[dict[str, Any]]:
        return []
