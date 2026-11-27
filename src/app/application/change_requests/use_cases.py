from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, ClassVar, Final

from pydantic import TypeAdapter, ValidationError

from src.app.application.common.policies.access_policy import (
    OperatorPrincipal,
    Permission,
    ScopedMachine,
    assert_can,
    assert_chat_owns_request,
    assert_operator_can,
    can,
    can_read_change_request,
)
from src.app.application.common.policies.operator_standing import standing
from src.app.application.common.ports.task_queue import PermanentTaskError, Task
from src.app.application.common.tasks import Registration, TaskPolicy
from src.app.application.machine_jobs.tasks import SignChecksTask
from src.app.application.machine_jobs.use_cases import Target
from src.app.application.playbooks.dto.commands import (
    NewPlaybookCommand,
    NewStepCommand,
    NewVersionCommand,
)
from src.app.application.playbooks.services.step_assembly import (
    assemble_steps,
    indexed_documents,
    parse_targets,
)
from src.app.application.playbooks.services.version_holds import refuse_violations
from src.app.core.errors.base import AppError
from src.app.domain.change_requests.errors import (
    ChangeRequestDecidedError,
    ChangeRequestNotFoundError,
    ChangeRequestStaleError,
    ConfirmationRequiredError,
)
from src.app.domain.change_requests.impact import confirmation_phrase, confirmed
from src.app.domain.change_requests.request import (
    MAX_PROVENANCE_MACHINES,
    MAX_REASON,
    STEPS_SCHEMA,
    NewChangeRequest,
    Provenance,
    ReadMachine,
    RequestKind,
    RequestState,
    RolloutState,
)
from src.app.domain.fleet.errors import InvalidLabelsError
from src.app.domain.fleet.machine import Selector
from src.app.domain.machine_jobs.job import JobKind, Requester
from src.app.domain.operators.errors import OperatorRefusedError
from src.app.domain.operators.operator import OperatorState
from src.app.domain.playbooks.repositories.approval_repository import ApprovalState
from src.app.domain.playbooks.value_objects.identifiers import PlaybookId, VersionId
from src.app.domain.playbooks.value_objects.playbook_title import PlaybookTitle
from src.app.domain.playbooks.value_objects.version_fingerprint import fingerprint_of
from src.app.domain.steps.payloads.context import StepContext
from src.app.domain.steps.payloads.modules import StepPayload
from src.app.domain.workspaces.activity import Action
from src.app.domain.workspaces.notifications import NotificationEvent

if TYPE_CHECKING:
    from collections.abc import Sequence

    from src.app.application.common.policies.access_policy import Principal
    from src.app.application.common.ports.assistant_sessions import AssistantSessions
    from src.app.application.common.ports.task_queue import TaskQueue
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.application.machine_jobs.use_cases import DispatchJobs
    from src.app.application.playbooks.use_cases.create_playbook import CreatePlaybook
    from src.app.application.playbooks.use_cases.mint_version import MintVersion
    from src.app.application.playbooks.use_cases.validate_steps import ValidateSteps
    from src.app.application.workspaces.notifications import Notifier
    from src.app.domain.change_requests.request import ChangeRequest, ChangeRequestRepository
    from src.app.domain.machine_jobs.job import Candidate, JobRepository
    from src.app.domain.operators.operator import (
        Operator,
        OperatorEventLog,
        OperatorRepository,
    )
    from src.app.domain.playbooks.entities.playbook import Playbook
    from src.app.domain.playbooks.entities.playbook_version import PlaybookVersion
    from src.app.domain.playbooks.repositories.approval_repository import ApprovalRepository
    from src.app.domain.playbooks.repositories.playbook_repository import PlaybookRepository
    from src.app.domain.playbooks.repositories.signature_repository import (
        VersionSignatureRepository,
    )
    from src.app.domain.playbooks.repositories.version_repository import VersionRepository
    from src.app.domain.playbooks.value_objects.os_target import Targets
    from src.app.domain.playbooks.value_objects.version_step import VersionStep
    from src.app.domain.steps.repositories.step_repository import StepRepository
    from src.app.domain.steps.services.step_factory import CanonicalStep
    from src.app.domain.workspaces.activity import ActivityLog
    from src.app.domain.workspaces.policy import WorkspacePolicyRepository
    from src.app.domain.workspaces.value_objects import WorkspaceId

_PAYLOADS: Final[TypeAdapter[StepPayload]] = TypeAdapter(StepPayload)


def _invalid(reason: str, errors: list[dict[str, object]]) -> OperatorRefusedError:
    return OperatorRefusedError(
        "invalid_input", "The proposed steps cannot be published.", reason=reason, errors=errors
    )


