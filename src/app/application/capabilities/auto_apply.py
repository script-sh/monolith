from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Annotated, Any, ClassVar
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import Field

from src.app.application.capabilities.base import Capability, CapabilityModel
from src.app.application.common.policies.access_policy import (
    Permission,
    ScopedMachine,
    allows,
    assert_operator_can,
)
from src.app.application.common.policies.operator_standing import standing
from src.app.application.common.ports.task_queue import PermanentTaskError, Task
from src.app.application.common.tasks import Registration, TaskPolicy
from src.app.application.machine_jobs.use_cases import Target
from src.app.core.errors.base import AppError
from src.app.domain.assistant.access_mode import AccessMode
from src.app.domain.machine_jobs.job import JobKind, JobQuery, Requester
from src.app.domain.operators.errors import OperatorRefusedError
from src.app.domain.operators.operator import KeyHolder, OperatorKind, OperatorState, RiskClass
from src.app.domain.playbooks.repositories.approval_repository import ApprovalState
from src.app.domain.playbooks.value_objects.identifiers import VersionId
from src.app.domain.steps.payloads.context import StepContext
from src.app.domain.users.value_objects.user_id import UserId
from src.app.domain.workspaces.activity import Action
from src.app.domain.workspaces.value_objects import WorkspaceId

if TYPE_CHECKING:
    from collections.abc import Mapping

    from src.app.application.common.policies.access_policy import OperatorPrincipal
    from src.app.application.common.ports.assistant_sessions import AssistantSessions
    from src.app.application.common.ports.task_queue import TaskQueue
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.application.machine_jobs.use_cases import DispatchJobs
    from src.app.application.playbooks.services.version_holds import VersionHolds
    from src.app.domain.assistant.auto_rule import AutoRule
    from src.app.domain.machine_jobs.job import JobRepository
    from src.app.domain.operators.operator import OperatorRepository
    from src.app.domain.playbooks.entities.playbook import Playbook
    from src.app.domain.playbooks.entities.playbook_version import PlaybookVersion
    from src.app.domain.playbooks.repositories.approval_repository import ApprovalRepository
    from src.app.domain.playbooks.repositories.signature_repository import (
        VersionSignatureRepository,
    )
    from src.app.domain.playbooks.repositories.version_repository import VersionRepository
    from src.app.domain.steps.repositories.step_repository import StepRepository
    from src.app.domain.workspaces.activity import ActivityLog
    from src.app.domain.workspaces.repositories import WorkspaceRepository


STAGING = {"env": "staging"}
MAX_TASK_AGE = timedelta(minutes=5)


def ineligible(message: str) -> OperatorRefusedError:
    return OperatorRefusedError("auto_not_allowed", message)


class AutoApplyInput(CapabilityModel):
    rule_id: str
    version_id: UUID
    machine_ids: Annotated[frozenset[UUID], Field(min_length=1, max_length=5)]


class AutoApplyTask(Task):
    kind: ClassVar[str] = "assistant.auto_apply"

    request: AutoApplyInput
    session_id: UUID
    operator_id: UUID
    key_id: UUID
    user_id: int
    message_seq: int
    workspace_id: UUID
    dispatch_id: UUID
    queued_at: datetime


class AutoRulesOutput(CapabilityModel):
    rules: list[AutoApplyInput]


class AutoAccepted(CapabilityModel):
    dispatch_id: UUID
    status: str


@dataclass(frozen=True, slots=True)
class AuthorizedApply:
    version: PlaybookVersion
    playbook: Playbook
    selector: Mapping[str, str]


