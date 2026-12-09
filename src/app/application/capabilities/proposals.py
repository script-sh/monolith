from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Any, ClassVar, Literal
from uuid import UUID

from pydantic import Field

from src.app.application.capabilities.base import Capability, CapabilityModel
from src.app.application.change_requests.use_cases import Proposal, step_commands
from src.app.domain.change_requests.request import (
    LIST_LIMIT,
    MAX_RATIONALE,
    RequestKind,
    RequestState,
)
from src.app.domain.operators.errors import OperatorRefusedError
from src.app.domain.operators.operator import RiskClass
from src.app.domain.steps.payloads.context import StepContext

if TYPE_CHECKING:
    from src.app.application.change_requests.use_cases import (
        ChangeRequestView,
        DriftChecks,
        ProposeChanges,
        ReadChangeRequests,
    )
    from src.app.application.common.policies.access_policy import OperatorPrincipal
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.application.playbooks.use_cases.validate_steps import ValidateSteps
    from src.app.domain.change_requests.request import ChangeRequest

_Steps = Annotated[
    list[dict[str, Any]],
    Field(
        min_length=1,
        max_length=256,
        description=(
            'Each item is {"payload": <one typed step>, "context": <optional step context>}, '
            'for example {"payload": {"module": "package", "name": "curl"}}. '
            "list_modules describes every step module."
        ),
    ),
]
_Targets = Annotated[list[str] | None, Field(max_length=3)]
_Rationale = Annotated[str, Field(min_length=1, max_length=MAX_RATIONALE)]


class Rollout(CapabilityModel):
    machine_ids: Annotated[list[UUID] | None, Field(max_length=500)] = None
    selector: Annotated[str | None, Field(max_length=1000)] = None


class ValidateInput(CapabilityModel):
    steps: _Steps
    targets: _Targets = None
    context: dict[str, Any] | None = None


class ValidateOutput(CapabilityModel):
    ok: bool
    findings: list[dict[str, str]]
    script: str | None
    required_variables: list[str]


class ValidateStepsCapability(Capability[ValidateInput, ValidateOutput]):
    name: ClassVar[str] = "validate_steps"
    summary: ClassVar[str] = (
        "Check typed steps with the whole publish gate (schema, allowlist, shell checks) and "
        "show the script they compile to. Stores nothing."
    )
    risk: ClassVar[RiskClass] = RiskClass.PROPOSE
    stores_nothing: ClassVar[bool] = True
    input_model: ClassVar[type[CapabilityModel]] = ValidateInput
    output_model: ClassVar[type[CapabilityModel]] = ValidateOutput

    def __init__(self, validate: ValidateSteps, unit_of_work: UnitOfWork) -> None:
        self._validate = validate
        self._unit_of_work = unit_of_work

    async def __call__(self, caller: OperatorPrincipal, request: ValidateInput) -> ValidateOutput:
        commands = step_commands(request.steps)
        await self._unit_of_work.rollback()
        checked = await self._validate.run(
            targets=request.targets or ["ubuntu", "debian", "alpine"],
            context=None
            if request.context is None
            else StepContext.model_validate(request.context),
            steps=commands,
        )
        return ValidateOutput(
            ok=checked.ok,
            findings=[
                {"field": finding.field, "code": finding.code, "message": finding.message}
                for finding in checked.findings
            ],
            script=checked.script,
            required_variables=list(checked.required_variables),
        )


class RequestSummary(CapabilityModel):
    id: UUID
    kind: Literal["change", "create"]
    title: str | None
    playbook_id: UUID | None
    playbook_title: str
    state: str
    rollout_state: str
    rollout_reason: str | None
    version_id: UUID | None
    reason: str | None
    created_at: str


def _summary(request: ChangeRequest) -> RequestSummary:
    return RequestSummary(
        id=request.id,
        kind="create" if request.kind is RequestKind.CREATE else "change",
        title=request.title,
        playbook_id=request.playbook_id,
        playbook_title=request.playbook_title,
        state=request.state.value,
        rollout_state=request.rollout_state.value,
        rollout_reason=request.rollout_reason,
        version_id=request.version_id,
        reason=request.reason,
        created_at=request.created_at.isoformat(),
    )


class OpenInput(CapabilityModel):
    playbook_id: UUID
    steps: _Steps
    targets: _Targets = None
    context: dict[str, Any] | None = None
    rationale: _Rationale
    rollout: Rollout | None = None
    supersedes: UUID | None = None


class Opened(CapabilityModel):
    change_request_id: UUID
    state: str