def step_commands(items: Sequence[dict[str, Any]]) -> list[NewStepCommand]:
    commands: list[NewStepCommand] = []
    for index, item in enumerate(items):
        try:
            payload = _PAYLOADS.validate_python(item.get("payload"))
            raw_context = item.get("context")
            context = None if raw_context is None else StepContext.model_validate(raw_context)
        except ValidationError as invalid:
            raise _invalid(
                "invalid_step",
                [
                    {
                        "loc": f"steps.{index}." + ".".join(str(p) for p in error["loc"]),
                        "msg": error["msg"],
                    }
                    for error in invalid.errors()
                ],
            ) from invalid
        commands.append(NewStepCommand(payload=payload, context=context))
    return commands


def _context_json(context: StepContext | None) -> dict[str, Any] | None:
    return None if context is None else context.model_dump(mode="json", exclude_none=True) or None


def _document(
    targets: Targets,
    context: StepContext | None,
    canonical: Sequence[CanonicalStep],
    version_steps: Sequence[VersionStep],
) -> dict[str, Any]:
    documents = {step.hash_id: step.document for step in canonical}
    return {
        "schema": STEPS_SCHEMA,
        "targets": [target.value for target in targets.values],
        "context": _context_json(context),
        "items": [
            {
                "index": step.index,
                "hash_id": step.step_hash.value,
                "payload": dict(documents[step.step_hash]),
                "context": _context_json(step.context),
            }
            for step in version_steps
        ],
    }


@dataclass(frozen=True, slots=True)
class Baseline:
    playbook: Playbook
    current: PlaybookVersion


ALL_TARGETS: Final = ("ubuntu", "debian", "alpine")
SIGNING_OFF: Final = "signing off"


@dataclass(frozen=True, slots=True)
class Proposal:
    playbook_id: uuid.UUID | None
    steps: Sequence[dict[str, Any]]
    targets: Sequence[str] | None
    context: dict[str, Any] | None
    rationale: str
    machine_ids: Sequence[uuid.UUID] | None
    selector: str | None
    supersedes: uuid.UUID | None
    restored_from: uuid.UUID | None = None


