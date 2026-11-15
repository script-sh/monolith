from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Any, ClassVar, Final, Literal
from uuid import UUID

from pydantic import Field

from src.app.application.ai.errors import AiRateLimitedError
from src.app.application.capabilities.base import Capability, CapabilityModel
from src.app.application.change_requests.use_cases import step_commands
from src.app.application.common.policies.access_policy import assert_operator_can
from src.app.application.common.ports.ai_models import Caller
from src.app.application.common.ports.step_generator import Turn
from src.app.core.errors.base import AppError, ValidationError
from src.app.domain.operators.errors import OperatorRefusedError
from src.app.domain.operators.operator import RiskClass
from src.app.domain.playbooks.value_objects.identifiers import VersionId

if TYPE_CHECKING:
    from src.app.application.common.policies.access_policy import OperatorPrincipal
    from src.app.application.playbooks.use_cases.explain_version import ExplainVersion
    from src.app.application.playbooks.use_cases.generate_steps import GenerateSteps
    from src.app.application.playbooks.use_cases.read_playbooks import GetVersion
    from src.app.domain.playbooks.repositories.version_repository import VersionRepository

UNASSIGNED: Final = "No usable model is assigned for this; an admin chooses one in Settings, AI."
_REFUSALS: Final = {
    "generation_disabled": ("ai_unassigned", UNASSIGNED),
    "ai_provider_disabled": ("ai_unassigned", UNASSIGNED),
    "generation_unavailable": ("ai_provider_down", "The model provider did not answer."),
}
_UNASSIGNED_CODE: Final = "ai_unassigned"


def _refused(error: AppError) -> OperatorRefusedError:
    code, message = _REFUSALS.get(error.code, (error.code, error.message))
    if isinstance(error, AiRateLimitedError):
        return OperatorRefusedError(code, message, retry_after=error.retry_after_seconds)
    if code == _UNASSIGNED_CODE:
        return OperatorRefusedError(code, message, bound="ai_assignment")
    if type(error) is ValidationError:
        return OperatorRefusedError("invalid_input", message)
    return OperatorRefusedError(code, message)


def _asker(caller: OperatorPrincipal) -> tuple[Caller, bool]:
    grant = caller.session
    if grant is None:
        return Caller(operator_id=caller.operator_id), False
    return (
        Caller(user_id=grant.user_id, operator_id=caller.operator_id, session_id=grant.session_id),
        True,
    )


class TurnInput(CapabilityModel):
    role: Literal["user", "assistant"]
    content: Annotated[str, Field(min_length=1, max_length=2000)]


class GenerateInput(CapabilityModel):
    description: Annotated[str, Field(min_length=1, max_length=2000)]
    targets: Annotated[list[str] | None, Field(max_length=3)] = None
    steps: Annotated[list[dict[str, Any]], Field(default_factory=list, max_length=256)]
    history: Annotated[list[TurnInput], Field(default_factory=list, max_length=12)]


class GenerateOutput(CapabilityModel):
    ok: bool
    title: str
    steps: list[dict[str, Any]]
    notes: list[str]
    findings: list[dict[str, str]]
    required_variables: list[str]
    attempts: int


class GenerateStepsCapability(Capability[GenerateInput, GenerateOutput]):
    name: ClassVar[str] = "generate_steps"
    summary: ClassVar[str] = (
        "Draft typed steps from a description with the workspace's own model, checked by the "
        "publish gate. Spends the workspace's AI budget and stores nothing: propose the draft "
        "to keep it."
    )
    risk: ClassVar[RiskClass] = RiskClass.PROPOSE
    input_model: ClassVar[type[CapabilityModel]] = GenerateInput
    output_model: ClassVar[type[CapabilityModel]] = GenerateOutput
    spends_model: ClassVar[bool] = True

    def __init__(self, generate: GenerateSteps) -> None:
        self._generate = generate

    async def __call__(self, caller: OperatorPrincipal, request: GenerateInput) -> GenerateOutput:
        commands = step_commands(request.steps) if request.steps else []
        asker, platform_allowed = _asker(caller)
        try:
            drafted = await self._generate.generate(
                caller.workspace_id,
                asker,
                platform_allowed=platform_allowed,
                description=request.description,
                targets=request.targets or ["ubuntu", "debian", "alpine"],
                steps=commands,
                history=[Turn(turn.role, turn.content) for turn in request.history],
            )
        except AppError as error:
            raise _refused(error) from None
        return GenerateOutput(
            ok=drafted.ok,
            title=drafted.title,
            steps=[{"payload": step.model_dump(mode="json")} for step in drafted.steps],
            notes=list(drafted.notes),
            findings=[
                {"field": finding.field, "code": finding.code, "message": finding.message}
                for finding in drafted.findings
            ],
            required_variables=list(drafted.required_variables),
            attempts=drafted.attempts,
        )


class ExplainInput(CapabilityModel):
    version_id: UUID


class StepText(CapabilityModel):
    index: int
    text: str


class ExplainOutput(CapabilityModel):
    summary: str
    steps: list[StepText]
    cautions: list[str]
    cached: bool


class ExplainVersionCapability(Capability[ExplainInput, ExplainOutput]):
    name: ClassVar[str] = "explain_version"
    summary: ClassVar[str] = (
        "Explain in plain words what a version does, step by step, with the workspace's own "
        "model. A version already explained by that model costs nothing."
    )
    risk: ClassVar[RiskClass] = RiskClass.READ
    input_model: ClassVar[type[CapabilityModel]] = ExplainInput
    output_model: ClassVar[type[CapabilityModel]] = ExplainOutput
    spends_model: ClassVar[bool] = True

    def __init__(
        self, versions: VersionRepository, reader: GetVersion, explain: ExplainVersion
    ) -> None:
        self._versions = versions
        self._reader = reader
        self._explain = explain

    async def __call__(self, caller: OperatorPrincipal, request: ExplainInput) -> ExplainOutput:
        found = await self._versions.get_with_playbook(VersionId(request.version_id))
        if found is None or found[1].deleted_at is not None:
            raise OperatorRefusedError("not_found", "No version has that id.")
        version, playbook = found
        assert_operator_can(
            caller, workspace_id=playbook.workspace_id, playbook_id=playbook.id.value
        )
        asker, platform_allowed = _asker(caller)
        try:
            answer = await self._explain.explain(
                await self._reader.dto_of(version),
                playbook.workspace_id,
                asker,
                platform_allowed=platform_allowed,
            )
        except AppError as error:
            raise _refused(error) from None
        return ExplainOutput(
            summary=answer.summary,
            steps=[StepText(index=step.index, text=step.text) for step in answer.steps],
            cautions=list(answer.cautions),
            cached=answer.cached,
        )
