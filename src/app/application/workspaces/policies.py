"""A workspace's policy, its IP rules and its activity log (`POLICIES_SPEC.md`).

Reading the policy and the rules needs **view**, so every member knows what will be refused;
changing them, and reading the log, needs **manage**.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from src.app.application.change_requests.use_cases import wake_workspace_rollouts
from src.app.application.common.policies.access_policy import Permission, assert_can
from src.app.domain.playbooks.errors.playbook_errors import IpRuleLimitError, IpRuleNotFoundError
from src.app.domain.playbooks.value_objects.ip_rule import parse_cidr
from src.app.domain.workspaces.activity import MAX_ACTIVITY_PAGE, Action
from src.app.domain.workspaces.errors import FourEyesQuorumError
from src.app.domain.workspaces.policy import (
    MAX_WORKSPACE_IP_RULES,
    DenyRule,
    WorkspaceIpRule,
    WorkspacePolicy,
)
from src.app.domain.workspaces.value_objects import Role

if TYPE_CHECKING:
    from collections.abc import Sequence

    from src.app.application.common.policies.access_policy import Principal
    from src.app.application.common.ports.task_queue import TaskQueue
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.application.playbooks.services.approval_requests import ApprovalRequests
    from src.app.domain.change_requests.request import ChangeRequestRepository
    from src.app.domain.playbooks.value_objects.ip_rule import IpRuleMode
    from src.app.domain.workspaces.activity import ActivityEntry, ActivityLog
    from src.app.domain.workspaces.policy import WorkspacePolicyRepository
    from src.app.domain.workspaces.repositories import WorkspaceRepository
    from src.app.domain.workspaces.value_objects import WorkspaceId


@dataclass(frozen=True, slots=True)
class PolicyDTO:
    denylist: list[tuple[str, str]]
    analysis_gate: str
    four_eyes: bool


async def approvers_in(workspaces: WorkspaceRepository, workspace_id: WorkspaceId) -> int:
    """Members who may approve a version (FOUR_EYES_SPEC F1)."""
    return sum(
        1 for member in await workspaces.members(workspace_id) if member.role.at_least(Role.ADMIN)
    )


@dataclass(frozen=True, slots=True)
class WorkspaceIpRuleDTO:
    id: int
    mode: str
    cidr: str
    created_at: datetime


def _policy_dto(policy: WorkspacePolicy) -> PolicyDTO:
    return PolicyDTO(
        denylist=[(rule.kind.value, rule.value) for rule in policy.denylist],
        analysis_gate=policy.analysis_gate.value,
        four_eyes=policy.four_eyes,
    )


def _rule_dto(rule: WorkspaceIpRule) -> WorkspaceIpRuleDTO:
    assert rule.id is not None and rule.created_at is not None
    return WorkspaceIpRuleDTO(
        id=rule.id, mode=rule.mode.value, cidr=str(rule.network), created_at=rule.created_at
    )


class GetPolicy:
    def __init__(self, policies: WorkspacePolicyRepository) -> None:
        self._policies = policies

    async def execute(self, actor: Principal, workspace_id: WorkspaceId) -> PolicyDTO:
        assert_can(actor, workspace_id, Permission.VIEW)
        return _policy_dto(await self._policies.get(workspace_id))


class UpdatePolicy:
    """Replaces the whole policy: the page edits it as one form, and a partial update would
    have to define what an omitted denylist means."""

    def __init__(
        self,
        policies: WorkspacePolicyRepository,
        workspaces: WorkspaceRepository,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
        requests: ChangeRequestRepository,
        tasks: TaskQueue,
        approvals: ApprovalRequests,
    ) -> None:
        self._policies = policies
        self._workspaces = workspaces
        self._unit_of_work = unit_of_work
        self._activity = activity
        self._requests = requests
        self._tasks = tasks
        self._approvals = approvals

    async def execute(
        self,
        actor: Principal,
        workspace_id: WorkspaceId,
        denylist: Sequence[tuple[str, str]],
        analysis_gate: str,
        *,
        four_eyes: bool = False,
    ) -> PolicyDTO:
        assert_can(actor, workspace_id, Permission.MANAGE)
        policy = WorkspacePolicy.build(
            (DenyRule.parse(kind, value) for kind, value in denylist),
            analysis_gate,
            four_eyes=four_eyes,
        )
        if four_eyes and await approvers_in(self._workspaces, workspace_id) < 2:
            raise FourEyesQuorumError
        before = await self._policies.get(workspace_id)
        await self._policies.save(workspace_id, policy)
        now = datetime.now(UTC)
        await self._activity.record(
            workspace_id,
            actor.user_id,
            Action.POLICY_CHANGED,
            {
                "added": _rules(set(policy.denylist) - set(before.denylist)),
                "removed": _rules(set(before.denylist) - set(policy.denylist)),
                "analysis_gate": policy.analysis_gate.value,
                "four_eyes": policy.four_eyes,
            },
            now,
        )
        if before.four_eyes and not policy.four_eyes:
            await self._approvals.release(workspace_id=workspace_id, by=actor.user_id, at=now)
            await wake_workspace_rollouts(self._requests, self._tasks, workspace_id)
        await self._unit_of_work.commit()
        return _policy_dto(policy)


def _rules(rules: set[DenyRule]) -> list[dict[str, Any]]:
    return [
        {"kind": rule.kind.value, "value": rule.value}
        for rule in sorted(rules, key=lambda rule: (rule.kind.value, rule.value))
    ]


class ListWorkspaceIpRules:
    def __init__(self, policies: WorkspacePolicyRepository) -> None:
        self._policies = policies

    async def execute(
        self, actor: Principal, workspace_id: WorkspaceId
    ) -> list[WorkspaceIpRuleDTO]:
        assert_can(actor, workspace_id, Permission.VIEW)
        return [_rule_dto(rule) for rule in await self._policies.ip_rules(workspace_id)]


class AddWorkspaceIpRule:
    def __init__(
        self,
        policies: WorkspacePolicyRepository,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
    ) -> None:
        self._policies = policies
        self._unit_of_work = unit_of_work
        self._activity = activity

    async def execute(
        self, actor: Principal, workspace_id: WorkspaceId, *, mode: IpRuleMode, cidr: str
    ) -> WorkspaceIpRuleDTO:
        assert_can(actor, workspace_id, Permission.MANAGE)
        network = parse_cidr(cidr)
        if len(await self._policies.ip_rules(workspace_id)) >= MAX_WORKSPACE_IP_RULES:
            raise IpRuleLimitError(MAX_WORKSPACE_IP_RULES)
        added = await self._policies.add_ip_rule(
            WorkspaceIpRule(workspace_id=workspace_id, mode=mode, network=network)
        )
        await self._activity.record(
            workspace_id,
            actor.user_id,
            Action.IP_RULE_ADDED,
            {"mode": mode.value, "cidr": str(network)},
            datetime.now(UTC),
        )
        await self._unit_of_work.commit()
        return _rule_dto(added)


class RemoveWorkspaceIpRule:
    def __init__(
        self,
        policies: WorkspacePolicyRepository,
        unit_of_work: UnitOfWork,
        activity: ActivityLog,
    ) -> None:
        self._policies = policies
        self._unit_of_work = unit_of_work
        self._activity = activity

    async def execute(self, actor: Principal, workspace_id: WorkspaceId, rule_id: int) -> None:
        assert_can(actor, workspace_id, Permission.MANAGE)
        removed = await self._policies.remove_ip_rule(workspace_id, rule_id)
        if removed is None:
            raise IpRuleNotFoundError
        await self._activity.record(
            workspace_id,
            actor.user_id,
            Action.IP_RULE_REMOVED,
            {"mode": removed.mode.value, "cidr": str(removed.network)},
            datetime.now(UTC),
        )
        await self._unit_of_work.commit()


class ListActivity:
    def __init__(self, activity: ActivityLog) -> None:
        self._activity = activity

    async def execute(
        self, actor: Principal, workspace_id: WorkspaceId, *, limit: int, offset: int
    ) -> tuple[list[ActivityEntry], int]:
        assert_can(actor, workspace_id, Permission.MANAGE)
        return await self._activity.page(workspace_id, min(limit, MAX_ACTIVITY_PAGE), offset)