class ProposeChanges:
    def __init__(
        self,
        playbooks: PlaybookRepository,
        versions: VersionRepository,
        steps: StepRepository,
        policies: WorkspacePolicyRepository,
        validate: ValidateSteps,
        operators: OperatorRepository,
        requests: ChangeRequestRepository,
        jobs: JobRepository,
        notifier: Notifier,
        unit_of_work: UnitOfWork,
        sessions: AssistantSessions,
        events: OperatorEventLog,
    ) -> None:
        self._playbooks = playbooks
        self._versions = versions
        self._steps = steps
        self._policies = policies
        self._validate = validate
        self._operators = operators
        self._requests = requests
        self._jobs = jobs
        self._notifier = notifier
        self._unit_of_work = unit_of_work
        self._sessions = sessions
        self._events = events

    async def open(self, caller: OperatorPrincipal, proposal: Proposal) -> uuid.UUID:
        if proposal.playbook_id is None:
            raise OperatorRefusedError("invalid_input", "A change names its playbook.")
        playbook = await self._scoped_playbook(caller, proposal.playbook_id)
        current = await self._versions.get_current(playbook.id)
        if current is None:
            raise OperatorRefusedError("not_found", "That playbook has no current version.")
        return await self._submit(caller, proposal, Baseline(playbook, current))

    async def create(self, caller: OperatorPrincipal, proposal: Proposal, title: str) -> uuid.UUID:
        assert_operator_can(caller, workspace_id=caller.workspace_id, creates_playbook=True)
        try:
            named = PlaybookTitle(title).value
        except AppError as invalid:
            raise _invalid("invalid_title", [{"loc": "title", "msg": invalid.message}]) from invalid
        return await self._submit(caller, proposal, None, named)

    async def _submit(
        self,
        caller: OperatorPrincipal,
        proposal: Proposal,
        target: Baseline | None,
        title: str | None = None,
    ) -> uuid.UUID:
        commands = step_commands(proposal.steps)
        if not commands:
            raise _invalid("no_steps", [{"loc": "steps", "msg": "Propose at least one step."}])
        if proposal.supersedes is not None:
            await self._assert_may_change(caller, proposal.supersedes)
        playbook = None if target is None else target.playbook
        targets = (
            list(proposal.targets)
            if proposal.targets
            else [t.value for t in playbook.targets.values]
            if playbook is not None
            else list(ALL_TARGETS)
        )
        context = (
            StepContext.model_validate(proposal.context)
            if proposal.context is not None
            else playbook.context
            if playbook is not None
            else StepContext()
        )
        try:
            parsed_targets = parse_targets(targets)
            canonical, version_steps = assemble_steps(commands)
        except AppError as invalid:
            raise _invalid("invalid_step", [{"loc": "steps", "msg": invalid.message}]) from invalid
        if target is not None and target.current.fingerprint == fingerprint_of(
            parsed_targets, context, version_steps
        ):
            raise OperatorRefusedError(
                "conflict", "These steps are what the playbook already does.", reason="unchanged"
            )
        try:
            refuse_violations(
                await self._policies.get(caller.workspace_id),
                indexed_documents(canonical, version_steps),
            )
        except AppError as denied:
            raise _invalid(
                "policy_violation",
                [{"loc": field.field, "msg": field.message} for field in denied.fields],
            ) from denied
        machines = await self._rollout_machines(caller, proposal)
        await self._unit_of_work.rollback()
        checked = await self._validate.run(targets=targets, context=context, steps=commands)
        if not checked.ok:
            raise _invalid(
                "gate_failed",
                [{"loc": finding.field, "msg": finding.message} for finding in checked.findings],
            )
        await self._recheck(caller)
        asked_by = None if caller.session is None else caller.session.user_id
        pending = await self._requests.count_pending(
            caller.operator_id, requested_for_user_id=asked_by
        )
        operator = await self._operator(caller)
        if pending - (1 if proposal.supersedes else 0) >= operator.limits.open_change_requests:
            raise OperatorRefusedError(
                "conflict",
                f"This operator may keep {operator.limits.open_change_requests} requests open.",
                bound="open_change_requests",
            )
        request_id = uuid.uuid7()
        kind = RequestKind.CREATE if target is None else RequestKind.CHANGE
        provenance = await self._provenance(caller)
        await self._requests.add(
            NewChangeRequest(
                id=request_id,
                workspace_id=caller.workspace_id,
                operator_id=caller.operator_id,
                playbook_id=None if target is None else target.playbook.id.value,
                base_version_id=None if target is None else target.current.id.value,
                restored_from_version_id=proposal.restored_from,
                steps=_document(
                    parsed_targets,
                    None if proposal.context is None else context,
                    canonical,
                    version_steps,
                ),
                rollout=None
                if machines is None
                else {
                    "kind": JobKind.APPLY.value,
                    "machine_ids": [str(machine.machine_id) for machine in machines],
                    "skipped": [],
                },
                rationale=proposal.rationale,
                kind=kind,
                title=title,
                requested_for_user_id=asked_by,
                provenance=provenance,
            )
        )
        if proposal.supersedes is not None and not await self._requests.move(
            proposal.supersedes,
            RequestState.SUPERSEDED,
            operator_id=caller.operator_id,
            playbook_id=None if target is None else target.playbook.id.value,
            superseded_by=request_id,
            kind=kind,
        ):
            raise OperatorRefusedError(
                "conflict",
                "Only this operator's own pending request of the same kind on the same playbook "
                "can be superseded.",
                reason="not_supersedable",
            )
        opened: dict[str, Any] = {
            "change_request_id": str(request_id),
            "kind": kind.value,
            "playbook_id": None if target is None else str(target.playbook.id.value),
            "title": title if target is None else target.playbook.title.value,
            "operator": operator.name,
        }
        if asked_by is None:
            opened["rationale"] = proposal.rationale
        await self._notifier.emit(
            caller.workspace_id, NotificationEvent.CHANGE_REQUEST_OPENED, opened
        )
        return request_id

    async def _provenance(self, caller: OperatorPrincipal) -> Provenance | None:
        grant = caller.session
        if grant is None:
            return None
        read = await self._events.turn_reads(
            caller.operator_id, grant.session_id, grant.turn_started_at, MAX_PROVENANCE_MACHINES
        )
        return Provenance(
            capabilities=read.capabilities,
            machines=tuple(ReadMachine(machine_id, name) for machine_id, name in read.machines),
            more_machines=read.more_machines,
        )

    async def rollback_proposal(
        self, caller: OperatorPrincipal, proposal: Proposal, to_version_id: uuid.UUID
    ) -> uuid.UUID:
        found = await self._versions.get_with_playbook(VersionId(to_version_id))
        if found is None or found[0].playbook_id.value != proposal.playbook_id:
            raise OperatorRefusedError("not_found", "That playbook has no such version.")
        version = found[0]
        if version.revoked_at is not None:
            raise OperatorRefusedError(
                "conflict", "That version was revoked.", reason="version_revoked"
            )
        stored = await self._steps.get_many([step.step_hash for step in version.steps])
        items = [
            {
                "payload": dict(stored[step.step_hash].payload),
                "context": step.context.model_dump(mode="json", exclude_none=True) or None,
            }
            for step in sorted(version.steps, key=lambda each: each.index)
        ]
        return await self.open(
            caller,
            Proposal(
                playbook_id=proposal.playbook_id,
                steps=items,
                targets=[target.value for target in version.targets.values],
                context=version.context.model_dump(mode="json", exclude_none=True),
                rationale=proposal.rationale,
                machine_ids=proposal.machine_ids,
                selector=proposal.selector,
                supersedes=proposal.supersedes,
                restored_from=to_version_id,
            ),
        )

    async def withdraw(self, caller: OperatorPrincipal, request_id: uuid.UUID) -> None:
        found = await self._requests.get(request_id)
        if found is None or found.operator_id != caller.operator_id:
            raise OperatorRefusedError("not_found", "This operator has no such request.")
        assert_operator_can(caller, workspace_id=caller.workspace_id)
        assert_chat_owns_request(caller, found.requested_for_user_id)
        if not await self._requests.move(
            request_id, RequestState.WITHDRAWN, operator_id=caller.operator_id
        ):
            raise OperatorRefusedError(
                "conflict", "That request was already decided.", reason="decided"
            )

    async def _assert_may_change(self, caller: OperatorPrincipal, request_id: uuid.UUID) -> None:
        found = await self._requests.get(request_id)
        if found is not None and found.operator_id == caller.operator_id:
            assert_operator_can(caller, workspace_id=caller.workspace_id)
            assert_chat_owns_request(caller, found.requested_for_user_id)

    async def _scoped_playbook(self, caller: OperatorPrincipal, playbook_id: uuid.UUID) -> Playbook:
        playbook = await self._playbooks.get(PlaybookId(playbook_id))
        if playbook is None:
            raise OperatorRefusedError("not_found", "No playbook has that id.")
        assert_operator_can(caller, workspace_id=playbook.workspace_id, playbook_id=playbook_id)
        return playbook

    async def _rollout_machines(
        self, caller: OperatorPrincipal, proposal: Proposal
    ) -> list[Candidate] | None:
        if proposal.machine_ids is None and proposal.selector is None:
            return None
        return await machines_for(
            self._jobs,
            await self._operator(caller),
            caller,
            proposal.machine_ids,
            proposal.selector,
        )

    async def _recheck(self, caller: OperatorPrincipal) -> None:
        await recheck(self._operators, self._sessions, caller)

    async def _operator(self, caller: OperatorPrincipal) -> Operator:
        operator = await self._operators.get(caller.operator_id)
        if operator is None:
            raise OperatorRefusedError("unauthenticated", "This key does not open anything.")
        return operator