class AutoApplyRules:
    def __init__(
        self,
        rules: tuple[AutoRule, ...],
        versions: VersionRepository,
        approvals: ApprovalRepository,
        signatures: VersionSignatureRepository,
        holds: VersionHolds,
        steps: StepRepository,
        jobs: JobRepository,
        dispatch: DispatchJobs,
    ) -> None:
        self.rules = rules
        self._versions = versions
        self._approvals = approvals
        self._signatures = signatures
        self._holds = holds
        self._steps = steps
        self._jobs = jobs
        self._dispatch = dispatch

    async def authorize(
        self,
        workspace_id: WorkspaceId,
        request: AutoApplyInput,
        caller: OperatorPrincipal,
    ) -> AuthorizedApply:
        rule = next(
            (
                rule
                for rule in self.rules
                if rule.id == request.rule_id and rule.workspace_id == workspace_id.value
            ),
            None,
        )
        if (
            rule is None
            or rule.version_id != request.version_id
            or rule.machine_ids != request.machine_ids
        ):
            raise ineligible("The version and machine list do not match an Auto rule.")
        found = await self._versions.for_pull(VersionId(request.version_id))
        if found is None or found[1].workspace_id != workspace_id:
            raise ineligible("The approved version is unavailable in this workspace.")
        version, playbook = found
        if version.revoked_at is not None:
            raise ineligible("The version has been revoked.")
        approval = await self._approvals.get(version.id)
        if approval is None or approval.state is not ApprovalState.APPROVED:
            raise ineligible(
                "Auto requires an explicitly approved version. Open a proposal instead."
            )
        if await self._signatures.get(version.id) is None:
            raise ineligible("Auto requires a signed version.")
        if await self._holds.hold_for(version.id, workspace_id) is not None:
            raise ineligible("A workspace policy currently holds this version.")
        await self._check_steps(version)
        candidates = await self._jobs.candidates(
            workspace_id, selector=None, machine_ids=request.machine_ids
        )
        if {candidate.machine_id for candidate in candidates} != request.machine_ids or any(
            candidate.labels.get("env") != "staging" for candidate in candidates
        ):
            raise ineligible("Every machine in the rule must still be in staging.")
        assert_operator_can(
            caller,
            workspace_id=workspace_id,
            playbook_id=playbook.id.value,
            machines=[ScopedMachine(workspace_id, machine.labels) for machine in candidates],
        )
        await self._dispatch.check_runnable(version, playbook, JobKind.APPLY)
        return AuthorizedApply(version, playbook, caller.selector or {})

    async def _check_steps(self, version: PlaybookVersion) -> None:
        empty = StepContext()
        if version.context != empty or any(item.context != empty for item in version.steps):
            raise ineligible("Auto does not apply versions with custom execution context.")
        hashes = [item.step_hash for item in version.steps]
        steps = await self._steps.get_many(hashes)
        if len(steps) != len(set(hashes)):
            raise ineligible("The version's steps are unavailable.")
        for step in steps.values():
            if step.module.value == "assert":
                continue
            if step.module.value == "package" and step.payload.get("state", "present") == "present":
                continue
            if (
                step.module.value == "service"
                and step.payload.get("state") != "stopped"
                and step.payload.get("enabled") is not False
            ):
                continue
            raise ineligible(
                "Auto permits only assertions, package installation and service startup."
            )


class ListAutoRules(Capability[CapabilityModel, AutoRulesOutput]):
    name = "list_auto_rules"
    summary = (
        "List workspace Auto rules for already approved versions and exact staging machine IDs."
    )
    risk = RiskClass.READ
    auto_only: ClassVar[bool] = True
    input_model = CapabilityModel
    output_model = AutoRulesOutput

    def __init__(self, rules: AutoApplyRules) -> None:
        self._rules = rules

    async def __call__(
        self, caller: OperatorPrincipal, request: CapabilityModel
    ) -> AutoRulesOutput:
        eligible = []
        for rule in self._rules.rules:
            if rule.workspace_id != caller.workspace_id.value:
                continue
            candidate = AutoApplyInput(
                rule_id=rule.id, version_id=rule.version_id, machine_ids=rule.machine_ids
            )
            try:
                await self._rules.authorize(caller.workspace_id, candidate, caller)
            except OperatorRefusedError, AppError:
                continue
            eligible.append(candidate)
        return AutoRulesOutput(rules=eligible)


class ApplyApprovedVersion(Capability[AutoApplyInput, AutoAccepted]):
    name = "apply_approved_version"
    summary = (
        "Queue an already approved version for the exact machines in an Auto rule. "
        "Only for an explicit apply request. If no rule matches, open a normal change request."
    )
    risk = RiskClass.PROPOSE
    auto_only: ClassVar[bool] = True
    input_model = AutoApplyInput
    output_model = AutoAccepted

    def __init__(self, rules: AutoApplyRules, tasks: TaskQueue) -> None:
        self._rules = rules
        self._tasks = tasks

    async def __call__(self, caller: OperatorPrincipal, request: AutoApplyInput) -> AutoAccepted:
        grant = caller.session
        if (
            grant is None
            or grant.access_mode is not AccessMode.AUTO
            or grant.message_seq is None
            or grant.person_text is None
            or grant.person_text.strip() != f"/apply {request.rule_id}"
        ):
            raise ineligible(
                "To apply an approved rule, send /apply followed by its rule ID in Auto mode."
            )
        try:
            await self._rules.authorize(caller.workspace_id, request, caller)
        except AppError as error:
            raise ineligible(error.message) from error
        dispatch_id = uuid5(NAMESPACE_URL, f"script.sh:auto:{grant.session_id}:{grant.message_seq}")
        await self._tasks.enqueue(
            AutoApplyTask(
                request=request,
                session_id=grant.session_id,
                operator_id=caller.operator_id,
                user_id=grant.user_id,
                message_seq=grant.message_seq,
                key_id=caller.key_id,
                workspace_id=caller.workspace_id.value,
                dispatch_id=dispatch_id,
                queued_at=datetime.now(UTC),
            ),
            dedupe_key=str(dispatch_id),
            workspace_id=caller.workspace_id,
        )
        return AutoAccepted(dispatch_id=dispatch_id, status="queued_for_verification")


