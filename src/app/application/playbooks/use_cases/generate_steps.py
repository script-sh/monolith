"""A description in, a checked draft out (`GENERATION_SPEC.md`).

Produce, check, repair: every attempt is parsed item by item against the step models, a
schema-valid attempt runs the whole gate in memory, and what failed goes back to the generator as
the next attempt's feedback. Nothing is stored - the owner publishes through the usual path.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from pydantic import TypeAdapter
from pydantic import ValidationError as PydanticValidationError

from src.app.application.common.ports.step_generator import (
    Finding,
    GenerationRequest,
    GeneratorUnavailableError,
    Turn,
)
from src.app.application.playbooks.dto.commands import NewStepCommand
from src.app.application.playbooks.services.step_assembly import parse_targets
from src.app.application.playbooks.use_cases.validate_steps import ValidationDTO
from src.app.core.errors.base import ValidationError
from src.app.core.logging.logger import get_logger
from src.app.domain.playbooks.entities.playbook_version import MAX_STEPS_PER_VERSION
from src.app.domain.playbooks.errors.generation_errors import (
    GenerationDisabledError,
    GenerationFailedError,
    GenerationRefusedError,
    GenerationUnavailableError,
)
from src.app.domain.playbooks.value_objects.playbook_title import MAX_TITLE_LENGTH
from src.app.domain.steps.payloads.modules import StepPayload
from src.app.domain.steps.services.step_factory import canonical_step

if TYPE_CHECKING:
    from collections.abc import Sequence

    from src.app.application.common.ports.step_generator import GeneratorAnswer, StepGenerator
    from src.app.application.playbooks.services.generation_quota import GenerationQuota
    from src.app.application.playbooks.use_cases.validate_steps import ValidateSteps
    from src.app.core.errors.base import FieldError
    from src.app.domain.users.value_objects.user_id import UserId

logger = get_logger(__name__)

MAX_ATTEMPTS: Final = 3
MAX_NOTES: Final = 10
MAX_NOTE_LENGTH: Final = 500
MAX_REFUSAL_LENGTH: Final = 500
_PAYLOADS: Final[TypeAdapter[StepPayload]] = TypeAdapter(StepPayload)


@dataclass(frozen=True, slots=True)
class GenerationDTO:
    ok: bool
    title: str
    steps: tuple[StepPayload, ...]
    notes: tuple[str, ...]
    findings: tuple[FieldError, ...]
    required_variables: tuple[str, ...]
    attempts: int
    remaining: int


@dataclass(frozen=True, slots=True)
class GenerationStatusDTO:
    available: bool
    daily_limit: int
    used: int


@dataclass(frozen=True, slots=True)
class _Checked:
    answer: GeneratorAnswer
    payloads: tuple[StepPayload, ...]
    result: ValidationDTO
    attempt: int


class GenerateSteps:
    def __init__(
        self, generator: StepGenerator, quota: GenerationQuota, validate: ValidateSteps
    ) -> None:
        self._generator = generator
        self._quota = quota
        self._validate = validate

    async def execute(
        self,
        actor: UserId,
        *,
        description: str,
        targets: Sequence[str],
        steps: Sequence[NewStepCommand],
        history: Sequence[Turn] = (),
    ) -> GenerationDTO:
        if not self._generator.available:
            raise GenerationDisabledError
        # Before the quota: a request that cannot succeed should not cost a generation.
        canonical = tuple(target.value for target in parse_targets(targets).values)
        remaining = await self._quota.consume(actor)
        current = tuple(dict(canonical_step(step.payload).document) for step in steps)

        best: _Checked | None = None
        previous: tuple[Any, ...] = ()
        feedback: tuple[Finding, ...] = ()
        attempt = 0
        for attempt in range(1, MAX_ATTEMPTS + 1):
            answer = await self._ask(
                GenerationRequest(
                    description=description,
                    targets=canonical,
                    current_steps=current,
                    previous_steps=previous,
                    feedback=feedback,
                    history=tuple(history),
                )
            )
            if answer.refusal is not None:
                raise GenerationRefusedError(answer.refusal.strip()[:MAX_REFUSAL_LENGTH])

            previous = answer.steps
            payloads, feedback = _parse(answer.steps)
            if feedback:
                continue

            checked = _Checked(answer, payloads, await self._check(canonical, payloads), attempt)
            if best is None or len(checked.result.findings) <= len(best.result.findings):
                best = checked
            if checked.result.ok:
                break
            feedback = tuple(Finding(f.field, f.message) for f in checked.result.findings)

        logger.info(
            "Generation finished: description_length=%d attempts=%d ok=%s",
            len(description),
            attempt,
            best is not None and best.result.ok,
        )
        if best is None:
            raise GenerationFailedError
        return GenerationDTO(
            ok=best.result.ok,
            title=_title(best.answer.title, description),
            steps=best.payloads,
            notes=_notes(best.answer.notes),
            findings=best.result.findings,
            required_variables=best.result.required_variables,
            attempts=attempt,
            remaining=remaining,
        )

    async def _ask(self, request: GenerationRequest) -> GeneratorAnswer:
        try:
            return await self._generator.generate(request)
        except GeneratorUnavailableError as failure:
            logger.warning("Step generator failed: %s", failure)
            raise GenerationUnavailableError from failure

    async def _check(
        self, targets: Sequence[str], payloads: Sequence[StepPayload]
    ) -> ValidationDTO:
        commands = [NewStepCommand(payload=payload) for payload in payloads]
        try:
            return await self._validate.run(targets=targets, context=None, steps=commands)
        except ValidationError as refused:
            # Assembly refuses an oversized step before the gate runs; for a generated draft
            # that is one more finding to repair, not an answer for the person who asked.
            return ValidationDTO(
                ok=False, findings=tuple(refused.fields), script=None, required_variables=()
            )


class GetGenerationStatus:
    def __init__(self, generator: StepGenerator, quota: GenerationQuota) -> None:
        self._generator = generator
        self._quota = quota

    async def execute(self, actor: UserId) -> GenerationStatusDTO:
        return GenerationStatusDTO(
            available=self._generator.available,
            daily_limit=self._quota.limit,
            used=await self._quota.used(actor),
        )


def _parse(items: Sequence[Any]) -> tuple[tuple[StepPayload, ...], tuple[Finding, ...]]:
    if not items:
        return (), (Finding("steps", "No steps were produced."),)
    if len(items) > MAX_STEPS_PER_VERSION:
        return (), (Finding("steps", f"At most {MAX_STEPS_PER_VERSION} steps are allowed."),)
    payloads: list[StepPayload] = []
    findings: list[Finding] = []
    for index, item in enumerate(items):
        try:
            payloads.append(_PAYLOADS.validate_python(item))
        except PydanticValidationError as invalid:
            for error in invalid.errors(include_url=False):
                location = ".".join(str(part) for part in error["loc"])
                path = f"steps.{index}.payload" + (f".{location}" if location else "")
                findings.append(Finding(path, error["msg"]))
    return tuple(payloads), tuple(findings)


def _title(proposed: str, description: str) -> str:
    title = " ".join(proposed.split()) or " ".join(description.split())
    return title[:MAX_TITLE_LENGTH]


def _notes(proposed: Sequence[str]) -> tuple[str, ...]:
    return tuple(note.strip()[:MAX_NOTE_LENGTH] for note in proposed if note.strip())[:MAX_NOTES]