async def recheck(
    operators: OperatorRepository, sessions: AssistantSessions, caller: OperatorPrincipal
) -> None:
    await operators.share_workspace(caller.workspace_id)
    await operators.lock_operator(caller.operator_id, share=False)
    operator = await operators.get(caller.operator_id)
    if operator is None or operator.state is OperatorState.REVOKED:
        raise OperatorRefusedError("unauthenticated", "This key does not open anything.")
    if not await operators.key_live(caller.key_id):
        raise OperatorRefusedError("unauthenticated", "This key does not open anything.")
    grant = caller.session
    session = None if grant is None else await sessions.live(grant.session_id, grant.lease_token)
    refused = standing(operator, await operators.frozen(caller.workspace_id), session)
    if refused is not None:
        raise refused


async def machines_for(
    jobs: JobRepository,
    operator: Operator,
    caller: OperatorPrincipal,
    machine_ids: Sequence[uuid.UUID] | None,
    selector: str | None,
) -> list[Candidate]:
    if (machine_ids is None) == (selector is None):
        raise _invalid("target", [{"loc": "rollout", "msg": "Give machine_ids or a selector."}])
    try:
        parsed = None if selector is None else Selector.parse(selector)
    except InvalidLabelsError as invalid:
        raise _invalid("target", [{"loc": "selector", "msg": invalid.message}]) from invalid
    found = await jobs.candidates(
        caller.workspace_id,
        selector=parsed,
        machine_ids=None if machine_ids is None else frozenset(machine_ids),
    )
    if machine_ids is not None:
        known = {candidate.machine_id for candidate in found if not candidate.revoked}
        if set(machine_ids) - known:
            raise OperatorRefusedError("not_found", "Not every machine is a live machine here.")
    live = [candidate for candidate in found if not candidate.revoked]
    assert_operator_can(
        caller,
        workspace_id=caller.workspace_id,
        machines=[ScopedMachine(caller.workspace_id, candidate.labels) for candidate in live],
    )
    if not live:
        raise OperatorRefusedError("not_found", "No live machine matches.")
    if len(live) > operator.limits.max_machines:
        raise OperatorRefusedError(
            "conflict",
            f"This operator may address at most {operator.limits.max_machines} machines at once.",
            bound="max_machines",
        )
    return live