class RunAutoApply:
    def __init__(
        self,
        rules: AutoApplyRules,
        workspaces: WorkspaceRepository,
        operators: OperatorRepository,
        sessions: AssistantSessions,
        jobs: JobRepository,
        dispatch: DispatchJobs,
        activity: ActivityLog,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._rules = rules
        self._workspaces = workspaces
        self._operators = operators
        self._sessions = sessions
        self._jobs = jobs
        self._dispatch = dispatch
        self._activity = activity
        self._unit_of_work = unit_of_work

    async def handle(self, task: Task) -> None:
        if not isinstance(task, AutoApplyTask):
            raise PermanentTaskError(task.kind)
        workspace_id = WorkspaceId(task.workspace_id)
        if await self._workspaces.lock(workspace_id) is None:
            return
        _, count = await self._jobs.page(
            JobQuery(workspace_id, dispatch_id=task.dispatch_id, limit=1)
        )
        if count:
            return
        try:
            granted = await self._authorized(task, workspace_id)
            dispatched = await self._dispatch.dispatch(
                Requester(
                    user_id=task.user_id,
                    operator_id=task.operator_id,
                    auto_rule=task.request.rule_id,
                ),
                granted.version,
                granted.playbook,
                JobKind.APPLY,
                Target(task.request.machine_ids, None),
                supersede=False,
                within=STAGING | dict(granted.selector),
                dispatch_id=task.dispatch_id,
                require_all=True,
            )
        except (OperatorRefusedError, AppError) as error:
            await self._audit(task, workspace_id, {"result": "refused", "reason": error.code})
        else:
            await self._audit(
                task,
                workspace_id,
                {
                    "result": "dispatched",
                    "jobs": [
                        {"job_id": str(job.id), "machine_id": str(job.machine_id)}
                        for job in dispatched.jobs
                    ],
                },
            )
        await self._unit_of_work.commit()

    async def _authorized(self, task: AutoApplyTask, workspace_id: WorkspaceId) -> AuthorizedApply:
        from src.app.application.capabilities.pipeline import principal

        session = await self._sessions.live(task.session_id)
        operator = await self._operators.get(task.operator_id)
        if (
            datetime.now(UTC) - task.queued_at > MAX_TASK_AGE
            or session is None
            or session.user_id != task.user_id
            or session.workspace_id != workspace_id
            or not allows(session.role, Permission.MANAGE)
            or operator is None
            or operator.kind is not OperatorKind.ASSISTANT
            or operator.workspace_id != workspace_id
            or operator.state is not OperatorState.ACTIVE
            or len(task.request.machine_ids) > operator.limits.max_machines
            or not any(key.id == task.key_id and key.revoked_at is None for key in operator.keys)
            or not RiskClass.PROPOSE.within(operator.risk_ceiling)
            or (
                operator.capabilities is not None
                and ApplyApprovedVersion.name not in operator.capabilities
            )
        ):
            raise ineligible("The Auto grant expired or the caller no longer has permission.")
        refused = standing(operator, await self._operators.frozen(workspace_id), session)
        if refused is not None:
            raise refused
        return await self._rules.authorize(
            workspace_id, task.request, principal(KeyHolder(task.key_id, False, operator), session)
        )

    async def _audit(
        self, task: AutoApplyTask, workspace_id: WorkspaceId, outcome: dict[str, Any]
    ) -> None:
        await self._activity.record(
            workspace_id,
            UserId(task.user_id),
            Action.ASSISTANT_AUTO_APPLY,
            {
                "rule": task.request.rule_id,
                "version_id": str(task.request.version_id),
                "machine_ids": sorted(str(value) for value in task.request.machine_ids),
                "dispatch_id": str(task.dispatch_id),
                **outcome,
            },
            datetime.now(UTC),
        )


AUTO_APPLY = Registration(AutoApplyTask, RunAutoApply, TaskPolicy())