def _proposal(
    playbook_id: UUID,
    steps: list[dict[str, Any]],
    targets: list[str] | None,
    context: dict[str, Any] | None,
    rationale: str,
    rollout: Rollout | None,
    supersedes: UUID | None,
) -> Proposal:
    return Proposal(
        playbook_id=playbook_id,
        steps=steps,
        targets=targets,
        context=context,
        rationale=rationale,
        machine_ids=None if rollout is None else rollout.machine_ids,
        selector=None if rollout is None else rollout.selector,
        supersedes=supersedes,
    )


class OpenChangeRequest(Capability[OpenInput, Opened]):
    name: ClassVar[str] = "open_change_request"
    summary: ClassVar[str] = (
        "Propose new steps for an existing playbook, optionally with the machines to apply "
        "them to. A person must approve it before a version is published or anything runs."
    )
    risk: ClassVar[RiskClass] = RiskClass.PROPOSE
    rollout_field: ClassVar[str | None] = "rollout"
    input_model: ClassVar[type[CapabilityModel]] = OpenInput
    output_model: ClassVar[type[CapabilityModel]] = Opened

    def __init__(self, propose: ProposeChanges) -> None:
        self._propose = propose

    async def __call__(self, caller: OperatorPrincipal, request: OpenInput) -> Opened:
        opened = await self._propose.open(
            caller,
            _proposal(
                request.playbook_id,
                request.steps,
                request.targets,
                request.context,
                request.rationale,
                request.rollout,
                request.supersedes,
            ),
        )
        return Opened(change_request_id=opened, state=RequestState.PENDING.value)


class CreateInput(CapabilityModel):
    title: Annotated[str, Field(min_length=1, max_length=200)]
    steps: _Steps
    targets: _Targets = None
    context: dict[str, Any] | None = None
    rationale: _Rationale
    rollout: Rollout | None = None
    supersedes: UUID | None = None


class ProposePlaybook(Capability[CreateInput, Opened]):
    name: ClassVar[str] = "propose_playbook"
    summary: ClassVar[str] = (
        "Propose a new playbook - a title and its steps, optionally with machines to apply it "
        "to. A person must approve it before the playbook exists or anything runs; it is "
        "created private."
    )
    risk: ClassVar[RiskClass] = RiskClass.PROPOSE
    rollout_field: ClassVar[str | None] = "rollout"
    input_model: ClassVar[type[CapabilityModel]] = CreateInput
    output_model: ClassVar[type[CapabilityModel]] = Opened

    def __init__(self, propose: ProposeChanges) -> None:
        self._propose = propose

    async def __call__(self, caller: OperatorPrincipal, request: CreateInput) -> Opened:
        opened = await self._propose.create(
            caller,
            Proposal(
                playbook_id=None,
                steps=request.steps,
                targets=request.targets,
                context=request.context,
                rationale=request.rationale,
                machine_ids=None if request.rollout is None else request.rollout.machine_ids,
                selector=None if request.rollout is None else request.rollout.selector,
                supersedes=request.supersedes,
            ),
            request.title,
        )
        return Opened(change_request_id=opened, state=RequestState.PENDING.value)


class RollbackInput(CapabilityModel):
    playbook_id: UUID
    to_version_id: UUID
    rationale: _Rationale
    rollout: Rollout | None = None
    supersedes: UUID | None = None


class ProposeRollback(Capability[RollbackInput, Opened]):
    name: ClassVar[str] = "propose_rollback"
    summary: ClassVar[str] = (
        "Propose restoring an earlier version of a playbook as its next version; a person "
        "must approve it."
    )
    risk: ClassVar[RiskClass] = RiskClass.PROPOSE
    rollout_field: ClassVar[str | None] = "rollout"
    input_model: ClassVar[type[CapabilityModel]] = RollbackInput
    output_model: ClassVar[type[CapabilityModel]] = Opened

    def __init__(self, propose: ProposeChanges) -> None:
        self._propose = propose

    async def __call__(self, caller: OperatorPrincipal, request: RollbackInput) -> Opened:
        opened = await self._propose.rollback_proposal(
            caller,
            _proposal(
                request.playbook_id,
                [],
                None,
                None,
                request.rationale,
                request.rollout,
                request.supersedes,
            ),
            request.to_version_id,
        )
        return Opened(change_request_id=opened, state=RequestState.PENDING.value)


class GetInput(CapabilityModel):
    change_request_id: UUID