@dataclass(frozen=True, slots=True)
class AuthorizedCheck:
    version: PlaybookVersion
    playbook: Playbook
    operator: Operator
    machines: list[Candidate]


class DriftChecks:
    def __init__(
        self,
        versions: VersionRepository,
        operators: OperatorRepository,
        jobs: JobRepository,
        dispatch: DispatchJobs,
        sessions: AssistantSessions,
        tasks: TaskQueue,
        signatures: VersionSignatureRepository,
    ) -> None:
        self._versions = versions
        self._operators = operators
        self._jobs = jobs
        self._dispatch = dispatch
        self._sessions = sessions
        self._tasks = tasks
        self._signatures = signatures

    async def authorize(
        self,
        caller: OperatorPrincipal,
        version_id: uuid.UUID,
        machine_ids: Sequence[uuid.UUID] | None,
        selector: str | None,
    ) -> AuthorizedCheck:
        """Every check a drift check meets: the request in `mcp`, and again in the worker before
        it signs the rows (SIGNING_V2 A-r3-2)."""
        found = await self._versions.for_pull(VersionId(version_id))
        if found is None:
            raise OperatorRefusedError("not_found", "No version has that id.")
        version, playbook = found
        assert_operator_can(
            caller, workspace_id=playbook.workspace_id, playbook_id=playbook.id.value
        )
        operator = await self._operators.get(caller.operator_id)
        if operator is None:
            raise OperatorRefusedError("unauthenticated", "This key does not open anything.")
        machines = await machines_for(self._jobs, operator, caller, machine_ids, selector)
        try:
            await self._dispatch.check_runnable(version, playbook, JobKind.CHECK)
        except AppError as refused:
            raise OperatorRefusedError(
                "conflict", refused.message, reason=refused.code
            ) from refused
        await recheck(self._operators, self._sessions, caller)
        return AuthorizedCheck(version, playbook, operator, machines)

    async def request(
        self,
        caller: OperatorPrincipal,
        version_id: uuid.UUID,
        machine_ids: Sequence[uuid.UUID] | None,
        selector: str | None,
    ) -> tuple[list[str], list[dict[str, str]]]:
        """The rows are inserted here, unsigned, so the answer and `checks_per_day` see them; an
        agent can claim them only after the worker's task signs them. `mcp` holds no signing key,
        so it cannot tell whether the worker will sign; a version without a stored signature is
        what signing off leaves behind, and an agent would refuse its script anyway."""
        authorized = await self.authorize(caller, version_id, machine_ids, selector)
        if await self._signatures.get(authorized.version.id) is None:
            raise OperatorRefusedError(
                "conflict",
                "This version carries no signature, so no machine would run a check of it; "
                "signing is off on this platform.",
                reason="signing_off",
            )
        operator = authorized.operator
        used = await self._jobs.count_operator_checks(caller.operator_id)
        if used + len(authorized.machines) > operator.limits.checks_per_day:
            raise OperatorRefusedError(
                "rate_limited",
                f"This operator may start {operator.limits.checks_per_day} checks a day.",
                bound="checks_per_day",
                retry_after=3600,
            )
        dispatched = await self._dispatch.dispatch(
            Requester(operator_id=caller.operator_id),
            authorized.version,
            authorized.playbook,
            JobKind.CHECK,
            Target(frozenset(machine.machine_id for machine in authorized.machines), None),
            supersede=False,
            within=caller.selector,
            require_any=False,
            sign=False,
        )
        if dispatched.jobs:
            await self._tasks.enqueue(
                SignChecksTask(
                    job_ids=[job.id for job in dispatched.jobs],
                    key_id=caller.key_id,
                    session_id=None if caller.session is None else caller.session.session_id,
                ),
                dedupe_key=str(dispatched.dispatch_id),
                workspace_id=caller.workspace_id,
            )
        return (
            [str(job.id) for job in dispatched.jobs],
            [
                {"machine_id": str(item.machine_id), "reason": item.reason.value}
                for item in dispatched.skipped
            ],
        )


@dataclass(frozen=True, slots=True)
class ChangeRequestView:
    request: ChangeRequest
    base_steps: list[dict[str, Any]] | None
    jobs: list[dict[str, Any]]
    base_targets: list[str] | None = None
    base_context: dict[str, Any] | None = None


class ReadChangeRequests:
    def __init__(
        self,
        requests: ChangeRequestRepository,
        versions: VersionRepository,
        steps: StepRepository,
    ) -> None:
        self._requests = requests
        self._versions = versions
        self._steps = steps

    async def page(
        self,
        actor: Principal,
        workspace_id: WorkspaceId,
        state: RequestState | None,
        limit: int,
        offset: int,
    ) -> tuple[list[ChangeRequest], int]:
        assert_can(actor, workspace_id, Permission.VIEW)
        return await self._requests.page(
            workspace_id,
            operator_id=None,
            state=state,
            limit=limit,
            offset=offset,
            hidden_from_user_id=None
            if can(actor, workspace_id, Permission.MANAGE)
            else actor.user_id.value,
        )

    async def get(self, actor: Principal, request_id: uuid.UUID) -> ChangeRequestView:
        request = await self._requests.get(request_id)
        if request is None:
            raise ChangeRequestNotFoundError
        assert_can(actor, request.workspace_id, Permission.VIEW)
        if not can_read_change_request(
            actor, request.workspace_id, request.requested_for_user_id, request.decided
        ):
            raise ChangeRequestNotFoundError
        return await self.view(request)

    async def for_operator(
        self, caller: OperatorPrincipal, request_id: uuid.UUID
    ) -> ChangeRequestView:
        request = await self._requests.get(request_id)
        if (
            request is None
            or request.operator_id != caller.operator_id
            or (
                caller.session is not None
                and request.requested_for_user_id != caller.session.user_id
            )
        ):
            raise OperatorRefusedError("not_found", "This operator has no such request.")
        return await self.view(request)

    async def of_operator(
        self, caller: OperatorPrincipal, state: RequestState | None, limit: int
    ) -> list[ChangeRequest]:
        found, _ = await self._requests.page(
            caller.workspace_id,
            operator_id=caller.operator_id,
            state=state,
            limit=limit,
            offset=0,
            requested_for_user_id=None if caller.session is None else caller.session.user_id,
        )
        return found

    async def view(self, request: ChangeRequest) -> ChangeRequestView:
        jobs = await self._requests.jobs_of(request.id)
        if request.base_version_id is None:
            return ChangeRequestView(request, None, jobs)
        base = await self._versions.get_with_playbook(VersionId(request.base_version_id))
        if base is None:
            return ChangeRequestView(request, None, jobs)
        version = base[0]
        stored = await self._steps.get_many([step.step_hash for step in version.steps])
        base_steps = [
            {
                "index": step.index,
                "hash_id": step.step_hash.value,
                "payload": dict(stored[step.step_hash].payload),
                "context": _context_json(step.context),
            }
            for step in sorted(version.steps, key=lambda each: each.index)
        ]
        return ChangeRequestView(
            request,
            base_steps,
            jobs,
            [target.value for target in version.targets.values],
            _context_json(version.context),
        )


class RolloutTask(Task):
    kind: ClassVar[str] = "change_requests.rollout"
    change_request_id: uuid.UUID


async def enqueue_rollout(
    tasks: TaskQueue, request: uuid.UUID, workspace_id: WorkspaceId | None
) -> None:
    await tasks.enqueue(
        RolloutTask(change_request_id=request), dedupe_key=str(request), workspace_id=workspace_id
    )