class RequestDetail(CapabilityModel):
    request: RequestSummary
    rollout: dict[str, Any] | None
    jobs: list[dict[str, Any]]


def _detail(view: ChangeRequestView) -> RequestDetail:
    return RequestDetail(
        request=_summary(view.request), rollout=view.request.rollout, jobs=view.jobs
    )


class GetChangeRequest(Capability[GetInput, RequestDetail]):
    name: ClassVar[str] = "get_change_request"
    summary: ClassVar[str] = (
        "One of this operator's change requests: its state, the version it became, and per "
        "machine the job's state, outcome and steps."
    )
    risk: ClassVar[RiskClass] = RiskClass.READ
    input_model: ClassVar[type[CapabilityModel]] = GetInput
    output_model: ClassVar[type[CapabilityModel]] = RequestDetail
    machine_paths: ClassVar[tuple[tuple[str, ...], ...]] = (("jobs", "machine_id"),)

    def __init__(self, read: ReadChangeRequests) -> None:
        self._read = read

    async def __call__(self, caller: OperatorPrincipal, request: GetInput) -> RequestDetail:
        return _detail(await self._read.for_operator(caller, request.change_request_id))


class ListInput(CapabilityModel):
    state: Literal["pending", "approved", "rejected", "withdrawn", "superseded"] | None = None
    limit: Annotated[int, Field(ge=1, le=LIST_LIMIT)] = 20


class ListOutput(CapabilityModel):
    change_requests: list[RequestSummary]


class ListChangeRequests(Capability[ListInput, ListOutput]):
    name: ClassVar[str] = "list_change_requests"
    summary: ClassVar[str] = "This operator's own change requests, newest first."
    risk: ClassVar[RiskClass] = RiskClass.READ
    input_model: ClassVar[type[CapabilityModel]] = ListInput
    output_model: ClassVar[type[CapabilityModel]] = ListOutput

    def __init__(self, read: ReadChangeRequests) -> None:
        self._read = read

    async def __call__(self, caller: OperatorPrincipal, request: ListInput) -> ListOutput:
        state = None if request.state is None else RequestState(request.state)
        found = await self._read.of_operator(caller, state, request.limit)
        return ListOutput(change_requests=[_summary(item) for item in found])


class Withdrawn(CapabilityModel):
    change_request_id: UUID
    state: str


class WithdrawChangeRequest(Capability[GetInput, Withdrawn]):
    name: ClassVar[str] = "withdraw_change_request"
    summary: ClassVar[str] = "Withdraw one of this operator's pending change requests."
    risk: ClassVar[RiskClass] = RiskClass.PROPOSE
    input_model: ClassVar[type[CapabilityModel]] = GetInput
    output_model: ClassVar[type[CapabilityModel]] = Withdrawn

    def __init__(self, propose: ProposeChanges) -> None:
        self._propose = propose

    async def __call__(self, caller: OperatorPrincipal, request: GetInput) -> Withdrawn:
        await self._propose.withdraw(caller, request.change_request_id)
        return Withdrawn(
            change_request_id=request.change_request_id, state=RequestState.WITHDRAWN.value
        )


class DriftInput(CapabilityModel):
    version_id: UUID
    machine_ids: Annotated[list[UUID] | None, Field(max_length=500)] = None
    selector: Annotated[str | None, Field(max_length=1000)] = None


class DriftOutput(CapabilityModel):
    job_ids: list[UUID]
    skipped: list[dict[str, str]]


class RequestDriftCheck(Capability[DriftInput, DriftOutput]):
    name: ClassVar[str] = "request_drift_check"
    summary: ClassVar[str] = (
        "Check machines against a version without changing them; runs at once, no approval "
        "needed. Results arrive as jobs."
    )
    risk: ClassVar[RiskClass] = RiskClass.PROPOSE
    machine_action: ClassVar[bool] = True
    input_model: ClassVar[type[CapabilityModel]] = DriftInput
    output_model: ClassVar[type[CapabilityModel]] = DriftOutput

    def __init__(self, checks: DriftChecks) -> None:
        self._checks = checks

    async def __call__(self, caller: OperatorPrincipal, request: DriftInput) -> DriftOutput:
        if (request.machine_ids is None) == (request.selector is None):
            raise OperatorRefusedError(
                "invalid_input", "Give machine_ids or a selector.", reason="target"
            )
        jobs, skipped = await self._checks.request(
            caller, request.version_id, request.machine_ids, request.selector
        )
        return DriftOutput(job_ids=[UUID(job) for job in jobs], skipped=skipped)