class DecideChangeRequest:
    def __init__(
        self,
        requests: ChangeRequestRepository,
        playbooks: PlaybookRepository,
        mint: MintVersion,
        create: CreatePlaybook,
        tasks: TaskQueue,
        activity: ActivityLog,
        notifier: Notifier,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._requests = requests
        self._playbooks = playbooks
        self._mint = mint
        self._create = create
        self._tasks = tasks
        self._activity = activity
        self._notifier = notifier
        self._unit_of_work = unit_of_work

    async def approve(
        self,
        actor: Principal,
        request_id: uuid.UUID,
        reason: str | None,
        confirm: str | None = None,
    ) -> None:
        request = await self._found(actor, request_id)
        expected = confirmation_phrase(request)
        if (
            request.state is RequestState.PENDING
            and expected is not None
            and not confirmed(confirm, expected)
        ):
            raise ConfirmationRequiredError(expected)
        if request.kind is RequestKind.CREATE:
            playbook_id, version_id = await self._create_playbook(actor, request)
        else:
            playbook_id, version_id = await self._mint_version(actor, request)
        now = datetime.now(UTC)
        rollout = RolloutState.NONE if request.rollout is None else RolloutState.WAITING
        if not await self._requests.decide(
            request.id,
            RequestState.APPROVED,
            by=actor.user_id.value,
            reason=_reason(reason),
            at=now,
            version_id=version_id,
            rollout_state=rollout,
            playbook_id=playbook_id,
        ):
            raise ChangeRequestDecidedError
        if rollout is RolloutState.WAITING:
            await enqueue_rollout(self._tasks, request.id, request.workspace_id)
        await self._decided(actor, request, "approved", version_id, now, playbook_id)
        await self._unit_of_work.commit()

    async def _create_playbook(
        self, actor: Principal, request: ChangeRequest
    ) -> tuple[uuid.UUID, uuid.UUID]:
        if request.state is not RequestState.PENDING:
            raise ChangeRequestDecidedError
        steps = request.steps
        created = await self._create.create(
            actor,
            NewPlaybookCommand(
                title=request.title or "",
                targets=steps["targets"],
                steps=step_commands(steps["items"]),
                context=None
                if steps["context"] is None
                else StepContext.model_validate(steps["context"]),
                workspace_id=request.workspace_id,
            ),
            private=True,
        )
        return created.playbook.id.value, created.version.id.value

    async def _mint_version(
        self, actor: Principal, request: ChangeRequest
    ) -> tuple[uuid.UUID, uuid.UUID]:
        if request.playbook_id is None:
            raise ChangeRequestNotFoundError
        playbook = await self._playbooks.lock(PlaybookId(request.playbook_id))
        if playbook is None:
            raise ChangeRequestNotFoundError
        if request.state is not RequestState.PENDING:
            raise ChangeRequestDecidedError
        if (
            playbook.current_version_id is None
            or playbook.current_version_id.value != request.base_version_id
        ):
            raise ChangeRequestStaleError
        steps = request.steps
        minted = await self._mint.mint(
            actor,
            playbook.id,
            NewVersionCommand(
                steps=step_commands(steps["items"]),
                targets=steps["targets"],
                context=None
                if steps["context"] is None
                else StepContext.model_validate(steps["context"]),
                restored_from=None
                if request.restored_from_version_id is None
                else VersionId(request.restored_from_version_id),
            ),
        )
        return playbook.id.value, minted.id

    async def reject(self, actor: Principal, request_id: uuid.UUID, reason: str | None) -> None:
        request = await self._found(actor, request_id)
        now = datetime.now(UTC)
        if not await self._requests.decide(
            request.id,
            RequestState.REJECTED,
            by=actor.user_id.value,
            reason=_reason(reason),
            at=now,
            version_id=None,
            rollout_state=RolloutState.NONE,
        ):
            raise ChangeRequestDecidedError
        await self._decided(actor, request, "rejected", None, now)
        await self._unit_of_work.commit()

    async def _found(self, actor: Principal, request_id: uuid.UUID) -> ChangeRequest:
        request = await self._requests.get(request_id)
        if request is None:
            raise ChangeRequestNotFoundError
        assert_can(actor, request.workspace_id, Permission.MANAGE)
        return request

    async def _decided(
        self,
        actor: Principal,
        request: ChangeRequest,
        decision: str,
        version_id: uuid.UUID | None,
        at: datetime,
        playbook_id: uuid.UUID | None = None,
    ) -> None:
        playbook = playbook_id or request.playbook_id
        details = {
            "change_request_id": str(request.id),
            "kind": request.kind.value,
            "playbook_id": None if playbook is None else str(playbook),
            "operator_id": str(request.operator_id),
            "version_id": None if version_id is None else str(version_id),
        }
        await self._activity.record(
            request.workspace_id,
            actor.user_id,
            Action.CHANGE_REQUEST_APPROVED
            if decision == "approved"
            else Action.CHANGE_REQUEST_REJECTED,
            details,
            at,
        )
        await self._notifier.emit(
            request.workspace_id,
            NotificationEvent.CHANGE_REQUEST_DECIDED,
            {**details, "decision": decision, "by": actor.user_id.value},
        )


def _reason(reason: str | None) -> str | None:
    return None if reason is None else reason.strip()[:MAX_REASON] or None


class RunRollout:
    def __init__(
        self,
        requests: ChangeRequestRepository,
        versions: VersionRepository,
        approvals: ApprovalRepository,
        policies: WorkspacePolicyRepository,
        operators: OperatorRepository,
        dispatch: DispatchJobs,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._requests = requests
        self._versions = versions
        self._approvals = approvals
        self._policies = policies
        self._operators = operators
        self._dispatch = dispatch
        self._unit_of_work = unit_of_work

    async def execute(self, request_id: uuid.UUID) -> None:
        request = await self._requests.get(request_id)
        if request is None or request.rollout_state is not RolloutState.WAITING:
            return
        await self._operators.share_workspace(request.workspace_id)
        await self._operators.lock_operator(request.operator_id, share=True)
        outcome = await self._decide(request)
        if outcome is not None:
            await self._requests.settle_rollout(request.id, RolloutState.CANCELLED, reason=outcome)
        await self._unit_of_work.commit()

    async def _decide(self, request: ChangeRequest) -> str | None:
        if request.version_id is None or request.rollout is None:
            return "nothing to roll out"
        found = await self._versions.for_pull(VersionId(request.version_id))
        if found is None or found[0].revoked_at is not None:
            return "version revoked"
        version, playbook = found
        approval = await self._approvals.get(version.id)
        if approval is not None and approval.state is ApprovalState.REJECTED:
            return "version rejected"
        policy = await self._policies.get(request.workspace_id)
        if approval is not None and approval.blocks(four_eyes=policy.four_eyes):
            return None
        if playbook.workspace_id != request.workspace_id:
            return "playbook moved"
        if playbook.current_version_id is None or playbook.current_version_id != version.id:
            return "version superseded"
        if await self._operators.frozen(request.workspace_id):
            return "operators frozen"
        operator = await self._operators.get(request.operator_id)
        if operator is None or operator.state is OperatorState.REVOKED:
            return "operator revoked"
        if operator.state is OperatorState.PAUSED:
            return "operator paused"
        if operator.playbook_ids is not None and playbook.id.value not in operator.playbook_ids:
            return "out of scope"
        if not self._dispatch.signs:
            return SIGNING_OFF
        await self._roll_out(request, version, playbook, operator)
        return None

    async def _roll_out(
        self,
        request: ChangeRequest,
        version: PlaybookVersion,
        playbook: Playbook,
        operator: Operator,
    ) -> None:
        rollout = request.rollout or {}
        machine_ids = frozenset(uuid.UUID(value) for value in rollout.get("machine_ids", []))
        dispatched = await self._dispatch.dispatch(
            Requester(operator_id=operator.id, change_request_id=request.id),
            version,
            playbook,
            JobKind.APPLY,
            Target(machine_ids, None),
            within=operator.selector,
            require_any=False,
        )
        skipped = [
            {"machine_id": str(item.machine_id), "reason": item.reason.value}
            for item in dispatched.skipped
        ]
        if dispatched.jobs:
            await self._requests.settle_rollout(
                request.id,
                RolloutState.DISPATCHED,
                reason=None,
                dispatch_id=dispatched.dispatch_id,
                skipped=skipped,
            )
        else:
            await self._requests.settle_rollout(
                request.id, RolloutState.FAILED, reason="no machine could take it", skipped=skipped
            )


class RolloutHandler:
    def __init__(self, run: RunRollout) -> None:
        self._run = run

    async def handle(self, task: Task) -> None:
        if not isinstance(task, RolloutTask):
            raise PermanentTaskError(task.kind)
        await self._run.execute(task.change_request_id)


ROLLOUT: Final = Registration(RolloutTask, RolloutHandler, TaskPolicy())


class SweepRollouts:
    def __init__(
        self, requests: ChangeRequestRepository, tasks: TaskQueue, unit_of_work: UnitOfWork
    ) -> None:
        self._requests = requests
        self._tasks = tasks
        self._unit_of_work = unit_of_work

    async def execute(self) -> int:
        overdue = await self._requests.waiting_overdue()
        for request_id in overdue:
            await enqueue_rollout(self._tasks, request_id, None)
        await self._unit_of_work.commit()
        return len(overdue)


async def wake_rollouts(
    requests: ChangeRequestRepository, tasks: TaskQueue, version_id: uuid.UUID
) -> None:
    for request_id in await requests.waiting_for(version_id):
        await enqueue_rollout(tasks, request_id, None)


async def wake_workspace_rollouts(
    requests: ChangeRequestRepository, tasks: TaskQueue, workspace_id: WorkspaceId
) -> None:
    for request_id in await requests.waiting_in(workspace_id):
        await enqueue_rollout(tasks, request_id, workspace_id)
